"""
AI Agent core module.
Contains only the ComputerUseAgent orchestration class.

run_task is decomposed into four focused phase modules:
  phase_cache.py     — Cache lookup and replay
  phase_analysis.py  — Test-case optimisation
  phase_planning.py  — Initial screenshot + first AI call
  phase_execution.py — Main AI→action execution loop

Supporting concerns:
  model_strategy.py    — CUA / GPT-5.4 strategy classes (add new models here)
  client.py            — Azure OpenAI client factory
  prompt.py            — System prompt
  screenshot.py        — Screen capture utilities
  helpers.py           — Action serialization / description helpers
  cost_tracker.py      — Cost accumulation and reporting
  execution_context.py — Shared execution state dataclass
"""

import asyncio
import logging
import httpx
from typing import Optional, Callable, Awaitable

from backend.config import settings
from backend.agent.client import create_openai_client
from backend.agent.replay import ReplayEngine
from backend.agent.execution_context import ExecutionContext
from backend.agent.cost_tracker import CostTracker
from backend.agent.model_strategy import create_model_strategy
from backend.agent.phase_cache import run_cache_phase
from backend.agent.phase_analysis import run_analysis_phase
from backend.agent.phase_planning import run_planning_phase
from backend.agent.phase_execution import run_execution_phase
from backend.agent.action_serializer import action_to_dict, describe_action

logger = logging.getLogger(__name__)


class RemoteActionExecutor:
    """Execute actions through the selected MCP service."""

    def __init__(self, base_url: str, user_id: str):
        self.base_url = base_url
        self.user_id = user_id

    async def execute(self, action) -> dict:
        action_type = getattr(action, "type", "unknown")
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.post(
                    f"{self.base_url}/run_action",
                    params={"user_id": self.user_id},
                    json=action_to_dict(action),
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as error:
            return {"success": False, "action_type": action_type, "detail": str(error)}

        if isinstance(payload, dict) and payload.get("success") and isinstance(payload.get("data"), dict):
            return payload["data"]
        return {
            "success": False,
            "action_type": action_type,
            "detail": payload.get("message", "Invalid agent response") if isinstance(payload, dict) else "Invalid agent response",
        }



# ──────────────────────── Core Agent ────────────────────────
class ComputerUseAgent:
    """
    computer-use-preview Agent

    Directly controls the OS UI using pyautogui + mss,
    interacts with Azure OpenAI, and implements the
    screenshot → AI decision → execute → screenshot loop.
    Does not depend on Playwright or any browser automation tool.
    """

    def __init__(
        self,
        agent_host: str,
        agent_port: int,
        user_id: str,
        on_status: Optional[Callable[[dict], Awaitable[None]]] = None,
        mode: str = None,
    ):
        """
        Parameters
        ----------
        on_status : callback function to push execution status to the frontend in real-time
                    receives dict: {"type": str, "data": dict}
        mode      : "cua" (computer-use-preview) or "gpt54" (gpt-5.4).
                    Defaults to settings.MODEL_MODE when omitted.
        """
        self._mode = (mode or settings.MODEL_MODE).lower()
        self.strategy = create_model_strategy(self._mode)
        self.client = self.strategy.client
        # Dedicated GPT-5.4 client for lightweight verification (replay + analysis).
        # Always uses GPT54_API_VERSION so it works regardless of the main model mode.
        self._verify_client = create_openai_client(api_version=settings.GPT54_API_VERSION)
        self._agent_base_url = f"http://{agent_host}:{agent_port}"
        self._user_id = user_id
        self.executor = RemoteActionExecutor(self._agent_base_url, self._user_id)
        self.on_status = on_status or (lambda msg: asyncio.sleep(0))
        self._cancelled = False
        self.replay = ReplayEngine(
            client=self._verify_client,
            executor=self.executor,
            notify_fn=self._notify,
            is_cancelled_fn=lambda: self._cancelled,
        )

    # ──────────── Cancel task ────────────

    def cancel(self):
        """Mark the task as cancelled; the execution loop will stop at the next iteration."""
        self._cancelled = True
        logger.info("Task cancellation requested")

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled

    # ──────────── Notify frontend ────────────

    async def _notify(self, msg_type: str, data: dict):
        try:
            await self.on_status({"type": msg_type, "data": data})
        except Exception:
            pass

    async def _take_screenshot(self) -> str:
        """Fetch a screenshot from the selected, occupied Action Agent."""
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.get(
                    f"{self._agent_base_url}/screenshot",
                    params={"user_id": self._user_id},
                )
                response.raise_for_status()
                screenshot = response.json().get("screenshot")
        except (httpx.HTTPError, ValueError) as error:
            raise RuntimeError(f"Failed to get screenshot from selected agent: {error}") from error

        if not isinstance(screenshot, str) or not screenshot:
            raise RuntimeError("Selected agent returned an empty screenshot")
        return screenshot

    # ──────────── Main execution entry ────────────

    async def run_task(
        self,
        task: str,
        start_url: str = None,
        max_iterations: int = None,
        max_retries: int = None,
        team_id: str = "shared",
    ) -> dict:
        """
        Execute a user task by delegating to four focused phase modules.

        Returns
        -------
        dict  {"success": bool, "steps": list, "message": str}
        """
        max_iterations = max_iterations or settings.MAX_ITERATIONS
        max_retries = max_retries or settings.MAX_RETRIES_PER_STEP

        ctx = ExecutionContext(
            task=task,
            max_iterations=max_iterations,
            max_retries=max_retries,
            mode=self._mode,
            optimized_task=task,
        )
        cost_tracker = CostTracker()
        notify = self._notify

        async def _cancelled_return() -> dict:
            await cost_tracker.emit_grand_total(notify)
            await notify("complete", {
                "success": False,
                "message": "Task cancelled by user",
                "total_steps": len(ctx.successful_steps),
            })
            return {
                "success": False,
                "steps": ctx.successful_steps,
                "message": "Task cancelled",
                "total_cost_usd": cost_tracker.total_cost_usd,
            }

        try:
            # ── Phase 1: Initialise ──────────────────────────
            await notify("status", {"status": "initializing"})

            # ── Phase 2: Cache lookup & replay ───────────────
            # Cache is checked against the original (raw) user input — before any
            # optimisation — so the same wording always hits the cache.
            early_exit, early_result = await run_cache_phase(
                ctx, notify, self.replay, cost_tracker,
            )
            if early_exit:
                return {**early_result, "total_cost_usd": cost_tracker.total_cost_usd}

            if self._cancelled:
                return await _cancelled_return()

            # ── Phase 3: Test-case analysis ──────────────────
            await run_analysis_phase(ctx, notify, self._verify_client, cost_tracker)

            if self._cancelled:
                return await _cancelled_return()

            # ── Phase 4: Planning — initial screenshot + first AI call ──
            await notify("status", {"status": "planning"})
            response, _ = await run_planning_phase(
                ctx, notify, self.strategy, self._take_screenshot,
            )

            if self._cancelled:
                await cost_tracker.emit_grand_total(notify)
                await notify("complete", {
                    "success": False,
                    "message": "Task cancelled by user",
                    "total_steps": 0,
                })
                return {
                    "success": False,
                    "steps": [],
                    "message": "Task cancelled",
                    "total_cost_usd": cost_tracker.total_cost_usd,
                }

            await notify("status", {"status": "executing"})

            # ── Phase 5: Main AI→action execution loop ────────
            cancelled = await run_execution_phase(
                ctx, notify, self.client, self.executor,
                self.strategy, cost_tracker, response,
                is_cancelled_fn=lambda: self._cancelled,
            )
            if cancelled:
                return await _cancelled_return()

            # ── Phase 6: Finalise ────────────────────────────
            ai_cost_summary = (
                f"📊 AI execution total cost: "
                f"input={cost_tracker.ai_total_input_tokens} tokens, "
                f"output={cost_tracker.ai_total_output_tokens} tokens, "
                f"total={cost_tracker.ai_total_input_tokens + cost_tracker.ai_total_output_tokens} tokens, "
                f"cost=${cost_tracker.ai_total_cost_usd:.6f} USD"
            )
            logger.info(f"[AI] {ai_cost_summary}")
            await notify("ai_message", {"messages": [ai_cost_summary]})
            await cost_tracker.emit_grand_total(notify)

            # Append the AI's final verbal output as a non-replayable verification step.
            if ctx.last_verbal_output and ctx.successful_steps:
                verify_text = (
                    ctx.last_verbal_output["text"]
                    or " | ".join(ctx.last_verbal_output["reasoning"])
                )
                verify_reason = (
                    " | ".join(ctx.last_verbal_output["reasoning"])
                    if ctx.last_verbal_output["reasoning"] else ""
                )
                if verify_text:
                    ctx.successful_steps.append({
                        "step_index": ctx.iteration_offset + len(ctx.successful_steps) + 1,
                        "action_type": "verify",
                        "action_detail": verify_text[:500],
                        "action_raw": {},   # empty → replay engine skips this step
                        "reason": verify_reason,
                    })

            if ctx.successful_steps:
                await notify("complete", {
                    "success": True,
                    "message": "Task execution complete",
                    "total_steps": len(ctx.successful_steps),
                    "total_cost_usd": cost_tracker.total_cost_usd,
                })
                return {
                    "success": True,
                    "steps": ctx.successful_steps,
                    "message": "Task complete",
                    "total_cost_usd": cost_tracker.total_cost_usd,
                }
            else:
                await notify("complete", {
                    "success": False,
                    "message": "No valid steps were executed",
                    "total_steps": 0,
                    "total_cost_usd": cost_tracker.total_cost_usd,
                })
                return {
                    "success": False,
                    "steps": [],
                    "message": "No steps executed",
                    "total_cost_usd": cost_tracker.total_cost_usd,
                }

        except Exception as e:
            logger.exception("Task execution error")
            await notify("error", {"message": str(e)})
            return {
                "success": False,
                "steps": ctx.successful_steps,
                "message": str(e),
                "total_cost_usd": cost_tracker.total_cost_usd,
            }

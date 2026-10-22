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
from typing import Optional, Callable, Awaitable

from backend.config import settings
from backend.agent.action_library import ActionExecutor
from backend.agent.screenshot import get_primary_monitor_info
from backend.agent.screenshot import take_screenshot
from backend.agent.replay import ReplayEngine
from backend.agent.execution_context import ExecutionContext
from backend.agent.cost_tracker import CostTracker
from backend.agent.model_strategy import create_model_strategy
from backend.agent.phase_cache import run_cache_phase
from backend.agent.phase_analysis import run_analysis_phase
from backend.agent.phase_planning import run_planning_phase
from backend.agent.phase_execution import run_execution_phase
from backend.agent.replay_progress import recording_metadata

logger = logging.getLogger(__name__)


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
        on_status: Optional[Callable[[dict], Awaitable[None]]] = None,
        mode: str = None,
        desktop_session=None,
        replay_verification_attempts: int = 3,
        replay_verification_delay_seconds: float = 5.0,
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
        self._desktop_session = desktop_session
        self._monitor_info = get_primary_monitor_info() if desktop_session is None else None
        self.executor = desktop_session or ActionExecutor(
            display_width=settings.DISPLAY_WIDTH,
            display_height=settings.DISPLAY_HEIGHT,
            monitor_left=self._monitor_info["left"],
            monitor_top=self._monitor_info["top"],
            monitor_width=self._monitor_info["width"],
            monitor_height=self._monitor_info["height"],
        )
        self._capture_screenshot = (
            desktop_session.capture_screenshot if desktop_session else take_screenshot
        )
        self.on_status = on_status or (lambda msg: asyncio.sleep(0))
        self._cancelled = False
        self._cost_tracker = CostTracker()
        self.replay = ReplayEngine(
            client=self.client,
            model=self.strategy.model,
            cost_input_per_m=self.strategy.cost_input_per_m,
            cost_output_per_m=self.strategy.cost_output_per_m,
            executor=self.executor,
            notify_fn=self._notify,
            is_cancelled_fn=lambda: self._cancelled,
            capture_screenshot=self._capture_screenshot,
            verification_attempts=replay_verification_attempts,
            verification_delay_seconds=replay_verification_delay_seconds,
        )
        if self._monitor_info:
            logger.info(
                f"Primary monitor: offset=({self._monitor_info['left']}, {self._monitor_info['top']}), "
                f"actual resolution={self._monitor_info['width']}x{self._monitor_info['height']}, "
                f"model size={settings.DISPLAY_WIDTH}x{settings.DISPLAY_HEIGHT}"
            )

    # ──────────── Cancel task ────────────

    def cancel(self):
        """Mark the task as cancelled; the execution loop will stop at the next iteration."""
        self._cancelled = True
        logger.info("Task cancellation requested")

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled

    def replay_recording_metadata(self) -> dict:
        """Also available to the controller when forced cancellation interrupts awaits."""
        ctx = getattr(self, "_execution_context", None)
        if ctx is None:
            return {"save_eligible": False, "reason": "No execution context", "execution_log": []}
        return recording_metadata(
            ctx.replay_execution_log,
            live_execution_log=ctx.live_execution_log,
            response_chain_images=ctx.response_chain_images,
            context_rollovers=ctx.context_rollovers,
        )

    def cost_summary(self) -> dict:
        """Preserve incurred usage even when cancellation interrupts the task."""
        return {
            "total_cost_usd": self._cost_tracker.total_cost_usd,
            "cost_details": self._cost_tracker.cost_details,
        }

    # ──────────── Notify frontend ────────────

    async def _notify(self, msg_type: str, data: dict):
        try:
            await self.on_status({"type": msg_type, "data": data})
        except Exception:
            pass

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
            team_id=team_id,
            optimized_task=task,
        )
        cost_tracker = CostTracker()
        self._cost_tracker = cost_tracker
        self._execution_context = ctx
        notify = self._notify

        async def _cancelled_return() -> dict:
            await cost_tracker.emit_grand_total(notify)
            await notify("complete", {
                "success": False,
                "message": "Task cancelled by user",
                "total_steps": len(ctx.successful_steps),
                "total_cost_usd": cost_tracker.total_cost_usd,
            })
            return {
                "success": False,
                "steps": ctx.successful_steps,
                "message": "Task cancelled",
                "replay_recording": self.replay_recording_metadata(),
                "total_cost_usd": cost_tracker.total_cost_usd,
                "cost_details": cost_tracker.cost_details,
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
                return {
                    **early_result,
                    "replay_recording": self.replay_recording_metadata(),
                    "total_cost_usd": cost_tracker.total_cost_usd,
                    "cost_details": cost_tracker.cost_details,
                }

            if self._cancelled:
                return await _cancelled_return()

            # ── Phase 3: Test-case analysis ──────────────────
            await run_analysis_phase(
                ctx,
                notify,
                self.client,
                self.strategy.model,
                self.strategy.cost_input_per_m,
                self.strategy.cost_output_per_m,
                cost_tracker,
            )

            if self._cancelled:
                return await _cancelled_return()

            # ── Phase 4: Planning — initial screenshot + first AI call ──
            await notify("status", {"status": "planning"})
            response, _ = await run_planning_phase(
                ctx, notify, self.strategy, self._capture_screenshot,
            )

            if self._cancelled:
                return await _cancelled_return()

            await notify("status", {"status": "executing"})

            # ── Phase 5: Main AI→action execution loop ────────
            cancelled = await run_execution_phase(
                ctx, notify, self.client, self.executor,
                self.strategy, cost_tracker, response,
                is_cancelled_fn=lambda: self._cancelled,
                capture_screenshot=self._capture_screenshot,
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

            task_succeeded = ctx.final_verdict in {"COMPLETE", "PASS"}
            verdict_message = {
                "COMPLETE": "Task execution complete",
                "PASS": "Task completed with PASS verdict",
                "FAIL": "Task completed with FAIL verdict",
                "BLOCKED": "Task stopped with BLOCKED verdict",
            }.get(ctx.final_verdict, "Task stopped without a final verdict")

            if task_succeeded:
                await notify("complete", {
                    "success": True,
                    "message": verdict_message,
                    "total_steps": len(ctx.successful_steps),
                    "total_cost_usd": cost_tracker.total_cost_usd,
                })
                return {
                    "success": True,
                    "steps": ctx.successful_steps,
                    "replay_recording": self.replay_recording_metadata(),
                    "message": verdict_message,
                    "total_cost_usd": cost_tracker.total_cost_usd,
                    "cost_details": cost_tracker.cost_details,
                    "from_cache": False,
                    "optimized_task": ctx.optimized_task,
                }
            else:
                await notify("complete", {
                    "success": False,
                    "message": verdict_message,
                    "total_steps": len(ctx.successful_steps),
                    "total_cost_usd": cost_tracker.total_cost_usd,
                })
                return {
                    "success": False,
                    "steps": ctx.successful_steps,
                    "replay_recording": self.replay_recording_metadata(),
                    "message": verdict_message,
                    "total_cost_usd": cost_tracker.total_cost_usd,
                    "cost_details": cost_tracker.cost_details,
                    "from_cache": False,
                    "optimized_task": ctx.optimized_task,
                }

        except Exception as e:
            logger.exception("Task execution error")
            await notify("error", {"message": str(e), "terminal": True})
            return {
                "success": False,
                "steps": ctx.successful_steps,
                "message": str(e),
                "replay_recording": self.replay_recording_metadata(),
                "total_cost_usd": cost_tracker.total_cost_usd,
                "cost_details": cost_tracker.cost_details,
            }

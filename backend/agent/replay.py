"""
Replay engine.
Encapsulates all cached-task replay logic so ComputerUseAgent
can stay focused on the live AI execution loop.

Responsibilities:
  - Look up cached task steps (try_replay_cached)
  - Execute each cached step via the ActionExecutor (replay_steps)
  - Verify each executed step with a lightweight AI vision call (verify_step_with_ai)
"""

import asyncio
import logging
from types import SimpleNamespace
from typing import Callable, Awaitable, Optional

from backend.config import settings
from backend.agent.action_serializer import describe_action
from backend.agent.task_memory import find_matching_task
from backend.agent.screenshot import take_screenshot
from backend.agent.prompt import step_verify_prompt
from backend.agent.cost_tracker import CostTracker

logger = logging.getLogger(__name__)

DEFAULT_REPLAY_VERIFICATION_ATTEMPTS = 3
DEFAULT_REPLAY_VERIFICATION_DELAY_SECONDS = 5.0
MAX_REPLAY_VERIFICATION_ATTEMPTS = 10
MAX_REPLAY_VERIFICATION_DELAY_SECONDS = 60.0


def _step_reason(step: dict) -> str:
    reason = step.get("reason", "")
    return " | ".join(reason) if isinstance(reason, list) else reason


class ReplayEngine:
    """
    Stateless (per-task) helper that replays a cached action sequence
    and verifies each step with a context-free AI vision call.

    Dependencies are injected so the class has no hard coupling to
    ComputerUseAgent and can be tested or reused independently.
    """

    def __init__(
        self,
        client,
        model: str,
        cost_input_per_m: float,
        cost_output_per_m: float,
        executor,
        notify_fn: Callable[[str, dict], Awaitable[None]],
        is_cancelled_fn: Callable[[], bool],
        capture_screenshot: Callable[[int, int], Awaitable[str]] = take_screenshot,
        verification_attempts: int = DEFAULT_REPLAY_VERIFICATION_ATTEMPTS,
        verification_delay_seconds: float = DEFAULT_REPLAY_VERIFICATION_DELAY_SECONDS,
    ):
        """
        Parameters
        ----------
        client          : selected model's AsyncAzureOpenAI client
        model           : selected model deployment name
        cost_*_per_m    : selected model's token prices
        executor        : ActionExecutor instance
        notify_fn       : async callable(msg_type, data) — forwards messages to the frontend
        is_cancelled_fn : callable() -> bool — checked before each step
        """
        self.client = client
        self.model = model
        self.cost_input_per_m = cost_input_per_m
        self.cost_output_per_m = cost_output_per_m
        self.executor = executor
        self._notify = notify_fn
        self._is_cancelled = is_cancelled_fn
        self._capture_screenshot = capture_screenshot
        try:
            self.verification_attempts = max(
                1,
                min(MAX_REPLAY_VERIFICATION_ATTEMPTS, int(verification_attempts)),
            )
        except (TypeError, ValueError):
            self.verification_attempts = DEFAULT_REPLAY_VERIFICATION_ATTEMPTS
        try:
            self.verification_delay_seconds = max(
                0.0,
                min(MAX_REPLAY_VERIFICATION_DELAY_SECONDS, float(verification_delay_seconds)),
            )
        except (TypeError, ValueError):
            self.verification_delay_seconds = DEFAULT_REPLAY_VERIFICATION_DELAY_SECONDS

    # ──────────── Cache lookup ────────────

    async def try_replay_cached(self, task: str, team_id: str = "shared") -> Optional[list[dict]]:
        """
        Search the memory store for a cached task matching *task*.
        Returns the step list if found, otherwise ``None``.
        """
        cached = find_matching_task(task, team_id)
        if not cached:
            return None

        await self._notify("cached_hit", {
            "message": f"Found matching historical task (similarity: {cached.get('match_score', 0):.0%})",
            "task_description": cached["task_description"],
            "step_count": len(cached["steps"]),
        })
        return cached["steps"]

    # ──────────── AI step verification ────────────

    async def verify_step_with_ai(self, screenshot_b64: str, action_detail: str, reason: str = "") -> dict:
        """
        Lightweight, context-free AI call to verify whether a replayed step succeeded
        based on the post-execution screenshot.

        Parameters
        ----------
        screenshot_b64  : base64-encoded PNG of the screen taken after the action
        action_detail   : concrete description of what was executed
                          (e.g. "Click (960, 540) [left button]")
        reason          : optional intent / context from the original AI reasoning
                          (e.g. "Click the OK button to confirm the dialog")

        Returns
        -------
        dict  {"success": bool, "input_tokens": int, "output_tokens": int, "cost_usd": float, "reply": str}
        """
        result = {"success": True, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "reply": ""}
        try:
            response = await self.client.responses.create(
                model=self.model,
                input=[{
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": step_verify_prompt(action_detail, reason)},
                        {
                            "type": "input_image",
                            "image_url": f"data:image/png;base64,{screenshot_b64}",
                        },
                    ],
                }],
                truncation="auto",
            )
            usage = getattr(response, "usage", None)
            if usage:
                inp = getattr(usage, "input_tokens", 0) or 0
                out = getattr(usage, "output_tokens", 0) or 0
                result["input_tokens"] = inp
                result["output_tokens"] = out
                result["cost_usd"] = CostTracker.compute_cost(
                    inp, out,
                    self.cost_input_per_m,
                    self.cost_output_per_m,
                )
            for item in getattr(response, "output", []):
                text = ""
                if getattr(item, "type", "") == "text":
                    text = getattr(item, "text", "")
                elif hasattr(item, "content"):
                    for c in item.content:
                        t = getattr(c, "text", "")
                        if t:
                            text = t
                            break
                if text:
                    result["reply"] = text.strip()
                    result["success"] = text.strip().upper().startswith("YES")
                    return result
            # No parseable reply — assume success to avoid blocking replay
            return result
        except Exception as e:
            logger.error(f"Step AI verification failed: {e}")
            result["success"] = False
            result["reply"] = f"API error: {e}"
            return result

    # ──────────── Step replay loop ────────────

    async def replay_steps(self, steps: list[dict]) -> dict:
        """
        Execute each cached step via the executor, then verify it with AI.

        Returns
        -------
        dict  {
            "ok": bool,
            "failed_at": int | None,        # 0-based index of first failed step; None on full success
            "completed_steps": list[dict],  # steps that were executed and verified successfully
            "screenshot_b64": str | None,   # screenshot taken at point of failure (or last on success)
        }
        """
        total_input_tokens = 0
        total_output_tokens = 0
        total_cost_usd = 0.0
        completed_steps: list[dict] = []
        last_screenshot_b64: Optional[str] = None

        for i, step in enumerate(steps):
            replay_index = step.get("replay_index", i + 1)
            if self._is_cancelled():
                await self._notify("status", {"status": "cancelled", "message": "Task cancelled by user"})
                return {"ok": False, "failed_at": i, "completed_steps": completed_steps, "screenshot_b64": last_screenshot_b64,
                        "total_input_tokens": total_input_tokens, "total_output_tokens": total_output_tokens, "total_cost_usd": total_cost_usd}

            raw = step.get("action_raw", {})
            action_type = step.get("action_type", "")

            # verify steps have no action_raw — display the stored verdict and move on
            if not raw or action_type == "verify":
                verdict = step.get("action_detail", "")
                if verdict:
                    await self._notify("step", {
                        "step_index": replay_index,
                        "total_steps": len(steps),
                        "action_type": "verify",
                        "action_detail": verdict,
                        "success": True,
                        "screenshot": last_screenshot_b64,
                        "is_replay": True,
                        "reason": _step_reason(step),
                    })
                    await self._notify("ai_message", {"messages": [
                        f"📋 Replay {replay_index} (verify): {verdict}",
                    ]})
                completed_steps.append(step)
                continue

            if raw.get("type") == "batch":
                batch_actions = raw.get("actions", [])
                result = None
                action_details = []
                contains_verifiable_action = False
                for action_index, raw_action in enumerate(batch_actions):
                    action = SimpleNamespace(**raw_action)
                    action_details.append(describe_action(action))
                    contains_verifiable_action = contains_verifiable_action or raw_action.get("type") != "wait"
                    action_result = await self.executor.execute(action)
                    if not action_result["success"]:
                        result = action_result
                        break
                    if raw_action.get("type") != "wait" and action_index < len(batch_actions) - 1:
                        await asyncio.sleep(self.verification_delay_seconds)
                if result is None:
                    result = {
                        "success": bool(batch_actions),
                        "action_type": "batch" if contains_verifiable_action else "wait",
                        "detail": " → ".join(action_details) if action_details else "Empty action batch",
                    }
            else:
                action = SimpleNamespace(**raw)
                result = await self.executor.execute(action)

            await asyncio.sleep(self.verification_delay_seconds)
            screenshot_b64 = await self._capture_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)
            last_screenshot_b64 = screenshot_b64

            reason = _step_reason(step) or result["detail"]

            await self._notify("step", {
                "step_index": replay_index,
                "total_steps": len(steps),
                "action_type": result["action_type"],
                "action_detail": result["detail"],
                "success": result["success"],
                "screenshot": screenshot_b64,
                "is_replay": True,
                "reason": reason,
            })

            logger.info(
                f"[Replay] Step {replay_index}/{len(steps)} executed: "
                f"action={result['action_type']} success={result['success']} reason='{reason}'"
            )

            if not result["success"]:
                await self._notify("status", {"status": "replay_failed", "step_index": replay_index})
                logger.warning(f"[Replay] Step {replay_index} executor reported failure, aborting replay")
                return {"ok": False, "failed_at": i, "completed_steps": completed_steps, "screenshot_b64": screenshot_b64,
                        "total_input_tokens": total_input_tokens, "total_output_tokens": total_output_tokens, "total_cost_usd": total_cost_usd}

            # Only a standalone wait (or an all-wait batch) has no visible UI change.
            # A batch that ends in wait must still be verified and charged as a batch.
            if result["action_type"] == "wait":
                await self._notify("ai_message", {"messages": [
                    f"⏭️ Replay {replay_index} is a wait action, skipping AI verification.",
                ]})
                logger.info(f"[Replay] Step {replay_index} is wait, skipping AI verification")
                completed_steps.append(step)
                continue

            await self._notify("ai_message", {"messages": [
                f"🔍 Verifying replay {replay_index}/{len(steps)}: [{result['action_type']}] {result['detail']}",
            ]})

            verify = None
            cost_msg = ""
            for attempt in range(1, self.verification_attempts + 1):
                if attempt > 1:
                    await self._notify("ai_message", {"messages": [
                        f"Replay {replay_index} verification returned NO; waiting "
                        f"{self.verification_delay_seconds:g}s before attempt "
                        f"{attempt}/{self.verification_attempts}.",
                    ]})
                    await asyncio.sleep(self.verification_delay_seconds)
                    screenshot_b64 = await self._capture_screenshot(
                        settings.DISPLAY_WIDTH,
                        settings.DISPLAY_HEIGHT,
                    )
                    last_screenshot_b64 = screenshot_b64

                verify = await self.verify_step_with_ai(
                    screenshot_b64,
                    action_detail=result["detail"],
                    reason=reason,
                )

                # Check cancellation immediately after the (potentially slow) AI verify call
                if self._is_cancelled():
                    await self._notify("status", {"status": "cancelled", "message": "Task cancelled by user"})
                    return {"ok": False, "failed_at": i + 1, "completed_steps": completed_steps, "screenshot_b64": screenshot_b64,
                            "total_input_tokens": total_input_tokens, "total_output_tokens": total_output_tokens, "total_cost_usd": total_cost_usd}

                inp = verify["input_tokens"]
                out = verify["output_tokens"]
                cost = verify["cost_usd"]
                total_input_tokens += inp
                total_output_tokens += out
                total_cost_usd += cost

                cost_msg = (
                    f"tokens: input={inp} output={out} "
                    f"cost=${cost:.6f}  "
                    f"[running total: input={total_input_tokens} output={total_output_tokens} total=${total_cost_usd:.6f}]"
                )

                logger.info(
                    f"[Replay] Step {replay_index} AI verification "
                    f"attempt {attempt}/{self.verification_attempts}: "
                    f"success={verify['success']} reply='{verify['reply']}' {cost_msg}"
                )

                verdict_icon = "✅" if verify["success"] else "❌"
                await self._notify("ai_message", {"messages": [
                    f"{verdict_icon} Replay {replay_index} verification attempt "
                    f"{attempt}/{self.verification_attempts}: {verify['reply']}",
                    f"💰 Verification attempt {attempt}/{self.verification_attempts} cost — {cost_msg}",
                ]})
                await self._notify("usage_update", {
                    "current_cost_usd": total_cost_usd,
                    "phase": "replay",
                    "replay_index": replay_index,
                    "verification_attempt": attempt,
                    "verification_attempts": self.verification_attempts,
                })

                if verify["success"]:
                    break

            if verify["success"]:
                completed_steps.append(step)
            else:
                await self._notify("ai_message", {"messages": [
                    f"❌ AI determined replay {replay_index} did not succeed after "
                    f"{self.verification_attempts} verification attempts.",
                    f"   Action: {result['detail']}",
                ]})
                await self._notify("status", {"status": "replay_failed", "step_index": replay_index})
                return {"ok": False, "failed_at": i, "completed_steps": completed_steps, "screenshot_b64": screenshot_b64,
                        "total_input_tokens": total_input_tokens, "total_output_tokens": total_output_tokens, "total_cost_usd": total_cost_usd}

        total_tokens = total_input_tokens + total_output_tokens
        summary_msg = (
            f"📊 Replay verification total cost: "
            f"input={total_input_tokens} tokens, "
            f"output={total_output_tokens} tokens, "
            f"total={total_tokens} tokens, "
            f"cost=${total_cost_usd:.6f} USD"
        )
        logger.info(f"[Replay] {summary_msg}")
        await self._notify("ai_message", {"messages": [summary_msg]})

        return {"ok": True, "failed_at": None, "completed_steps": completed_steps, "screenshot_b64": last_screenshot_b64,
                "total_input_tokens": total_input_tokens, "total_output_tokens": total_output_tokens, "total_cost_usd": total_cost_usd}

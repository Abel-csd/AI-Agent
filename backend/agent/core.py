"""
AI Agent core module.
Contains only the ComputerUseAgent orchestration class.

Supporting concerns are split into focused sub-modules:
  client.py     — Azure OpenAI client factory
  prompt.py     — System prompt
  screenshot.py — Screen capture utilities
  helpers.py    — Action serialization / description helpers
"""

import asyncio
import logging
from typing import Optional, Callable, Awaitable

from backend.config import settings
from backend.agent.action_library import ActionExecutor
from backend.agent.task_memory import find_matching_task, save_successful_task
from backend.agent.client import create_openai_client
from backend.agent.prompt import SYSTEM_INSTRUCTIONS
from backend.agent.screenshot import get_primary_monitor_info, take_screenshot
from backend.agent.helpers import action_to_dict, describe_action
from backend.agent.replay import ReplayEngine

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
    ):
        """
        Parameters
        ----------
        on_status : callback function to push execution status to the frontend in real-time
                    receives dict: {"type": str, "data": dict}
        """
        self.client = create_openai_client()
        self._monitor_info = get_primary_monitor_info()
        self.executor = ActionExecutor(
            display_width=settings.DISPLAY_WIDTH,
            display_height=settings.DISPLAY_HEIGHT,
            monitor_left=self._monitor_info["left"],
            monitor_top=self._monitor_info["top"],
            monitor_width=self._monitor_info["width"],
            monitor_height=self._monitor_info["height"],
        )
        self.on_status = on_status or (lambda msg: asyncio.sleep(0))
        self._cancelled = False
        self.replay = ReplayEngine(
            client=self.client,
            executor=self.executor,
            notify_fn=self._notify,
            is_cancelled_fn=lambda: self._cancelled,
        )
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
    ) -> dict:
        """
        Execute a user task.

        Returns
        -------
        dict  {"success": bool, "steps": list, "message": str}
        """
        max_iterations = max_iterations or settings.MAX_ITERATIONS
        max_retries = max_retries or settings.MAX_RETRIES_PER_STEP

        successful_steps: list[dict] = []
        ai_total_input_tokens = 0
        ai_total_output_tokens = 0
        ai_total_cost_usd = 0.0

        try:
            # 1. Ready
            await self._notify("status", {"status": "initializing"})

            # 2. Check cache
            await self._notify("status", {"status": "checking_cache"})
            cached_steps = await self.replay.try_replay_cached(task)

            if cached_steps:
                await self._notify("status", {"status": "replaying"})
                logger.info(f"[Replay] Starting replay of {len(cached_steps)} cached steps")
                replay_ok = await self.replay.replay_steps(cached_steps)
                if replay_ok:
                    await self._notify("complete", {
                        "success": True,
                        "message": "Cached operation steps replayed successfully",
                        "total_steps": len(cached_steps),
                    })
                    logger.info("[Replay] All steps replayed and verified successfully")
                    return {"success": True, "steps": cached_steps, "message": "Cache replay successful"}
                else:
                    await self._notify("status", {
                        "status": "replay_failed_fallback",
                        "message": "Cache replay failed, re-executing task",
                    })

            # 3. AI-driven execution
            await self._notify("status", {"status": "planning"})

            # Initial screenshot
            screenshot_b64 = await take_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)
            await self._notify("screenshot", {"screenshot": screenshot_b64, "phase": "initial"})

            # First model request
            await self._notify("ai_message", {"messages": [
                f"🔗 Connecting to Azure OpenAI ({settings.AZURE_OPENAI_ENDPOINT})",
                f"🤖 Model: {settings.AZURE_OPENAI_MODEL}  |  Screen: {settings.DISPLAY_WIDTH}x{settings.DISPLAY_HEIGHT}  |  Env: {settings.ENVIRONMENT}",
                "📤 Sending initial screenshot + task description, waiting for AI analysis...",
            ]})
            response = await self.client.responses.create(
                model=settings.AZURE_OPENAI_MODEL,
                tools=[{
                    "type": "computer_use_preview",
                    "display_width": settings.DISPLAY_WIDTH,
                    "display_height": settings.DISPLAY_HEIGHT,
                    "environment": settings.ENVIRONMENT,
                }],
                instructions=SYSTEM_INSTRUCTIONS,
                input=[{
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": task},
                        {
                            "type": "input_image",
                            "image_url": f"data:image/png;base64,{screenshot_b64}",
                        },
                    ],
                }],
                reasoning={"generate_summary": "concise"},
                truncation="auto",
            )

            await self._notify("ai_message", {"messages": [
                f"📥 AI response received (response_id: {getattr(response, 'id', 'N/A')})",
            ]})

            # Check for cancellation after first API call
            if self._cancelled:
                await self._notify("complete", {
                    "success": False,
                    "message": "Task cancelled by user",
                    "total_steps": 0,
                })
                return {"success": False, "steps": [], "message": "Task cancelled"}

            await self._notify("status", {"status": "executing"})

            # 4. Execution loop
            for iteration in range(max_iterations):
                # Check cancellation
                if self._cancelled:
                    await self._notify("complete", {
                        "success": False,
                        "message": "Task cancelled by user",
                        "total_steps": len(successful_steps),
                    })
                    return {"success": False, "steps": successful_steps, "message": "Task cancelled"}

                if not hasattr(response, "output") or not response.output:
                    break

                response_id = getattr(response, "id", "unknown")

                # ── Full output raw dump ──
                raw_output_parts = []

                # Response-level info
                resp_status = getattr(response, "status", "?")
                usage = getattr(response, "usage", None)
                usage_str = ""
                if usage:
                    inp = getattr(usage, "input_tokens", 0) or 0
                    out = getattr(usage, "output_tokens", 0) or 0
                    total = getattr(usage, "total_tokens", 0) or 0
                    cost_in = inp * settings.AGENT_COST_INPUT_PER_M / 1_000_000
                    cost_out = out * settings.AGENT_COST_OUTPUT_PER_M / 1_000_000
                    cost_total = cost_in + cost_out
                    ai_total_input_tokens += inp
                    ai_total_output_tokens += out
                    ai_total_cost_usd += cost_total
                    usage_str = (f"  |  tokens: input={inp} (${cost_in:.4f}) "
                                 f"output={out} (${cost_out:.4f}) "
                                 f"total={total} (${cost_total:.4f}) "
                                 f"[running total: ${ai_total_cost_usd:.4f}]")
                raw_output_parts.append(f"Status: {resp_status}{usage_str}")

                for idx, item in enumerate(response.output):
                    item_type = getattr(item, "type", "unknown")
                    if item_type == "text":
                        raw_output_parts.append(f"[{idx}] 📝 AI says: {item.text}")
                    elif item_type == "reasoning":
                        summaries = []
                        if hasattr(item, "summary") and item.summary:
                            for s in item.summary:
                                t = s if isinstance(s, str) else getattr(s, "text", "")
                                if t.strip():
                                    summaries.append(t)
                        if summaries:
                            raw_output_parts.append(f"[{idx}] 💭 AI thinking:")
                            for si, st in enumerate(summaries):
                                raw_output_parts.append(f"      {si+1}. {st}")
                        else:
                            raw_output_parts.append(f"[{idx}] 💭 AI thinking: (model returned no reasoning summary)")
                    elif item_type == "computer_call":
                        action_obj = getattr(item, "action", None)
                        if action_obj:
                            raw_output_parts.append(f"[{idx}] 🖥️ AI decided to execute: {describe_action(action_obj)}")
                            # Safety checks
                            if hasattr(item, "pending_safety_checks") and item.pending_safety_checks:
                                for c in item.pending_safety_checks:
                                    raw_output_parts.append(f"      ⚠️ Safety check: [{c.code}] {c.message}")
                        else:
                            raw_output_parts.append(f"[{idx}] 🖥️ computer_call: (no action)")
                    else:
                        # Handle message and other types, extract text content
                        extracted = False
                        if hasattr(item, "content") and item.content:
                            for ci, c in enumerate(item.content):
                                c_type = getattr(c, "type", "")
                                if c_type in ("output_text", "text") or hasattr(c, "text"):
                                    text = getattr(c, "text", "")
                                    if text.strip():
                                        raw_output_parts.append(f"[{idx}] 📝 AI says: {text}")
                                        extracted = True
                        if not extracted:
                            raw_output_parts.append(f"[{idx}] ❓ {item_type}: {str(item)[:200]}")

                await self._notify("ai_message", {"messages": [
                    f"━━━ AI Response (round {iteration + 1}, id: {response_id}) ━━━",
                    *raw_output_parts,
                ]})

                # Extract reasoning summary for separate highlighting
                reasoning_messages = []
                for item in response.output:
                    if hasattr(item, "type") and item.type == "reasoning":
                        if hasattr(item, "summary") and item.summary:
                            for s in item.summary:
                                text = s if isinstance(s, str) else getattr(s, "text", "")
                                if text.strip():
                                    reasoning_messages.append(text)

                if reasoning_messages:
                    await self._notify("reasoning", {"messages": reasoning_messages, "iteration": iteration + 1})

                # Extract reason (from reasoning summary) for storing alongside each saved action step.
                action_reason = " | ".join(reasoning_messages) if reasoning_messages else ""

                # Extract computer_call
                computer_calls = [
                    it for it in response.output
                    if hasattr(it, "type") and it.type == "computer_call"
                ]
                if not computer_calls:
                    # Model considers the task complete
                    await self._notify("status", {"status": "ai_done", "message": "AI considers task complete"})
                    break

                computer_call = computer_calls[0]
                call_id = computer_call.call_id
                action = computer_call.action

                # Show action detail decided by AI
                action_desc = describe_action(action)
                await self._notify("ai_message", {"messages": [
                    f"🎯 AI decided action: {action_desc}",
                ]})

                # Fallback: if no reasoning summary was returned, use the action description.
                if not action_reason:
                    action_reason = action_desc

                # Safety checks
                acknowledged_checks = []
                if hasattr(computer_call, "pending_safety_checks") and computer_call.pending_safety_checks:
                    checks = computer_call.pending_safety_checks
                    await self._notify("safety_check", {
                        "checks": [{"code": c.code, "message": c.message} for c in checks],
                    })
                    # Auto-acknowledge (production should prompt user)
                    acknowledged_checks = checks

                # Execute action (with retries)
                action_result = None
                for retry in range(max_retries):
                    # Check for cancellation before each retry
                    if self._cancelled:
                        await self._notify("complete", {
                            "success": False,
                            "message": "Task cancelled by user",
                            "total_steps": len(successful_steps),
                        })
                        return {"success": False, "steps": successful_steps, "message": "Task cancelled"}

                    action_result = await self.executor.execute(action)

                    # Wait for UI response then take screenshot
                    if action.type != "wait":
                        await asyncio.sleep(0.5)

                    screenshot_b64 = await take_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)

                    await self._notify("step", {
                        "step_index": iteration + 1,
                        "action_type": action_result["action_type"],
                        "action_detail": action_result["detail"],
                        "success": action_result["success"],
                        "retry": retry,
                        "screenshot": screenshot_b64,
                        "is_replay": False,
                        "reason": action_reason,
                    })

                    # Action result verification log
                    verify_icon = "✅" if action_result["success"] else "❌"
                    await self._notify("ai_message", {"messages": [
                        f"{verify_icon} Action verified: {action_result['action_type']} - {'success' if action_result['success'] else 'failed'}",
                        f"📸 Post-execution screenshot captured, sending to AI for next step analysis",
                    ]})

                    if action_result["success"]:
                        break
                    else:
                        await self._notify("status", {
                            "status": "retrying",
                            "step_index": iteration + 1,
                            "retry": retry + 1,
                        })

                # Record successful steps
                if action_result and action_result["success"]:
                    successful_steps.append({
                        "step_index": iteration + 1,
                        "action_type": action_result["action_type"],
                        "action_detail": action_result["detail"],
                        "action_raw": action_to_dict(action),
                        "reason": action_reason,
                    })

                # Prepare next round request
                input_content = [{
                    "type": "computer_call_output",
                    "call_id": call_id,
                    "output": {
                        "type": "input_image",
                        "image_url": f"data:image/png;base64,{screenshot_b64}",
                    },
                }]

                # Safety check acknowledgement
                if acknowledged_checks:
                    input_content[0]["acknowledged_safety_checks"] = [
                        {"id": c.id, "code": c.code, "message": c.message}
                        for c in acknowledged_checks
                    ]

                # Check for cancellation before sending to model
                if self._cancelled:
                    await self._notify("complete", {
                        "success": False,
                        "message": "Task cancelled by user",
                        "total_steps": len(successful_steps),
                    })
                    return {"success": False, "steps": successful_steps, "message": "Task cancelled"}

                # Send to model
                await self._notify("ai_message", {"messages": [
                    f"📤 Sending screenshot to AI for analysis (round {iteration + 2})...",
                ]})
                try:
                    response = await self.client.responses.create(
                        model=settings.AZURE_OPENAI_MODEL,
                        previous_response_id=response_id,
                        tools=[{
                            "type": "computer_use_preview",
                            "display_width": settings.DISPLAY_WIDTH,
                            "display_height": settings.DISPLAY_HEIGHT,
                            "environment": settings.ENVIRONMENT,
                        }],
                        input=input_content,
                        truncation="auto",
                        reasoning={"generate_summary": "concise"},
                    )
                except Exception as e:
                    logger.error(f"API call failed: {e}")
                    await self._notify("error", {"message": f"API call failed: {str(e)}"})
                    return {"success": False, "steps": successful_steps, "message": str(e)}

            # 5. Task complete → save memory
            ai_cost_summary = (
                f"📊 AI execution total cost: "
                f"input={ai_total_input_tokens} tokens, "
                f"output={ai_total_output_tokens} tokens, "
                f"total={ai_total_input_tokens + ai_total_output_tokens} tokens, "
                f"cost=${ai_total_cost_usd:.6f} USD"
            )
            logger.info(f"[AI] {ai_cost_summary}")
            await self._notify("ai_message", {"messages": [ai_cost_summary]})

            if successful_steps:
                save_successful_task(
                    task_description=task,
                    steps=successful_steps,
                    metadata={
                        "display_width": settings.DISPLAY_WIDTH,
                        "display_height": settings.DISPLAY_HEIGHT,
                        "environment": settings.ENVIRONMENT,
                    },
                )
                await self._notify("complete", {
                    "success": True,
                    "message": "Task execution complete, operation steps saved",
                    "total_steps": len(successful_steps),
                    "total_cost_usd": ai_total_cost_usd,
                })
                return {"success": True, "steps": successful_steps, "message": "Task complete"}
            else:
                await self._notify("complete", {
                    "success": False,
                    "message": "No valid steps were executed",
                    "total_steps": 0,
                    "total_cost_usd": ai_total_cost_usd,
                })
                return {"success": False, "steps": [], "message": "No steps executed"}

        except Exception as e:
            logger.exception("Task execution error")
            await self._notify("error", {"message": str(e)})
            return {"success": False, "steps": successful_steps, "message": str(e)}

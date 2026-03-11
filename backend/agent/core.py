"""
AI Agent core module
Handles interaction with the Azure OpenAI computer-use-preview model
and orchestrates the task execution loop.

Uses pyautogui + mss for native UI operations and screen capture,
without depending on Playwright or any browser automation framework.
"""

import asyncio
import base64
import io
import logging
from typing import Optional, Callable, Awaitable

import mss
from PIL import Image
from openai import AsyncAzureOpenAI

from backend.config import settings
from backend.agent.action_library import ActionExecutor, get_action_library_summary
from backend.agent.task_memory import find_matching_task, save_successful_task

logger = logging.getLogger(__name__)

# ────────────────────────────── System Prompt ──────────────────────────────
SYSTEM_INSTRUCTIONS = """You are an AI automation agent that completes user-specified tasks through screen UI recognition.
You can control the mouse and keyboard to operate the user's computer screen at the operating-system level.
After each operation you receive a screenshot to confirm the result.

Workflow:
1. Analyze the user's task requirements
2. Based on the current screenshot, decide on the next action
3. After executing an action, review the screenshot to confirm success
4. If an action fails, try an alternative approach
5. Stop once the task is complete

{action_library}

IMPORTANT — you must include the following in every text response:
1. [Current screen analysis] What you see in the screenshot and which key UI elements you have identified
2. [Previous step verification] If this is not the first step, state whether the previous action succeeded and how you determined that (e.g. an element appeared/disappeared, the page changed, etc.)
3. [Next step plan] What action you plan to take next and why
4. [Overall progress] How far along the task is and what still needs to be done

Notes:
- You are operating the user's entire computer screen, not just the browser
- Execute only one action at a time
- Wait for the UI to respond after each action
- If the UI does not change, you may need to wait or try a different approach
- Stop issuing action commands once the task is complete
""".format(action_library=get_action_library_summary())

# ──────────────────────── Primary Monitor Info ────────────────────────
def get_primary_monitor_info() -> dict:
    """Get the position and actual resolution of the primary monitor."""
    with mss.mss() as sct:
        monitor = sct.monitors[1]  # Primary monitor
        return {
            "left": monitor["left"],
            "top": monitor["top"],
            "width": monitor["width"],
            "height": monitor["height"],
        }

# ──────────────────────── Screenshot Tool ────────────────────────
def take_screenshot_sync(display_width: int, display_height: int) -> Optional[str]:
    """
    Capture the screen using mss, scale to display_width x display_height,
    and return a base64-encoded PNG string.
    """
    try:
        with mss.mss() as sct:
            # Capture primary monitor
            monitor = sct.monitors[1]  # Primary monitor
            raw = sct.grab(monitor)

            # Convert to PIL Image and resize to the model's expected dimensions
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            img = img.resize((display_width, display_height), Image.LANCZOS)

            # Encode to PNG base64
            buf = io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
            return base64.b64encode(buf.getvalue()).decode("utf-8")
    except Exception as e:
        logger.error(f"Screenshot failed: {e}")
        return None


async def take_screenshot(display_width: int, display_height: int) -> Optional[str]:
    """Async wrapper: run the screenshot in a thread pool."""
    return await asyncio.get_event_loop().run_in_executor(
        None, take_screenshot_sync, display_width, display_height
    )


def _action_to_dict(action) -> dict:
    """Serialize a model-returned action object to a dict (for storage and replay)"""
    result = {"type": action.type}
    for attr in ("x", "y", "button", "keys", "text", "ms",
                 "scroll_x", "scroll_y", "start_x", "start_y", "end_x", "end_y"):
        val = getattr(action, attr, None)
        if val is not None:
            result[attr] = val
    return result


def _describe_action(action) -> str:
    """Translate an action object into a human-readable English description."""
    t = action.type
    if t == "click":
        btn = getattr(action, "button", "left")
        return f"Click ({getattr(action, 'x', '?')}, {getattr(action, 'y', '?')}) [{btn} button]"
    elif t == "double_click":
        return f"Double-click ({getattr(action, 'x', '?')}, {getattr(action, 'y', '?')})"
    elif t == "type":
        text = getattr(action, "text", "")
        display = text[:30] + "..." if len(text) > 30 else text
        return f'Type text: "{display}"'
    elif t == "keypress":
        keys = getattr(action, "keys", [])
        return f"Keypress: {' + '.join(keys)}"
    elif t == "scroll":
        sx = getattr(action, "scroll_x", 0)
        sy = getattr(action, "scroll_y", 0)
        return f"Scroll ({getattr(action, 'x', '?')}, {getattr(action, 'y', '?')}) dx={sx} dy={sy}"
    elif t == "drag":
        return (f"Drag ({getattr(action, 'start_x', '?')}, {getattr(action, 'start_y', '?')}) → "
                f"({getattr(action, 'end_x', '?')}, {getattr(action, 'end_y', '?')})")
    elif t == "move":
        return f"Move mouse to ({getattr(action, 'x', '?')}, {getattr(action, 'y', '?')})"
    elif t == "wait":
        ms = getattr(action, "ms", None) or getattr(action, "duration", None) or getattr(action, "time", None)
        return f"Wait {ms}ms" if ms else "Wait"
    elif t == "screenshot":
        return "Request screenshot"
    else:
        return f"{t} (unknown action type)"


# ────────────────────────────── OpenAI Client ──────────────────────────────
def create_openai_client() -> AsyncAzureOpenAI:
    """Create an async Azure OpenAI client based on configuration."""
    if settings.AUTH_METHOD == "aad":
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider
        token_provider = get_bearer_token_provider(
            DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default"
        )
        return AsyncAzureOpenAI(
            azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
            azure_ad_token_provider=token_provider,
            api_version=settings.AZURE_OPENAI_API_VERSION,
        )
    else:
        return AsyncAzureOpenAI(
            azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
            api_key=settings.AZURE_OPENAI_API_KEY,
            api_version=settings.AZURE_OPENAI_API_VERSION,
        )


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

    # ──────────── Check cache ────────────

    async def _try_replay_cached(self, task: str) -> Optional[list[dict]]:
        """Check if a cached action sequence exists; replay it if so."""
        cached = find_matching_task(task)
        if not cached:
            return None

        await self._notify("cached_hit", {
            "message": f"Found matching historical task (similarity: {cached.get('match_score', 0):.0%})",
            "task_description": cached["task_description"],
            "step_count": len(cached["steps"]),
        })
        return cached["steps"]

    # ──────────── AI step verification (replay) ────────────

    async def _verify_step_with_ai(self, screenshot_b64: str, reason: str) -> dict:
        """
        Send a standalone, context-free AI request to verify whether a replayed step
        succeeded based on the post-execution screenshot.

        Each call is an independent conversation (no previous_response_id, no tools,
        no system instructions) to minimise token usage.

        Returns
        -------
        dict  {"success": bool, "input_tokens": int, "output_tokens": int, "cost_usd": float, "reply": str}
        """
        prompt = (
            f"The following action was just performed on the computer: '{reason}'. "
            "Based on the current screenshot, did this action complete successfully? "
            "Reply with exactly 'YES' if it succeeded or 'NO' if it failed, "
            "followed by a brief one-sentence explanation."
        )
        result = {"success": True, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "reply": ""}
        try:
            response = await self.client.responses.create(
                model=settings.VISION_MODEL,
                input=[{
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": prompt},
                        {
                            "type": "input_image",
                            "image_url": f"data:image/png;base64,{screenshot_b64}",
                        },
                    ],
                }],
                truncation="auto",
            )
            # Extract token usage
            usage = getattr(response, "usage", None)
            if usage:
                inp = getattr(usage, "input_tokens", 0) or 0
                out = getattr(usage, "output_tokens", 0) or 0
                result["input_tokens"] = inp
                result["output_tokens"] = out
                result["cost_usd"] = (
                    inp * settings.VISION_COST_INPUT_PER_M / 1_000_000
                    + out * settings.VISION_COST_OUTPUT_PER_M / 1_000_000
                )
            # Parse YES/NO reply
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

    # ──────────── Replay cached steps ────────────

    async def _replay_steps(self, steps: list[dict]) -> bool:
        """Replay cached operation steps, verifying each one with AI after execution."""
        from types import SimpleNamespace

        total_input_tokens = 0
        total_output_tokens = 0
        total_cost_usd = 0.0

        for i, step in enumerate(steps):
            if self._cancelled:
                await self._notify("status", {"status": "cancelled", "message": "Task cancelled by user"})
                return False

            raw = step.get("action_raw", {})
            if not raw:
                continue

            action = SimpleNamespace(**raw)
            result = await self.executor.execute(action)

            # Wait for UI response then take screenshot
            await asyncio.sleep(0.5)
            screenshot_b64 = await take_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)

            reason = step.get("reason", "") or result["detail"]

            await self._notify("step", {
                "step_index": i + 1,
                "total_steps": len(steps),
                "action_type": result["action_type"],
                "action_detail": result["detail"],
                "success": result["success"],
                "screenshot": screenshot_b64,
                "is_replay": True,
                "reason": reason,
            })

            logger.info(
                f"[Replay] Step {i + 1}/{len(steps)} executed: "
                f"action={result['action_type']} success={result['success']} reason='{reason}'"
            )

            if not result["success"]:
                await self._notify("status", {"status": "replay_failed", "step_index": i + 1})
                logger.warning(f"[Replay] Step {i + 1} executor reported failure, aborting replay")
                return False

            # ── AI verification (independent, context-free conversation) ──
            await self._notify("ai_message", {"messages": [
                f"🔍 Verifying step {i + 1}/{len(steps)} with AI: '{reason}'",
            ]})

            verify = await self._verify_step_with_ai(screenshot_b64, reason)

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
                f"[Replay] Step {i + 1} AI verification: success={verify['success']} "
                f"reply='{verify['reply']}' {cost_msg}"
            )

            if verify["success"]:
                await self._notify("ai_message", {"messages": [
                    f"✅ AI confirmed step {i + 1} succeeded",
                    f"💰 Step cost — {cost_msg}",
                ]})
            else:
                await self._notify("ai_message", {"messages": [
                    f"❌ AI determined step {i + 1} did not succeed: '{reason}'",
                    f"   AI reply: {verify['reply']}",
                    f"💰 Step cost — {cost_msg}",
                ]})
                await self._notify("status", {"status": "replay_failed", "step_index": i + 1})
                return False

        # ── Final cost summary ──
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

        return True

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
            cached_steps = await self._try_replay_cached(task)

            if cached_steps:
                await self._notify("status", {"status": "replaying"})
                logger.info(f"[Replay] Starting replay of {len(cached_steps)} cached steps")
                replay_ok = await self._replay_steps(cached_steps)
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
                            raw_output_parts.append(f"[{idx}] 🖥️ AI decided to execute: {_describe_action(action_obj)}")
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
                action_desc = _describe_action(action)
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
                        "action_raw": _action_to_dict(action),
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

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

import httpx

from backend.config import settings
from backend.agent.task_memory import find_matching_task, save_successful_task
from backend.agent.client import create_openai_client
from backend.agent.prompt import SYSTEM_INSTRUCTIONS, TESTCASE_ANALYSIS_PROMPT
from backend.agent.helpers import action_to_dict, describe_action
from backend.agent.replay import ReplayEngine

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
    ):
        """
        Parameters
        ----------
        on_status : callback function to push execution status to the frontend in real-time
                    receives dict: {"type": str, "data": dict}
        """
        self.client = create_openai_client()
        self._agent_base_url = f"http://{agent_host}:{agent_port}"
        self._user_id = user_id
        self.executor = RemoteActionExecutor(self._agent_base_url, self._user_id)
        self.on_status = on_status or (lambda msg: asyncio.sleep(0))
        self._cancelled = False
        self.replay = ReplayEngine(
            client=self.client,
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

    # ──────────── Test-case analysis ────────────

    async def _analyze_test_case(self, task: str) -> dict:
        """
        Make a lightweight, text-only API call to analyse and optimise the user's
        test case before execution.

        Returns
        -------
        dict  {"optimized_task": str, "input_tokens": int, "output_tokens": int, "cost_usd": float}
              If the API call fails or the marker is not found, returns the original task unchanged.
        """
        result = {
            "optimized_task": task,
            "input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
        }
        try:
            response = await self.client.responses.create(
                model=settings.VISION_MODEL,
                input=[
                    {"role": "system", "content": TESTCASE_ANALYSIS_PROMPT},
                    {"role": "user",   "content": task},
                ],
                truncation="auto",
            )
            # Token usage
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
            # Extract text between markers
            raw_text = ""
            for item in getattr(response, "output", []):
                if getattr(item, "type", "") == "text":
                    raw_text = getattr(item, "text", "")
                    break
                if hasattr(item, "content"):
                    for c in item.content:
                        t = getattr(c, "text", "")
                        if t:
                            raw_text = t
                            break
                if raw_text:
                    break

            START_MARKER = "---OPTIMIZED TEST CASE---"
            END_MARKER   = "---END---"
            start_idx = raw_text.find(START_MARKER)
            end_idx   = raw_text.find(END_MARKER)
            if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
                optimized = raw_text[start_idx + len(START_MARKER):end_idx].strip()
                if optimized:
                    result["optimized_task"] = optimized
        except Exception as e:
            logger.error(f"Test-case analysis failed, using original task: {e}")
        return result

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
        iteration_offset: int = 0          # number of steps already done via replay
        _resume_from_failed_at: Optional[int] = None   # 0-based index of step where replay failed
        _resume_screenshot_b64: Optional[str] = None   # screen state at replay failure
        _resume_failed_step: Optional[dict] = None     # cached step record that failed
        _resume_completed_steps: list[dict] = []       # cached steps completed before failure
        _last_verbal_output: Optional[dict] = None     # last text-only AI output (for final verify step)
        _just_auto_replied: bool = False               # True when previous iteration ended with an auto-reply
        ai_total_input_tokens = 0
        ai_total_output_tokens = 0
        ai_total_cost_usd = 0.0
        replay_input_tokens = 0
        replay_output_tokens = 0
        replay_cost_usd = 0.0
        analysis_input_tokens = 0
        analysis_output_tokens = 0
        analysis_cost_usd = 0.0

        async def emit_grand_total():
            """Emit a combined cost summary across all phases to the frontend log."""
            ai_combined_in   = analysis_input_tokens   + ai_total_input_tokens
            ai_combined_out  = analysis_output_tokens  + ai_total_output_tokens
            ai_combined_cost = analysis_cost_usd       + ai_total_cost_usd
            grand_in   = replay_input_tokens  + ai_combined_in
            grand_out  = replay_output_tokens + ai_combined_out
            grand_cost = replay_cost_usd      + ai_combined_cost
            lines = ["━━━━━━━━━━ 💰 Grand Total Cost Summary ━━━━━━━━━━"]
            if replay_cost_usd > 0:
                lines.append(
                    f"  Replay verification : in={replay_input_tokens} out={replay_output_tokens} "
                    f"cost=${replay_cost_usd:.6f}"
                )
            if ai_combined_cost > 0:
                lines.append(
                    f"  AI execution        : in={ai_combined_in} out={ai_combined_out} "
                    f"cost=${ai_combined_cost:.6f}"
                )
            lines.append(
                f"  ─────────────────────────────────────────────"
            )
            lines.append(
                f"  TOTAL               : in={grand_in} out={grand_out} "
                f"cost=${grand_cost:.6f} USD"
            )
            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            await self._notify("ai_message", {"messages": lines})
            logger.info(
                f"[Cost Grand Total] replay=${replay_cost_usd:.6f} + "
                f"AI(analysis+exec)=${ai_combined_cost:.6f} "
                f"= TOTAL=${grand_cost:.6f} USD"
            )

        try:
            # 1. Ready
            await self._notify("status", {"status": "initializing"})

            # 2. Check cache with the original (raw) user input — before any optimisation.
            #    This ensures the same user input always hits the cache regardless of how
            #    the AI may rephrase it on different runs.
            await self._notify("status", {"status": "checking_cache"})
            cached_steps = await self.replay.try_replay_cached(task)

            if cached_steps:
                await self._notify("status", {"status": "replaying"})
                logger.info(f"[Replay] Starting replay of {len(cached_steps)} cached steps")
                replay_result = await self.replay.replay_steps(cached_steps)
                # Capture replay-phase costs regardless of outcome
                replay_input_tokens = replay_result.get("total_input_tokens", 0)
                replay_output_tokens = replay_result.get("total_output_tokens", 0)
                replay_cost_usd = replay_result.get("total_cost_usd", 0.0)
                if replay_result["ok"]:
                    await emit_grand_total()
                    await self._notify("complete", {
                        "success": True,
                        "message": "Cached operation steps replayed successfully",
                        "total_steps": len(cached_steps),
                    })
                    logger.info("[Replay] All steps replayed and verified successfully")
                    return {"success": True, "steps": cached_steps, "message": "Cache replay successful"}
                else:
                    _resume_from_failed_at = replay_result["failed_at"]
                    _resume_screenshot_b64 = replay_result["screenshot_b64"]
                    completed_replay_steps = replay_result["completed_steps"]
                    successful_steps = list(completed_replay_steps)
                    iteration_offset = len(successful_steps)
                    _resume_completed_steps = list(completed_replay_steps)
                    # Identify the cached step record that failed
                    if _resume_from_failed_at is not None and cached_steps and _resume_from_failed_at < len(cached_steps):
                        _resume_failed_step = cached_steps[_resume_from_failed_at]
                    await self._notify("status", {
                        "status": "replay_failed_fallback",
                        "message": (
                            f"Cache replay failed at step {(_resume_from_failed_at or 0) + 1}, "
                            f"resuming with AI from that step "
                            f"({iteration_offset} step(s) already completed via replay)"
                        ),
                    })

            # Check cancellation after replay phase (covers both: cancelled-during-replay
            # and the case where replay failed and would otherwise fall into AI execution)
            if self._cancelled:
                await emit_grand_total()
                await self._notify("complete", {
                    "success": False,
                    "message": "Task cancelled by user",
                    "total_steps": len(successful_steps),
                })
                return {"success": False, "steps": successful_steps, "message": "Task cancelled"}

            # 3. Analyse & optimise the test case (only when no cache hit)
            await self._notify("status", {"status": "analyzing_testcase", "message": "Analysing and optimising test case..."})
            await self._notify("ai_message", {"messages": ["🔍 Sending test case to AI for analysis and optimisation..."]})
            analysis = await self._analyze_test_case(task)
            optimized_task = analysis["optimized_task"]
            analysis_input_tokens = analysis["input_tokens"]
            analysis_output_tokens = analysis["output_tokens"]
            analysis_cost_usd = analysis["cost_usd"]

            cost_msg = (
                f"tokens: input={analysis['input_tokens']} output={analysis['output_tokens']} "
                f"cost=${analysis['cost_usd']:.6f}"
            )
            if optimized_task != task:
                await self._notify("testcase_optimized", {
                    "original": task,
                    "optimized": optimized_task,
                })
                await self._notify("ai_message", {"messages": [
                    "✅ Test case optimised. Optimised version will be used for execution.",
                    f"💰 Analysis cost — {cost_msg}",
                    f"📋 Optimised test case:\n{optimized_task}",
                ]})
                logger.info(f"[Analysis] Test case optimised. {cost_msg}")
            else:
                await self._notify("ai_message", {"messages": [
                    "ℹ️ Test case analysis complete — no changes needed, using original.",
                    f"💰 Analysis cost — {cost_msg}",
                ]})
                logger.info(f"[Analysis] No changes. {cost_msg}")

            # Check cancellation after test-case analysis (before starting the expensive
            # main-model API call)
            if self._cancelled:
                await emit_grand_total()
                await self._notify("complete", {
                    "success": False,
                    "message": "Task cancelled by user",
                    "total_steps": len(successful_steps),
                })
                return {"success": False, "steps": successful_steps, "message": "Task cancelled"}

            # 4. AI-driven execution
            await self._notify("status", {"status": "planning"})

            # Use the screenshot captured at replay failure to avoid screen state drift;
            # otherwise take a fresh screenshot.
            if _resume_screenshot_b64:
                screenshot_b64 = _resume_screenshot_b64
            else:
                screenshot_b64 = await self._take_screenshot()
            await self._notify("screenshot", {"screenshot": screenshot_b64, "phase": "initial"})

            # Build task context — include resume hint when picking up after a replay failure
            resume_log_lines: list[str] = []
            if iteration_offset > 0 and _resume_from_failed_at is not None:
                # Summarise completed steps
                completed_summary_lines = []
                for s in _resume_completed_steps:
                    reason = s.get("reason") or s.get("action_detail", "")
                    completed_summary_lines.append(f"  - Step {s['step_index']}: {reason}")
                completed_summary = "\n".join(completed_summary_lines) if completed_summary_lines else "  (none)"

                # Describe the failed step
                failed_step_num = _resume_from_failed_at + 1
                if _resume_failed_step:
                    failed_reason = _resume_failed_step.get("reason") or _resume_failed_step.get("action_detail", "unknown")
                    failed_desc = f"Step {failed_step_num}: {failed_reason}"
                else:
                    failed_desc = f"Step {failed_step_num}"

                task_context = (
                    f"{optimized_task}\n\n"
                    f"[Resume Context]\n"
                    f"The following steps were already completed successfully via cached replay:\n"
                    f"{completed_summary}\n\n"
                    f"The replay then failed at {failed_desc}.\n"
                    f"The attached screenshot shows the screen state at that point of failure.\n"
                    f"Please analyse the screen and continue the task from step {failed_step_num}.\n"
                    f"Do NOT re-execute steps 1 to {iteration_offset}."
                )

                resume_log_lines = [
                    "📋 Resume context sent to AI:",
                    "   Steps already completed via replay:",
                    *[f"   {line.strip()}" for line in completed_summary_lines],
                    f"   ❌ Failed at: {failed_desc}",
                    f"   ▶️ AI will continue from step {failed_step_num}",
                ]
            else:
                task_context = optimized_task

            # First model request
            await self._notify("ai_message", {"messages": [
                f"🔗 Connecting to Azure OpenAI ({settings.AZURE_OPENAI_ENDPOINT})",
                f"🤖 Model: {settings.AZURE_OPENAI_MODEL}  |  Screen: {settings.DISPLAY_WIDTH}x{settings.DISPLAY_HEIGHT}  |  Env: {settings.ENVIRONMENT}",
                *([
                    f"⏭️ Resuming from step {_resume_from_failed_at + 1} ({iteration_offset} step(s) already done via replay)",
                    *resume_log_lines,
                ] if iteration_offset > 0 else []),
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
                        {"type": "input_text", "text": task_context},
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
                await emit_grand_total()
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
                    await emit_grand_total()
                    await self._notify("complete", {
                        "success": False,
                        "message": "Task cancelled by user",
                        "total_steps": len(successful_steps),
                    })
                    return {"success": False, "steps": successful_steps, "message": "Task cancelled"}

                if not hasattr(response, "output") or not response.output:
                    break

                # Offset step numbers so they continue from where replay left off
                step_index = iteration_offset + iteration + 1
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
                    # Collect all visible text from the response output —
                    # covers both type=="text" items and type=="message" items
                    # whose text lives inside a content array.
                    text_outputs = []
                    for it in response.output:
                        it_type = getattr(it, "type", "")
                        if it_type == "text":
                            t = getattr(it, "text", "") or ""
                            if t:
                                text_outputs.append(t)
                        elif hasattr(it, "content") and it.content:
                            for c in it.content:
                                c_type = getattr(c, "type", "")
                                if c_type in ("output_text", "text") or hasattr(c, "text"):
                                    t = getattr(c, "text", "") or ""
                                    if t:
                                        text_outputs.append(t)
                    combined_text = " ".join(t.strip() for t in text_outputs if t.strip())

                    # Heuristic: detect end-of-task wrap-up questions → treat as complete, do not auto-reply
                    end_of_task_phrases = (
                        "anything else", "is there anything", "anything you'd like",
                        "anything you would like", "anything more", "let me know if",
                        "feel free to", "would you like me to do anything",
                        "further assistance", "further help", "anything specific",
                        "any other", "any additional",
                    )
                    lower_text = combined_text.lower() if combined_text else ""
                    is_end_of_task = any(p in lower_text for p in end_of_task_phrases)

                    if is_end_of_task:
                        # Only save as verify if this is a genuine task response (not auto-reply follow-up)
                        if not _just_auto_replied and (combined_text or reasoning_messages):
                            _last_verbal_output = {
                                "text": combined_text,
                                "reasoning": reasoning_messages,
                            }
                        await self._notify("status", {"status": "ai_done", "message": "AI considers task complete"})
                        break

                    # Heuristic: mid-task confirmation question → auto-reply to keep going
                    confirmation_phrases = ("?", "should i", "shall i", "do you want", "would you like", "proceed")
                    is_asking = combined_text and any(p in lower_text for p in confirmation_phrases)

                    if is_asking and iteration < max_iterations - 1:
                        # Save the pre-confirmation verdict as the verify candidate before auto-replying
                        if not _just_auto_replied and (combined_text or reasoning_messages):
                            _last_verbal_output = {
                                "text": combined_text,
                                "reasoning": reasoning_messages,
                            }
                        await self._notify("ai_message", {"messages": [
                            f"🔄 AI asked for confirmation, auto-replying to proceed: '{combined_text[:120]}'",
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
                                input=[{
                                    "role": "user",
                                    "content": "Yes, please proceed autonomously. Do not ask for confirmation again.",
                                }],
                                truncation="auto",
                                reasoning={"generate_summary": "concise"},
                            )
                        except Exception as e:
                            logger.error(f"Auto-reply API call failed: {e}")
                            await self._notify("error", {"message": f"Auto-reply failed: {str(e)}"})
                            break
                        _just_auto_replied = True
                        continue  # re-enter the loop with the new response

                    # No computer_call, not end-of-task, not asking — genuine task-complete text.
                    # Only save if it's not a follow-up to our own injected "proceed" message.
                    if not _just_auto_replied and (combined_text or reasoning_messages):
                        _last_verbal_output = {
                            "text": combined_text,
                            "reasoning": reasoning_messages,
                        }
                    _just_auto_replied = False
                    await self._notify("status", {"status": "ai_done", "message": "AI considers task complete"})
                    break

                computer_call = computer_calls[0]
                call_id = computer_call.call_id
                action = computer_call.action

                # A computer_call means the AI moved past any confirmation — clear the flag
                # so the eventual final text response is captured as the verify step.
                _just_auto_replied = False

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
                        await emit_grand_total()
                        await self._notify("complete", {
                            "success": False,
                            "message": "Task cancelled by user",
                            "total_steps": len(successful_steps),
                        })
                        return {"success": False, "steps": successful_steps, "message": "Task cancelled"}

                    action_result = await self.executor.execute(action)

                    screenshot_b64 = await self._take_screenshot()

                    await self._notify("step", {
                        "step_index": step_index,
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
                            "step_index": step_index,
                            "retry": retry + 1,
                        })

                # Record successful steps
                if action_result and action_result["success"]:
                    successful_steps.append({
                        "step_index": step_index,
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
                    await emit_grand_total()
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
            await emit_grand_total()

            # Append the AI's final verbal output as a non-replayable verification step
            if _last_verbal_output and successful_steps:
                verify_text = _last_verbal_output["text"] or " | ".join(_last_verbal_output["reasoning"])
                verify_reason = " | ".join(_last_verbal_output["reasoning"]) if _last_verbal_output["reasoning"] else ""
                if verify_text:
                    successful_steps.append({
                        "step_index": iteration_offset + len(successful_steps) + 1,
                        "action_type": "verify",
                        "action_detail": verify_text[:500],
                        "action_raw": {},  # empty → replay engine skips this step
                        "reason": verify_reason,
                    })

            if successful_steps:
                save_successful_task(
                    task_description=task,
                    steps=successful_steps,
                    optimized_task=optimized_task,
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
                    "total_cost_usd": replay_cost_usd + analysis_cost_usd + ai_total_cost_usd,
                })
                return {"success": True, "steps": successful_steps, "message": "Task complete"}
            else:
                await self._notify("complete", {
                    "success": False,
                    "message": "No valid steps were executed",
                    "total_steps": 0,
                    "total_cost_usd": replay_cost_usd + analysis_cost_usd + ai_total_cost_usd,
                })
                return {"success": False, "steps": [], "message": "No steps executed"}

        except Exception as e:
            logger.exception("Task execution error")
            await self._notify("error", {"message": str(e)})
            return {"success": False, "steps": successful_steps, "message": str(e)}

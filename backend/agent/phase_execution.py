"""
Execution phase: main AI → action → screenshot loop.

Runs for up to ctx.max_iterations rounds.  Each round:
  1. Parses and logs the model response (usage, reasoning, computer_call).
  2. If no computer_call → handles text responses (end-of-task / confirmation).
  3. If computer_call → extracts and executes the action (mode-specific).
  4. Records the successful step in ctx.successful_steps.
  5. Sends the post-action screenshot back to the model.

Returns True if the loop was cut short by a cancellation signal, False otherwise.
Raises on unrecoverable API errors.
"""

import logging
from typing import Awaitable, Callable

from backend.agent.execution_context import ExecutionContext
from backend.agent.cost_tracker import CostTracker
from backend.agent.model_strategy import ModelStrategy
from backend.agent.action_serializer import describe_action

logger = logging.getLogger(__name__)


# ──────────────────────── Response parsing helpers ───────────────────

def _parse_response_output(
    response,
    cost_tracker: CostTracker,
    strategy: ModelStrategy,
) -> list[str]:
    """
    Build the raw-output log lines for one model response and accumulate
    token costs in cost_tracker.
    """
    raw_output_parts: list[str] = []
    resp_status = getattr(response, "status", "?")
    usage = getattr(response, "usage", None)
    usage_str = ""
    if usage:
        inp = getattr(usage, "input_tokens", 0) or 0
        out = getattr(usage, "output_tokens", 0) or 0
        input_details = getattr(usage, "input_tokens_details", None)
        cached_in = getattr(input_details, "cached_tokens", 0) or 0
        cache_write = (
            getattr(input_details, "cache_write_tokens", 0)
            or getattr(input_details, "cache_creation_tokens", 0)
            or getattr(usage, "cache_creation_input_tokens", 0)
            or 0
        )
        usage_str = cost_tracker.add_execution_tokens(
            inp,
            out,
            strategy.cost_input_per_m,
            strategy.cost_output_per_m,
            cached_input_tokens=cached_in,
            cache_write_tokens=cache_write,
            cost_cached_input_per_m=strategy.cost_cached_input_per_m,
            cost_cache_write_per_m=strategy.cost_cache_write_per_m,
        )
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
                    raw_output_parts.append(f"      {si + 1}. {st}")
            else:
                raw_output_parts.append(
                    f"[{idx}] 💭 AI thinking: (model returned no reasoning summary)"
                )
        elif item_type == "computer_call":
            action_obj = getattr(item, "action", None)
            if action_obj:
                raw_output_parts.append(
                    f"[{idx}] 🖥️ AI decided to execute: {describe_action(action_obj)}"
                )
                if hasattr(item, "pending_safety_checks") and item.pending_safety_checks:
                    for c in item.pending_safety_checks:
                        raw_output_parts.append(
                            f"      ⚠️ Safety check: [{c.code}] {c.message}"
                        )
            else:
                raw_output_parts.append(f"[{idx}] 🖥️ computer_call: (no action)")
        else:
            extracted = False
            if hasattr(item, "content") and item.content:
                for _ci, c in enumerate(item.content):
                    c_type = getattr(c, "type", "")
                    if c_type in ("output_text", "text") or hasattr(c, "text"):
                        text = getattr(c, "text", "")
                        if text.strip():
                            raw_output_parts.append(f"[{idx}] 📝 AI says: {text}")
                            extracted = True
            if not extracted:
                raw_output_parts.append(f"[{idx}] ❓ {item_type}: {str(item)[:200]}")

    return raw_output_parts


def _extract_reasoning(response) -> list[str]:
    """Return all reasoning summary strings from a model response."""
    messages: list[str] = []
    for item in response.output:
        if hasattr(item, "type") and item.type == "reasoning":
            if hasattr(item, "summary") and item.summary:
                for s in item.summary:
                    text = s if isinstance(s, str) else getattr(s, "text", "")
                    if text.strip():
                        messages.append(text)
    return messages


def _extract_text_output(response) -> str:
    """Concatenate all visible text items from a model response."""
    parts: list[str] = []
    for it in response.output:
        it_type = getattr(it, "type", "")
        if it_type == "text":
            t = getattr(it, "text", "") or ""
            if t:
                parts.append(t)
        elif hasattr(it, "content") and it.content:
            for c in it.content:
                c_type = getattr(c, "type", "")
                if c_type in ("output_text", "text") or hasattr(c, "text"):
                    t = getattr(c, "text", "") or ""
                    if t:
                        parts.append(t)
    return " ".join(p.strip() for p in parts if p.strip())


# ──────────────────────── Text-only response handler ─────────────────

async def _handle_no_computer_call(
    ctx: ExecutionContext,
    notify_fn: Callable,
    client,
    strategy: ModelStrategy,
    response_id: str,
    iteration: int,
    reasoning_messages: list[str],
    combined_text: str,
) -> tuple[bool, object]:
    """
    Handle a response that contains no computer_call.

    Returns
    -------
    (True,  None)         — loop should break (task done or unrecoverable).
    (False, new_response) — loop should continue with new_response.
    """
    end_of_task_phrases = (
        "test case passed", "test passed", "task completed", "task complete",
        "all steps completed", "all steps are complete", "final verdict: pass",
        "final verdict: fail", "final verdict: blocked", "test case failed",
        "test case blocked",
    )
    lower_text = combined_text.lower() if combined_text else ""
    is_end_of_task = any(p in lower_text for p in end_of_task_phrases)

    if is_end_of_task:
        if not ctx.just_auto_replied and (combined_text or reasoning_messages):
            ctx.last_verbal_output = {"text": combined_text, "reasoning": reasoning_messages}
        await notify_fn("status", {"status": "ai_done", "message": "AI considers task complete"})
        return True, None

    confirmation_phrases = ("?", "should i", "shall i", "do you want", "would you like", "proceed")
    is_asking = combined_text and any(p in lower_text for p in confirmation_phrases)

    if is_asking and iteration < ctx.max_iterations - 1:
        if not ctx.just_auto_replied and (combined_text or reasoning_messages):
            ctx.last_verbal_output = {"text": combined_text, "reasoning": reasoning_messages}
        await notify_fn("ai_message", {"messages": [
            f"🔄 AI asked for confirmation, auto-replying to proceed: '{combined_text[:120]}'",
        ]})
        try:
            new_response = await client.responses.create(
                model=strategy.model,
                previous_response_id=response_id,
                tools=strategy.tool_definitions,
                input=[{
                    "role": "user",
                    "content": "Yes, please proceed autonomously. Do not ask for confirmation again.",
                }],
                truncation="auto",
                reasoning=strategy.reasoning_param,
            )
        except Exception as e:
            logger.error(f"Auto-reply API call failed: {e}")
            await notify_fn("error", {"message": f"Auto-reply failed: {str(e)}"})
            return True, None
        ctx.just_auto_replied = True
        return False, new_response

    # A text-only reply that is not an explicit final verdict is not task
    # completion. This prevents the model from stopping after saying "Next
    # Action: click ..." without actually issuing its computer tool call.
    if iteration < ctx.max_iterations - 1:
        await notify_fn("ai_message", {"messages": [
            "⚠️ AI returned text without an action. Requesting the next UI action through the computer tool...",
        ]})
        try:
            return False, await client.responses.create(
                model=strategy.model,
                previous_response_id=response_id,
                tools=strategy.tool_definitions,
                tool_choice="required",
                input=[{
                    "role": "user",
                    "content": (
                        "The task is not complete. Execute the next required UI step now "
                        "using the computer tool. Do not describe the action as text."
                    ),
                }],
                truncation="auto",
                reasoning=strategy.reasoning_param,
            )
        except Exception as e:
            logger.error(f"Computer tool retry API call failed: {e}")
            await notify_fn("error", {"message": f"Computer tool retry failed: {str(e)}"})
            return True, None

    # The model exhausted its action budget without a final verdict.
    if not ctx.just_auto_replied and (combined_text or reasoning_messages):
        ctx.last_verbal_output = {"text": combined_text, "reasoning": reasoning_messages}
    ctx.just_auto_replied = False
    await notify_fn("status", {"status": "ai_done", "message": "AI stopped without a final computer action"})
    return True, None


# ──────────────────────── Main execution loop ─────────────────────────

async def run_execution_phase(
    ctx: ExecutionContext,
    notify_fn: Callable,
    client,
    executor,
    strategy: ModelStrategy,
    cost_tracker: CostTracker,
    initial_response,
    is_cancelled_fn: Callable[[], bool],
    capture_screenshot: Callable[[int, int], Awaitable[str]],
) -> bool:
    """
    Run the main AI→action execution loop.

    Mutates ctx.successful_steps and ctx.last_verbal_output.

    Returns
    -------
    True  — loop stopped because a cancellation signal was detected.
    False — loop completed normally (task done or max_iterations reached).

    Raises on unrecoverable API errors.
    """
    response = initial_response

    for iteration in range(ctx.max_iterations):
        # ── Cancellation check ──────────────────────────────
        if is_cancelled_fn():
            return True

        if not hasattr(response, "output") or not response.output:
            break

        step_index = ctx.iteration_offset + iteration + 1
        response_id = getattr(response, "id", "unknown")

        # ── Parse and log response ──────────────────────────
        raw_output_parts = _parse_response_output(response, cost_tracker, strategy)
        await notify_fn("ai_message", {"messages": [
            f"━━━ AI Response (round {iteration + 1}, id: {response_id}) ━━━",
            *raw_output_parts,
        ]})

        reasoning_messages = _extract_reasoning(response)
        if reasoning_messages:
            await notify_fn("reasoning", {
                "messages": reasoning_messages, "iteration": iteration + 1,
            })
        action_reason = " | ".join(reasoning_messages) if reasoning_messages else ""

        # ── Dispatch on response type ───────────────────────
        computer_calls = [
            it for it in response.output
            if hasattr(it, "type") and it.type == "computer_call"
        ]

        if not computer_calls:
            combined_text = _extract_text_output(response)
            should_break, new_response = await _handle_no_computer_call(
                ctx, notify_fn, client, strategy,
                response_id, iteration, reasoning_messages, combined_text,
            )
            if should_break:
                break
            response = new_response
            continue

        computer_call = computer_calls[0]
        call_id = computer_call.call_id
        # A computer_call means the AI moved past any confirmation.
        ctx.just_auto_replied = False

        # ── Safety checks ───────────────────────────────────
        acknowledged_checks = []
        if hasattr(computer_call, "pending_safety_checks") and computer_call.pending_safety_checks:
            checks = computer_call.pending_safety_checks
            await notify_fn("safety_check", {
                "checks": [{"code": c.code, "message": c.message} for c in checks],
            })
            acknowledged_checks = checks

        # ── Action extraction + execution (delegated to strategy) ────────
        action_result, screenshot_b64, action, action_reason = await strategy.run_computer_call(
            computer_call, executor, step_index, action_reason,
            ctx.max_retries, notify_fn, is_cancelled_fn, capture_screenshot,
        )
        if action_result is None:
            # Cancelled inside run_computer_call
            return True

        # ── Record successful step ───────────────────────────
        if action_result["success"]:
            ctx.successful_steps.append({
                "step_index": step_index,
                "action_type": action_result["action_type"],
                "action_detail": action_result["detail"],
                "action_raw": strategy.serialize_action(action),
                "reason": action_reason,
            })

        # ── Prepare next-round request ────────────────────────
        input_content = [{
            "type": "computer_call_output",
            "call_id": call_id,
            "output": strategy.screenshot_output(screenshot_b64),
        }]
        if acknowledged_checks:
            input_content[0]["acknowledged_safety_checks"] = [
                {"id": c.id, "code": c.code, "message": c.message}
                for c in acknowledged_checks
            ]

        if is_cancelled_fn():
            return True

        await notify_fn("ai_message", {"messages": [
            f"📤 Sending screenshot to AI for analysis (round {iteration + 2})...",
        ]})
        try:
            response = await client.responses.create(
                model=strategy.model,
                previous_response_id=response_id,
                tools=strategy.tool_definitions,
                input=input_content,
                truncation="auto",
                reasoning=strategy.reasoning_param,
            )
        except Exception as e:
            logger.error(f"API call failed: {e}")
            await notify_fn("error", {"message": f"API call failed: {str(e)}"})
            raise

    return False

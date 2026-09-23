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
import re
from typing import Awaitable, Callable

from backend.agent.execution_context import ExecutionContext
from backend.agent.cost_tracker import CostTracker
from backend.agent.model_strategy import ModelStrategy
from backend.agent.action_serializer import describe_action
from backend.agent.response_stream import create_response

logger = logging.getLogger(__name__)


# ──────────────────────── Response parsing helpers ───────────────────

def _parse_optimized_steps(optimized_task: str) -> dict[int, str]:
    """Return numbered optimized test-case steps keyed by their declared index."""
    steps: dict[int, str] = {}
    for match in re.finditer(r"(?m)^\s*(\d+)[.)]\s+(.+?)\s*$", optimized_task):
        steps[int(match.group(1))] = match.group(2).strip()
    return steps


def _resolve_test_step(
    optimized_steps: dict[int, str],
    model_text: str,
    fallback_step: int,
) -> tuple[int, str]:
    """Resolve CURRENT_STEP from model output and return its exact test-case text."""
    match = re.search(r"(?im)\bCURRENT_STEP\s*:\s*(\d+)\b", model_text)
    declared_step = int(match.group(1)) if match else fallback_step
    if declared_step not in optimized_steps:
        declared_step = fallback_step
    return declared_step, optimized_steps.get(declared_step, "")

def _parse_response_output(
    response,
    cost_tracker: CostTracker,
    strategy: ModelStrategy,
    action_index: int,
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
        if hasattr(usage, "model_dump"):
            raw_usage = usage.model_dump(mode="json", exclude_none=False)
        elif hasattr(usage, "to_dict"):
            raw_usage = usage.to_dict()
        else:
            raw_usage = dict(vars(usage))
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
            raw_usage=raw_usage,
            model=strategy.model,
        )
    raw_output_parts.append(f"Status: Action {action_index} {resp_status}{usage_str}")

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


def _extract_explicit_verdict(text: str) -> str | None:
    """Extract an anchored terminal verdict; PASS remains a success alias."""
    match = re.search(
        r"(?im)^\s*(?:\*\*)?final[_ ]verdict(?:\*\*)?\s*:\s*(?:\*\*)?(complete|pass|fail|blocked)\b",
        text,
    )
    if not match:
        return None
    verdict = match.group(1).upper()
    return "COMPLETE" if verdict == "PASS" else verdict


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
        "test case blocked", "successfully completed", "execution completed",
    )
    lower_text = combined_text.lower() if combined_text else ""
    normalized_text = lower_text.strip().rstrip(".!。！").strip()
    short_completion_replies = {
        "done",
        "finished",
        "complete",
        "completed",
        "task done",
        "all done",
        "success",
        "passed",
    }
    explicit_verdict = _extract_explicit_verdict(combined_text or "")
    is_end_of_task = bool(explicit_verdict) or (
        normalized_text in short_completion_replies
        or any(p in lower_text for p in end_of_task_phrases)
    )

    if is_end_of_task:
        if explicit_verdict:
            ctx.final_verdict = explicit_verdict
        elif "fail" in lower_text:
            ctx.final_verdict = "FAIL"
        elif "blocked" in lower_text:
            ctx.final_verdict = "BLOCKED"
        else:
            ctx.final_verdict = "COMPLETE"
        if combined_text or reasoning_messages:
            ctx.last_verbal_output = {"text": combined_text, "reasoning": reasoning_messages}
        await notify_fn("status", {
            "status": "ai_done",
            "message": f"AI finished with verdict: {ctx.final_verdict}",
        })
        return True, None

    # Ambiguous text receives one neutral completion check. Never assert that
    # the task is unfinished: doing so can make the model repeat or modify work
    # that was already completed.
    if iteration < ctx.max_iterations - 1 and not ctx.just_auto_replied:
        await notify_fn("ai_message", {"messages": [
            "🔎 Verifying whether the task is complete before allowing another action...",
        ]})
        try:
            new_response = await create_response(
                client,
                notify_fn,
                iteration=ctx.iteration_offset + iteration + 2,
                model=strategy.model,
                previous_response_id=response_id,
                tools=strategy.tool_definitions,
                input=[{
                    "role": "user",
                    "content": (
                        "Review the original task and the current screen. Do not repeat or modify "
                        "work that is already complete. If every requested step is complete, reply "
                        "with `FINAL_VERDICT: COMPLETE` and a concise result. A task that was "
                        "already satisfied before this check is also COMPLETE, never BLOCKED. If "
                        "the task failed, reply with `FINAL_VERDICT: FAIL`. Use `FINAL_VERDICT: "
                        "BLOCKED` only when a required step cannot be completed because of a real "
                        "external blocker or missing required information. Only when a required "
                        "step is genuinely unfinished should you issue the next computer tool call."
                    ),
                }],
                truncation="auto",
                reasoning=strategy.reasoning_param,
            )
            ctx.just_auto_replied = True
            return False, new_response
        except Exception as e:
            logger.error(f"Completion check API call failed: {e}")
            await notify_fn("error", {"message": f"Completion check failed: {str(e)}"})
            return True, None

    # Repeated ambiguous text or exhausted response budget must not trigger an
    # action. Stop safely and report the lack of a definitive verdict.
    if not ctx.just_auto_replied and (combined_text or reasoning_messages):
        ctx.last_verbal_output = {"text": combined_text, "reasoning": reasoning_messages}
    ctx.final_verdict = "BLOCKED"
    await notify_fn("status", {
        "status": "ai_done",
        "message": "AI stopped safely without a definitive completion verdict",
    })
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
    optimized_steps = _parse_optimized_steps(ctx.optimized_task)
    if ctx.resume_failed_step:
        failed_test_steps = ctx.resume_failed_step.get("test_step_indices", [])
        failed_step_index = (
            failed_test_steps[0]
            if failed_test_steps
            else ctx.resume_failed_step.get("step_index")
        )
        if isinstance(failed_step_index, int) and failed_step_index in optimized_steps:
            ctx.current_test_step = failed_step_index

    for iteration in range(ctx.max_iterations):
        # ── Cancellation check ──────────────────────────────
        if is_cancelled_fn():
            return True

        if not hasattr(response, "output") or not response.output:
            break

        action_sequence_index = ctx.iteration_offset + iteration + 1
        response_id = getattr(response, "id", "unknown")

        reasoning_messages = _extract_reasoning(response)
        combined_text = _extract_text_output(response)
        model_step_context = "\n".join([combined_text, *reasoning_messages])
        step_index, test_step_reason = _resolve_test_step(
            optimized_steps,
            model_step_context,
            ctx.current_test_step,
        )
        # ── Parse and log response ──────────────────────────
        raw_output_parts = _parse_response_output(response, cost_tracker, strategy, action_sequence_index)
        await notify_fn("ai_message", {"messages": [
            f"━━━ AI Response (round {iteration + 1}, id: {response_id}) ━━━",
            *raw_output_parts,
        ]})
        await cost_tracker.emit_current_cost(
            notify_fn,
            phase="execution",
            action_index=action_sequence_index,
        )

        if reasoning_messages:
            await notify_fn("reasoning", {
                "messages": reasoning_messages, "iteration": iteration + 1,
            })
        # ── Dispatch on response type ───────────────────────
        computer_calls = [
            it for it in response.output
            if hasattr(it, "type") and it.type == "computer_call"
        ]
        if test_step_reason:
            ctx.current_test_step = step_index
            action_reason = test_step_reason
        else:
            step_index = action_sequence_index
            action_reason = " | ".join(reasoning_messages) if reasoning_messages else ""
        conflicting_verdict = _extract_explicit_verdict(combined_text)
        if computer_calls and conflicting_verdict:
            ctx.final_verdict = conflicting_verdict
            ctx.last_verbal_output = {"text": combined_text, "reasoning": reasoning_messages}
            await notify_fn("assistant_output", {
                "text": combined_text,
                "iteration": iteration + 1,
            })
            await notify_fn("status", {
                "status": "ai_done",
                "message": f"AI finished with verdict: {ctx.final_verdict}",
            })
            logger.warning("Ignoring computer call emitted alongside terminal verdict %s", conflicting_verdict)
            break

        if not computer_calls:
            if combined_text:
                await notify_fn("assistant_output", {
                    "text": combined_text,
                    "iteration": iteration + 1,
                })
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
            response = await create_response(
                client,
                notify_fn,
                iteration=ctx.iteration_offset + iteration + 2,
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

    if ctx.final_verdict is None:
        ctx.final_verdict = "BLOCKED"
    return False

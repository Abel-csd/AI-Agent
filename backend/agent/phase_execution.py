"""
Execution phase: main AI → action → screenshot loop.

Runs for up to ctx.max_iterations action-capable rounds, followed by a
read-only consumption of the last action's response. Each round:
  1. Parses and logs the model response (usage, reasoning, computer_call).
  2. If no computer_call → handles text responses (end-of-task / confirmation).
  3. If computer_call → extracts and executes the action (mode-specific).
  4. Records the successful step in ctx.successful_steps.
  5. Sends the post-action screenshot back to the model.

Returns True if the loop was cut short by a cancellation signal, False otherwise.
Raises on unrecoverable API errors.
"""

import asyncio
import logging
import re
from typing import Awaitable, Callable

from openai import BadRequestError

from backend.config import settings
from backend.agent.context_window import (
    RecordingExecutor, build_rollover_input, is_image_limit_error,
    is_previous_response_not_found, serialize_attempt_action,
)
from backend.agent.execution_context import ExecutionContext
from backend.agent.cost_tracker import CostTracker
from backend.agent.model_strategy import ModelStrategy
from backend.agent.action_serializer import describe_action
from backend.agent.response_stream import create_response
from backend.agent.step_semantics import attach_observation, extract_action_semantics
from backend.agent.step_progress import notify_test_step

logger = logging.getLogger(__name__)


def _is_missing_computer_call(error: BadRequestError, call_id: str) -> bool:
    """Only retry the specific upstream association failure for this call."""
    body = error.body
    if not isinstance(body, dict):
        return False
    detail = body.get("error", body)
    if not isinstance(detail, dict):
        return False
    message = detail.get("message", "")
    return (
        error.status_code == 400
        and isinstance(message, str)
        and re.search(
            rf"No tool call found for computer call with call_id {re.escape(call_id)}(?:\.|$)",
            message,
        ) is not None
    )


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
    *,
    include_reasoning: bool = True,
    include_assistant_text: bool = True,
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
        cached_in = CostTracker.extract_cached_input_tokens(usage)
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

    for item in response.output:
        item_type = getattr(item, "type", "unknown")
        if item_type == "text":
            if include_assistant_text:
                raw_output_parts.append(f"📝 AI says: {item.text}")
        elif item_type == "reasoning":
            if not include_reasoning:
                continue
            summaries = []
            if hasattr(item, "summary") and item.summary:
                for s in item.summary:
                    t = s if isinstance(s, str) else getattr(s, "text", "")
                    if t.strip():
                        summaries.append(t)
            if summaries:
                raw_output_parts.append("💭 AI thinking:")
                for si, st in enumerate(summaries):
                    raw_output_parts.append(f"      {si + 1}. {st}")
            else:
                raw_output_parts.append(
                    "💭 AI thinking: (model returned no reasoning summary)"
                )
        elif item_type == "computer_call":
            action_obj = getattr(item, "action", None)
            if action_obj:
                raw_output_parts.append(
                    f"🖥️ AI decided to execute: {describe_action(action_obj)}"
                )
                if hasattr(item, "pending_safety_checks") and item.pending_safety_checks:
                    for c in item.pending_safety_checks:
                        raw_output_parts.append(
                            f"      ⚠️ Safety check: [{c.code}] {c.message}"
                        )
            else:
                raw_output_parts.append("🖥️ computer_call: (no action)")
        else:
            extracted = False
            if hasattr(item, "content") and item.content:
                for c in item.content:
                    c_type = getattr(c, "type", "")
                    if c_type in ("output_text", "text") or hasattr(c, "text"):
                        text = getattr(c, "text", "")
                        if text.strip():
                            extracted = True
                            if include_assistant_text:
                                raw_output_parts.append(f"📝 AI says: {text}")
            if not extracted:
                raw_output_parts.append(f"❓ {item_type}: {str(item)[:200]}")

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
    *,
    capture_screenshot: Callable[[int, int], Awaitable[str]] | None = None,
    is_cancelled_fn: Callable[[], bool] = lambda: False,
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
            request = dict(
                model=strategy.model,
                instructions=strategy.system_instructions,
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
            next_iteration = ctx.iteration_offset + iteration + 2
            try:
                new_response = await create_response(
                    client, notify_fn, iteration=next_iteration, **request,
                )
            except Exception as error:
                if not is_previous_response_not_found(error, response_id) or capture_screenshot is None:
                    raise
                await notify_fn("ai_message", {"messages": [
                    "⚠️ Previous AI response is unavailable during the completion check. "
                    "Recovering with task history and a fresh screenshot; "
                    "no desktop action will be repeated.",
                ]})
                if is_cancelled_fn():
                    return True, None
                screenshot_b64 = await capture_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)
                if is_cancelled_fn():
                    return True, None
                request.pop("previous_response_id")
                request["input"] = build_rollover_input(
                    ctx, screenshot_b64, next_iteration=next_iteration,
                    latest_response_text="\n".join([combined_text, *reasoning_messages]),
                ) + request["input"]
                new_response = await create_response(
                    client, notify_fn, iteration=next_iteration, **request,
                )
                ctx.response_chain_images = 1
                ctx.context_rollovers += 1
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
    pending_observation: dict | None = None
    pending_live_observation: dict | None = None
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

    # The final action still needs its screenshot response consumed: finalize
    # streams, account usage, attach observations and read the terminal verdict.
    # That extra response must never execute another action or request a reply.
    for iteration in range(ctx.max_iterations + int(ctx.max_iterations > 0)):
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
        if pending_observation is not None:
            attach_observation(pending_observation, model_step_context, response_id)
            pending_observation = None
        if pending_live_observation is not None:
            attach_observation(pending_live_observation, model_step_context, response_id)
            pending_live_observation = None
        action_semantics = extract_action_semantics(model_step_context)
        step_index, test_step_reason = _resolve_test_step(
            optimized_steps,
            model_step_context,
            ctx.current_test_step,
        )
        await notify_test_step(ctx, notify_fn, step_index, iteration=action_sequence_index)
        if combined_text:
            await notify_fn("assistant_output", {
                "text": combined_text,
                "iteration": action_sequence_index,
            })
        if reasoning_messages:
            await notify_fn("reasoning", {
                "messages": reasoning_messages,
                "iteration": action_sequence_index,
            })

        # ── Parse and log response ──────────────────────────
        raw_output_parts = _parse_response_output(
            response,
            cost_tracker,
            strategy,
            action_sequence_index,
            include_reasoning=False,
            include_assistant_text=False,
        )
        await notify_fn("ai_message", {"messages": [
            f"━━━ AI Response (round {iteration + 1}, id: {response_id}) ━━━",
            *raw_output_parts,
        ]})
        await cost_tracker.emit_current_cost(
            notify_fn,
            phase="execution",
            action_index=action_sequence_index,
        )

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
        action_reason = action_semantics.get("purpose") or action_reason
        conflicting_verdict = _extract_explicit_verdict(combined_text)
        if computer_calls and conflicting_verdict:
            ctx.final_verdict = conflicting_verdict
            ctx.last_verbal_output = {"text": combined_text, "reasoning": reasoning_messages}
            await notify_fn("status", {
                "status": "ai_done",
                "message": f"AI finished with verdict: {ctx.final_verdict}",
            })
            logger.warning("Ignoring computer call emitted alongside terminal verdict %s", conflicting_verdict)
            break

        if not computer_calls:
            should_break, new_response = await _handle_no_computer_call(
                ctx, notify_fn, client, strategy,
                response_id, iteration, reasoning_messages, combined_text,
                capture_screenshot=capture_screenshot, is_cancelled_fn=is_cancelled_fn,
            )
            if should_break:
                if is_cancelled_fn():
                    return True
                break
            response = new_response
            continue

        if iteration >= ctx.max_iterations:
            ctx.final_verdict = "BLOCKED"
            ctx.last_verbal_output = {"text": combined_text, "reasoning": reasoning_messages}
            await notify_fn("status", {
                "status": "ai_done",
                "message": "Action budget exhausted; no additional computer action was executed",
            })
            break

        # Never execute one call and silently leave another unanswered.
        if len(computer_calls) != 1:
            raise ValueError("Expected exactly one computer call per response")
        computer_call = computer_calls[0]
        call_id = getattr(computer_call, "call_id", None)
        if (
            not isinstance(call_id, str) or not call_id
            or not isinstance(response_id, str) or not response_id or response_id == "unknown"
        ):
            raise ValueError("Computer call is missing its call_id or source response ID")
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
        call_actions = getattr(computer_call, "actions", None)
        if call_actions is None:
            call_action = getattr(computer_call, "action", None)
            call_actions = [call_action] if call_action is not None else []
        live_receipt = {
            "action_index": action_sequence_index,
            "test_step_index": step_index,
            "source_call_id": call_id,
            "source_response_id": response_id,
            "purpose": action_reason,
            "expected_outcome": action_semantics.get("expected_outcome", ""),
            "requested_actions": [serialize_attempt_action(item) for item in call_actions],
            "actions": [],
            "execution_status": "in_progress",
            "runner_acknowledged_safety_checks": [
                {"id": c.id, "code": c.code, "message": c.message} for c in acknowledged_checks
            ],
        }
        ctx.live_execution_log.append(live_receipt)
        try:
            action_result, screenshot_b64, action, action_reason = await strategy.run_computer_call(
                computer_call, RecordingExecutor(executor, live_receipt["actions"]), step_index, action_reason,
                ctx.max_retries, notify_fn, is_cancelled_fn, capture_screenshot,
            )
        except (Exception, asyncio.CancelledError):
            live_receipt["execution_status"] = "interrupted"
            raise
        if action_result is None:
            # Cancelled inside run_computer_call
            live_receipt["execution_status"] = "interrupted"
            return True
        live_receipt["execution_status"] = "returned"
        live_receipt["reported_call_result"] = {
            "success": action_result["success"],
            "action_type": action_result["action_type"],
            "detail": action_result["detail"],
        }
        pending_live_observation = live_receipt

        # ── Record successful step ───────────────────────────
        if action_result["success"]:
            recorded_step = {
                "step_index": step_index,
                "action_type": action_result["action_type"],
                "action_detail": action_result["detail"],
                "action_raw": strategy.serialize_action(action),
                "reason": action_reason,
                "test_step_description": test_step_reason,
                "original_step_indices": ctx.step_source_map.get(step_index, []),
                "source_call_id": call_id,
                "source_response_id": response_id,
                **action_semantics,
            }
            ctx.successful_steps.append(recorded_step)
            # Screenshot-only calls have no replayable action or checkpoint.
            if recorded_step["action_raw"].get("type") != "screenshot":
                pending_observation = recorded_step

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
        # Keep the computer-result turn free of unrelated user messages. The
        # backend binds the next observation via pending_observation; the model
        # does not need to echo API bookkeeping IDs to create that association.
        rollover = ctx.response_chain_images >= settings.RESPONSE_CHAIN_MAX_IMAGES
        missing_call_retried = False
        # At most: linked request, identical missing-call retry, independent handoff.
        # A failed independent handoff is never recursively retried or re-executed.
        for attempt in range(3):
            request = {
                "model": strategy.model,
                "instructions": strategy.system_instructions,
                "tools": strategy.tool_definitions,
                "input": input_content,
                "truncation": "auto",
                "reasoning": strategy.reasoning_param,
            }
            if rollover:
                await notify_fn("ai_message", {"messages": [
                    f"Image context handoff {ctx.context_rollovers + 1}: "
                    f"starting a fresh response chain (previous chain: {ctx.response_chain_images} images). "
                    "Keeping task requirements, execution receipts and the latest screenshot; "
                    "the last desktop action will NOT be repeated.",
                ]})
                if is_cancelled_fn():
                    return True
                request["input"] = build_rollover_input(
                    ctx, screenshot_b64,
                    next_iteration=ctx.iteration_offset + iteration + 2,
                    latest_response_text=model_step_context,
                )
            else:
                request["previous_response_id"] = response_id
            try:
                response = await create_response(
                    client,
                    notify_fn,
                    iteration=ctx.iteration_offset + iteration + 2,
                    **request,
                )
                # Commit counts only after a successful response, not for retries.
                if rollover:
                    ctx.response_chain_images = 1
                    ctx.context_rollovers += 1
                else:
                    ctx.response_chain_images += 1
                break
            except Exception as e:
                logger.warning(
                    "Computer follow-up rejected: model=%s response_id=%s call_id=%s "
                    "attempt=%s error_type=%s status=%s request_id=%s",
                    strategy.model, response_id, call_id, attempt + 1, type(e).__name__,
                    getattr(e, "status_code", None), getattr(e, "request_id", None),
                )
                if not rollover and (
                    is_image_limit_error(e) or is_previous_response_not_found(e, response_id)
                ):
                    if is_previous_response_not_found(e, response_id):
                        await notify_fn("ai_message", {"messages": [
                            "⚠️ Previous AI response is unavailable. Recovering with a fresh "
                            "response chain, task history and the latest screenshot; "
                            "the desktop action will NOT be repeated.",
                        ]})
                    rollover = True
                    continue
                if not rollover and not missing_call_retried and isinstance(e, BadRequestError) and _is_missing_computer_call(e, call_id):
                    missing_call_retried = True
                    await notify_fn("ai_message", {"messages": [
                        "⚠️ API could not associate the screenshot with its computer call. "
                        "Retrying the same result once; the desktop action will NOT be repeated.",
                        f"Response: {response_id}; call: {call_id}; "
                        f"request: {getattr(e, 'request_id', None) or 'unavailable'}",
                    ]})
                    if is_cancelled_fn():
                        return True
                    continue
                # core.run_task owns the single terminal error notification.
                raise

    if ctx.final_verdict is None:
        ctx.final_verdict = "BLOCKED"
    return False

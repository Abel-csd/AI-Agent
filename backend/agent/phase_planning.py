"""
Planning phase: take the initial screenshot, build the task context prompt
(including any replay-resume hint), and send the first request to the AI model.

Returns (response, screenshot_b64) for the execution phase to continue from.
"""

import logging
from typing import Awaitable, Callable

from backend.config import settings
from backend.agent.screenshot import take_screenshot
from backend.agent.execution_context import ExecutionContext
from backend.agent.model_strategy import ModelStrategy
from backend.agent.response_stream import create_response

logger = logging.getLogger(__name__)


def _stored_reason(step: dict) -> str:
    reason = step.get("reason", "")
    return " | ".join(reason) if isinstance(reason, list) else reason


def build_task_context(ctx: ExecutionContext) -> tuple[str, list[str]]:
    """
    Construct the prompt text and resume log lines from execution context.

    Returns
    -------
    (task_context, resume_log_lines)
      task_context    — text to send as the user message to the AI
      resume_log_lines — list of display strings for the frontend (empty when no resume)
    """
    if ctx.iteration_offset > 0 and ctx.resume_from_failed_at is not None:
        # Build a human-readable summary of steps already done
        completed_summary_lines = []
        for s in ctx.resume_completed_steps:
            reason = _stored_reason(s) or s.get("action_detail", "")
            test_steps = s.get("test_step_indices") or [s.get("step_index")]
            completed_summary_lines.append(f"  - Test step(s) {test_steps}: {reason}")
        completed_summary = (
            "\n".join(completed_summary_lines) if completed_summary_lines else "  (none)"
        )

        failed_step_num = ctx.resume_from_failed_at + 1
        if ctx.resume_failed_step:
            failed_test_steps = (
                ctx.resume_failed_step.get("test_step_indices")
                or [ctx.resume_failed_step.get("step_index", failed_step_num)]
            )
            failed_step_num = failed_test_steps[0]
            failed_reason = _stored_reason(ctx.resume_failed_step) or ctx.resume_failed_step.get("action_detail", "unknown")
            failed_desc = f"Step {failed_step_num}: {failed_reason}"
        else:
            failed_desc = f"Step {failed_step_num}"

        task_context = (
            f"{ctx.optimized_task}\n\n"
            f"[Resume Context]\n"
            f"The following steps were already completed successfully via cached replay:\n"
            f"{completed_summary}\n\n"
            f"The replay then failed at {failed_desc}.\n"
            f"The attached screenshot shows the screen state at that point of failure.\n"
            f"Please analyse the screen and continue the task from step {failed_step_num}.\n"
            f"Do NOT re-execute optimized test steps before step {failed_step_num}."
        )

        resume_log_lines = [
            "📋 Resume context sent to AI:",
            "   Steps already completed via replay:",
            *[f"   {line.strip()}" for line in completed_summary_lines],
            f"   ❌ Failed at: {failed_desc}",
            f"   ▶️ AI will continue from step {failed_step_num}",
        ]
    else:
        task_context = ctx.optimized_task
        resume_log_lines = []

    return task_context, resume_log_lines


async def run_planning_phase(
    ctx: ExecutionContext,
    notify_fn: Callable,
    strategy: ModelStrategy,
    capture_screenshot: Callable[[int, int], Awaitable[str]] = take_screenshot,
) -> tuple[object, str]:
    """
    Capture the initial screenshot, build the context prompt, and submit the
    first request to the AI model.

    Returns
    -------
    (response, screenshot_b64)
    """
    # Use the screenshot captured at replay failure to avoid state drift;
    # otherwise take a fresh one.
    if ctx.resume_screenshot_b64:
        screenshot_b64 = ctx.resume_screenshot_b64
    else:
        screenshot_b64 = await capture_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)
    await notify_fn("screenshot", {"screenshot": screenshot_b64, "phase": "initial"})

    task_context, resume_log_lines = build_task_context(ctx)

    await notify_fn("ai_message", {"messages": [
        f"🔗 Connecting to Azure OpenAI ({settings.AZURE_OPENAI_ENDPOINT})",
        f"🤖 Model: {strategy.mode_label}  |  Screen: {settings.DISPLAY_WIDTH}x{settings.DISPLAY_HEIGHT}  |  Env: {settings.ENVIRONMENT}",
        *([
            f"⏭️ Resuming from step {ctx.resume_from_failed_at + 1} "
            f"({ctx.iteration_offset} step(s) already done via replay)",
            *resume_log_lines,
        ] if ctx.iteration_offset > 0 else []),
        "📤 Sending initial screenshot + task description, waiting for AI analysis...",
    ]})

    response = await create_response(
        strategy.client,
        notify_fn,
        iteration=ctx.iteration_offset + 1,
        model=strategy.model,
        tools=strategy.tool_definitions,
        instructions=strategy.system_instructions,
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
        reasoning=strategy.reasoning_param,
        truncation="auto",
    )

    await notify_fn("ai_message", {"messages": [
        f"📥 AI response received (response_id: {getattr(response, 'id', 'N/A')})",
    ]})

    return response, screenshot_b64

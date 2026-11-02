"""
Analysis phase: optimise the user's test case with the selected task model.

The raw user input is sent to the selected model together with
TESTCASE_ANALYSIS_PROMPT.  The model returns a flattened, step-by-step
version of the task that the main execution model can follow more reliably.
"""

import logging
from typing import Callable

from backend.agent.prompt import TESTCASE_ANALYSIS_PROMPT
from backend.agent.execution_context import ExecutionContext
from backend.agent.step_progress import step_source_map
from backend.agent.cost_tracker import CostTracker  # also used for compute_cost

logger = logging.getLogger(__name__)


async def _call_analysis_api(
    client,
    task: str,
    model: str,
    cost_input_per_m: float,
    cost_output_per_m: float,
) -> dict:
    """
    Call the vision model to optimise / flatten the task description.

    Returns
    -------
    dict with keys: optimized_task, step_source_map, input_tokens, output_tokens, cost_usd
    """
    result = {
        "optimized_task": task,
        "step_source_map": step_source_map(task, task),
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_input_tokens": 0,
        "cost_usd": 0.0,
        "usage_record": None,
    }
    try:
        response = await client.responses.create(
            model=model,
            input=[
                {"role": "system", "content": TESTCASE_ANALYSIS_PROMPT},
                {"role": "user",   "content": task},
            ],
            truncation="auto",
        )

        usage = getattr(response, "usage", None)
        if usage:
            if hasattr(usage, "model_dump"):
                raw_usage = usage.model_dump(mode="json", exclude_none=False)
            elif hasattr(usage, "to_dict"):
                raw_usage = usage.to_dict()
            else:
                raw_usage = dict(vars(usage))
            inp = getattr(usage, "input_tokens", 0) or 0
            out = getattr(usage, "output_tokens", 0) or 0
            result["input_tokens"] = inp
            result["output_tokens"] = out
            result["cached_input_tokens"] = CostTracker.extract_cached_input_tokens(usage)
            result["cost_usd"] = CostTracker.compute_cost(
                inp, out,
                cost_input_per_m,
                cost_output_per_m,
            )
            result["usage_record"] = {
                "model": model,
                "raw_usage": raw_usage,
                "pricing_usd_per_million": {
                    "input": cost_input_per_m,
                    "output": cost_output_per_m,
                },
                "estimated_cost_usd": result["cost_usd"],
            }

        # Extract text between the expected markers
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
                result["step_source_map"] = step_source_map(task, optimized, raw_text)

    except Exception as e:
        logger.error(f"Test-case analysis failed, using original task: {e}")

    return result


async def run_analysis_phase(
    ctx: ExecutionContext,
    notify_fn: Callable,
    client,
    model: str,
    cost_input_per_m: float,
    cost_output_per_m: float,
    cost_tracker: CostTracker,
) -> None:
    """
    Run the analysis phase. Sets ctx.optimized_task and accumulates costs.
    """
    await notify_fn("status", {
        "status": "analyzing_testcase",
        "message": "Analysing and optimising test case...",
    })
    await notify_fn("ai_message", {
        "messages": ["🔍 Sending test case to AI for analysis and optimisation..."],
    })

    if ctx.execution_type == "cost_saving":
        ctx.execution_type = "cost_saving_ai"
    analysis = await _call_analysis_api(
        client,
        ctx.task,
        model,
        cost_input_per_m,
        cost_output_per_m,
    )
    ctx.optimized_task = analysis["optimized_task"]
    ctx.step_source_map = analysis.get("step_source_map", step_source_map(ctx.task, ctx.optimized_task))
    cost_tracker.add_analysis(analysis)
    await cost_tracker.emit_current_cost(notify_fn, phase="analysis")

    cost_msg = (
        f"tokens: input={analysis['input_tokens']} output={analysis['output_tokens']} "
        f"cost=${analysis['cost_usd']:.6f}"
    )

    if ctx.optimized_task != ctx.task:
        await notify_fn("testcase_optimized", {
            "original": ctx.task,
            "optimized": ctx.optimized_task,
        })
        await notify_fn("ai_message", {"messages": [
            "✅ Test case optimised. Optimised version will be used for execution.",
            f"💰 Analysis cost — {cost_msg}",
            f"📋 Optimised test case:\n{ctx.optimized_task}",
        ]})
        logger.info(f"[Analysis] Test case optimised. {cost_msg}")
    else:
        await notify_fn("ai_message", {"messages": [
            "ℹ️ Test case analysis complete — no changes needed, using original.",
            f"💰 Analysis cost — {cost_msg}",
        ]})
        logger.info(f"[Analysis] No changes. {cost_msg}")

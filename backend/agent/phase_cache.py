"""
Cache phase: look up previously saved steps, attempt replay, handle fallback.

Returns (early_exit, result_dict):
  early_exit=True  → cache hit + replay succeeded (or was cancelled); caller should
                      return result_dict immediately.
  early_exit=False → no cache hit, or replay failed partway; ctx has been mutated
                      with resume state and caller should continue with AI execution.
"""

import logging
from typing import Callable

from backend.agent.execution_context import ExecutionContext
from backend.agent.cost_tracker import CostTracker
from backend.agent.replay_summary import build_replay_summary

logger = logging.getLogger(__name__)


async def run_cache_phase(
    ctx: ExecutionContext,
    notify_fn: Callable,
    replay_engine,
    cost_tracker: CostTracker,
) -> tuple[bool, dict | None]:
    """
    Check cache, attempt replay, and update ctx with resume state on partial failure.

    Returns
    -------
    (True,  result_dict) — caller should return result_dict immediately.
    (False, None)        — no cache hit or partial replay failure; continue with AI.
    """
    await notify_fn("status", {"status": "checking_cache"})
    cached_steps = await replay_engine.try_replay_cached(
        ctx.task, ctx.team_id, test_case_id=ctx.test_case_id, cost_tracker=cost_tracker,
    )

    if not cached_steps:
        return False, None

    ctx.execution_type = "cost_saving"
    await notify_fn("status", {"status": "replaying"})
    logger.info(f"[Replay] Starting replay of {len(cached_steps)} cached steps")
    replay_result = await replay_engine.replay_steps(
        cached_steps, task_description=ctx.task, execution_log=ctx.replay_execution_log,
        cost_tracker=cost_tracker,
    )
    cost_tracker.add_replay(replay_result)
    await cost_tracker.emit_current_cost(notify_fn, phase="replay")

    if replay_result["ok"]:
        await cost_tracker.emit_grand_total(notify_fn)
        await notify_fn("assistant_output", {
            "text": build_replay_summary(cached_steps, ctx.replay_execution_log),
        })
        await notify_fn("complete", {
            "success": True,
            "message": "Cached operation steps replayed successfully",
            "total_steps": len(cached_steps),
        })
        logger.info("[Replay] All steps replayed and verified successfully")
        return True, {
            "success": True,
            "steps": cached_steps,
            "message": "Cache replay successful",
            "from_cache": True,
            "optimized_task": ctx.optimized_task,
        }

    # Replay failed partway — populate resume state so the AI phase can pick up.
    ctx.resume_from_failed_at = replay_result["failed_at"]
    ctx.resume_screenshot_b64 = replay_result["screenshot_b64"]
    completed_replay_steps = replay_result["completed_steps"]
    ctx.successful_steps = list(completed_replay_steps)
    ctx.iteration_offset = len(ctx.successful_steps)
    ctx.resume_completed_steps = list(completed_replay_steps)

    if replay_result.get("cancelled"):
        return True, {
            "success": False, "steps": ctx.successful_steps,
            "message": "Task cancelled", "from_cache": True,
        }

    if (
        ctx.resume_from_failed_at is not None
        and cached_steps
        and ctx.resume_from_failed_at < len(cached_steps)
    ):
        ctx.resume_failed_step = cached_steps[ctx.resume_from_failed_at]

    await notify_fn("status", {
        "status": "replay_failed_fallback",
        "message": (
            f"Cache replay failed at step {(ctx.resume_from_failed_at or 0) + 1}, "
            f"resuming with AI from that step "
            f"({ctx.iteration_offset} step(s) already completed via replay)"
        ),
    })
    return False, None

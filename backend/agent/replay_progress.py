"""Replay execution evidence is distinct from a verified replacement recording."""

from copy import deepcopy

from backend.agent.execution_context import ExecutionContext
from backend.agent.task_memory import coalesce_replay_steps


INCOMPLETE_RECORDING_MESSAGE = (
    "The completeness of this recording could not be confirmed. "
    "The existing cache has been kept unchanged; make a fresh non-cache recording instead."
)


def unresolved_executions(execution_log: list[dict]) -> list[dict]:
    """An attempted action may have changed the desktop, even on an error."""
    return [
        entry for entry in execution_log
        if entry.get("actions")
        and entry.get("verification_status") not in {"passed", "skipped"}
        and not _recovered_execution(entry)
    ]


def _recovered_execution(entry: dict) -> bool:
    checkpoint = entry.get("recovery_checkpoint")
    if (
        entry.get("recovery_status") != "passed"
        or entry.get("verification_status") != "failed"
        or entry.get("execution_status") != "succeeded"
        or not entry.get("actions")
        or any(not isinstance(action, dict) or action.get("status") != "succeeded"
               for action in entry["actions"])
        or not isinstance(checkpoint, dict)
    ):
        return False
    raw = checkpoint.get("action_raw", {})
    if not isinstance(raw, dict):
        return False
    actions = raw.get("actions", []) if raw.get("type") == "batch" else []
    attempted = [action.get("action_raw") for action in entry["actions"]]
    return bool(actions) and actions[:len(attempted)] == attempted


def finalize_recovered_recording(ctx: ExecutionContext) -> None:
    """Keep the executed failed checkpoint and verify its recovery at the end."""
    if ctx.final_verdict not in {"PASS", "COMPLETE"} or not ctx.resume_failed_step:
        return
    unresolved = unresolved_executions(ctx.replay_execution_log)
    if len(unresolved) != 1 or unresolved_live_executions(ctx.live_execution_log):
        return
    entry = unresolved[0]
    if (
        entry.get("execution_status") != "succeeded"
        or entry.get("verification_status") != "failed"
        or not entry.get("actions")
        or any(action.get("status") != "succeeded" for action in entry["actions"])
    ):
        return

    failed_step = deepcopy(ctx.resume_failed_step)
    failed_step["action_raw"] = {
        "type": "batch",
        "actions": [deepcopy(action["action_raw"]) for action in entry["actions"]],
    }
    prefix_length = len(ctx.resume_completed_steps)
    recovery_steps = [failed_step]
    absorbed_wait = entry.get("absorbed_wait")
    if absorbed_wait and absorbed_wait.get("execution_status") == "succeeded":
        recovery_steps.append({
            "action_type": "wait",
            "action_raw": {"type": "wait", "ms": absorbed_wait["duration_seconds"] * 1000},
            "test_step_indices": failed_step.get("test_step_indices", []),
        })
    recovery_steps.extend(ctx.successful_steps[prefix_length:])
    checkpoints = coalesce_replay_steps(recovery_steps, ctx.optimized_task)
    recovery = deepcopy(checkpoints[-1])
    recovery["action_raw"] = {
        "type": "batch",
        "actions": [
            action for checkpoint in checkpoints
            for action in checkpoint["action_raw"]["actions"]
        ],
    }
    recovery["test_step_indices"] = list(dict.fromkeys(
        index for checkpoint in checkpoints for index in checkpoint["test_step_indices"]
    ))
    if not recovery.get("expected_outcome"):
        recovery["expected_outcome"] = (
            recovery.get("observed_outcome")
            or (ctx.last_verbal_output or {}).get("text", "")
            or failed_step.get("expected_outcome", "")
        )
    recovery["recovery_steps"] = checkpoints
    for key in ("source_call_id", "source_response_id", "observation_response_id"):
        recovery.pop(key, None)
    # Normalize again so the displayed action detail describes the whole segment.
    recovery = coalesce_replay_steps([recovery], ctx.optimized_task)[0]
    recovery["replay_index"] = prefix_length + 1
    entry["recovery_status"] = "passed"
    entry["recovery_checkpoint"] = deepcopy(recovery)
    terminal_steps = [
        step for step in ctx.successful_steps[prefix_length:]
        if step.get("action_type") == "verify"
    ]
    ctx.successful_steps = ctx.successful_steps[:prefix_length] + [recovery] + terminal_steps


def unresolved_live_executions(execution_log: list[dict]) -> list[dict]:
    """A final successful batch member must not hide earlier failed attempts."""
    return [
        entry for entry in execution_log
        if entry.get("execution_status") != "returned"
        or not entry.get("reported_call_result", {}).get("success")
        or any(action.get("status") != "succeeded" for action in entry.get("actions", []))
    ]


def recording_metadata(
    execution_log: list[dict], *, live_execution_log: list[dict] | None = None,
    response_chain_images: int = 0, context_rollovers: int = 0,
) -> dict:
    unresolved = unresolved_executions(execution_log)
    unresolved_live = unresolved_live_executions(live_execution_log or [])
    return {
        "save_eligible": not unresolved and not unresolved_live,
        "reason": (
            "This run contains replay actions that were attempted but not verified. "
            "Saving only the verified prefix and recovery actions could omit required steps. "
            "The existing cache has been kept unchanged; make a fresh non-cache recording instead."
            if unresolved else (
                "This run contains failed or uncertain live action attempts. "
                "A successful final action does not establish a complete recording. "
                "The existing cache has been kept unchanged; make a fresh recording."
                if unresolved_live else ""
            )
        ),
        "execution_log": deepcopy(execution_log),
        **({
            "live_execution_log": deepcopy(live_execution_log),
            "response_chain_images": response_chain_images,
            "context_rollovers": context_rollovers,
        } if live_execution_log is not None else {}),
    }


def can_save_recording(metadata: dict | None) -> bool:
    """Require a server-side decision and recheck its execution evidence."""
    if not isinstance(metadata, dict) or metadata.get("save_eligible") is not True:
        return False
    entries = metadata.get("execution_log")
    if not isinstance(entries, list):
        return False
    live_entries = metadata.get("live_execution_log", [])
    if not isinstance(live_entries, list) or any(
        not isinstance(entry, dict)
        or not isinstance(entry.get("reported_call_result"), dict)
        or not isinstance(entry.get("actions"), list)
        or any(not isinstance(action, dict) for action in entry["actions"])
        for entry in live_entries
    ):
        return False
    if unresolved_live_executions(live_entries):
        return False
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("actions"), list):
            return False
        if entry["actions"] and (
            entry.get("execution_status") != "succeeded"
            or (
                entry.get("verification_status") not in {"passed", "skipped"}
                and not _recovered_execution(entry)
            )
            or any(not isinstance(action, dict) or action.get("status") != "succeeded"
                   for action in entry["actions"])
        ):
            return False
    return True
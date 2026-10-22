"""Replay execution evidence is distinct from a verified replacement recording."""

from copy import deepcopy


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
    ]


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
            or entry.get("verification_status") not in {"passed", "skipped"}
            or any(not isinstance(action, dict) or action.get("status") != "succeeded"
                   for action in entry["actions"])
        ):
            return False
    return True
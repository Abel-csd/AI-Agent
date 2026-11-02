"""
Test-case storage module.
Test cases are created manually and grouped by team. Historical records with
captured steps remain readable for backwards compatibility and replay.
"""

import json
import os
import hashlib
import threading
import tempfile
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from typing import Optional
from difflib import SequenceMatcher
from functools import wraps

from backend.agent.action_serializer import describe_action
from backend.agent.case_expectations import promote_observation_expectations
from backend.models.schemas import ExecutionStepUpdateRequest, validate_execution_action


DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data")
MEMORY_FILE = os.path.join(DATA_DIR, "task_memory.json")

# Similarity only nominates a candidate; replay requires AI confirmation or an exact case ID.
SIMILARITY_THRESHOLD = 0.85
_MEMORY_LOCK = threading.RLock()


def _locked(function):
    @wraps(function)
    def synchronized(*args, **kwargs):
        with _MEMORY_LOCK:
            return function(*args, **kwargs)
    return synchronized


def task_revision(record: dict) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)


@_locked
def _load_memory() -> list[dict]:
    """Load task memory"""
    _ensure_data_dir()
    if not os.path.exists(MEMORY_FILE):
        return []
    with open(MEMORY_FILE, "r", encoding="utf-8") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return []


@_locked
def _save_memory(memory: list[dict]):
    """Save task memory"""
    _ensure_data_dir()
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(memory, f, ensure_ascii=False, indent=2)


@_locked
def migrate_observation_expectations(backup_path: str) -> dict[str, int]:
    """Back up and atomically migrate existing cases without rewriting recording identity."""
    with open(MEMORY_FILE, "rb") as file:
        before = file.read()
    memory = json.loads(before)
    if not isinstance(memory, list):
        raise ValueError("Task memory must be a list")
    updated_cases = updated_steps = 0
    for record in memory:
        changed = promote_observation_expectations(record.get("steps", []))
        updated_cases += bool(changed)
        updated_steps += changed
    stats = {"updated_cases": updated_cases, "updated_steps": updated_steps}
    if not updated_steps:
        return stats
    with open(backup_path, "xb") as backup:
        backup.write(before)
        backup.flush()
        os.fsync(backup.fileno())
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=os.path.dirname(MEMORY_FILE), delete=False) as file:
            temporary_path = file.name
            json.dump(memory, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        with open(MEMORY_FILE, "rb") as file:
            if file.read() != before:
                raise ValueError("Task memory changed during migration; retry with a new backup path")
        os.replace(temporary_path, MEMORY_FILE)
        temporary_path = None
    finally:
        if temporary_path is not None:
            os.unlink(temporary_path)
    return stats


def _compute_similarity(text_a: str, text_b: str) -> float:
    """Compute similarity between two text strings (0~1)"""
    return SequenceMatcher(None, text_a.lower().strip(), text_b.lower().strip()).ratio()


def _task_hash(task_description: str, team_id: str = "") -> str:
    """Generate a stable ID for a test case within a team."""
    source = f"{team_id}:{task_description.strip().lower()}"
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def _raw_actions(action_raw: dict) -> list[dict]:
    """Return replayable leaf actions from either a single action or a batch."""
    if not action_raw:
        return []
    actions = action_raw.get("actions", []) if action_raw.get("type") == "batch" else [action_raw]
    return [action for action in actions if action.get("type") != "screenshot"]


def count_execution_steps(steps: list[dict]) -> int:
    """Count replayable execution checkpoints without discarding stored evidence."""
    return sum(
        1 for step in steps
        if step.get("action_type") not in {"verify", "screenshot"}
        and _raw_actions(step.get("action_raw", {}))
    )


def _optimized_steps(optimized_task: str) -> dict[int, str]:
    """Parse optimized test-case lines into their original numbered steps."""
    import re

    return {
        int(match.group(1)): match.group(2).strip()
        for match in re.finditer(r"(?m)^\s*(\d+)[.)]\s+(.+?)\s*$", optimized_task)
    }


def coalesce_replay_steps(steps: list[dict], optimized_task: str = "") -> list[dict]:
    """Normalize replay records without merging separate execution checkpoints.

    The historical name is retained for callers. A test-step number or reason
    describes intent, not execution identity: several computer calls may share
    both. Keep each call's batch intact and never infer coverage of other test
    steps. This must be idempotent across candidate creation, save and lookup.
    Legacy merged batches remain readable; their lost boundaries cannot be
    reconstructed from the leaf actions alone.
    """
    replay_steps: list[dict] = []
    optimized_steps = _optimized_steps(optimized_task)
    for step in steps:
        actions = _raw_actions(step.get("action_raw", {}))
        if not actions or step.get("action_type") in {"verify", "screenshot"}:
            continue

        test_indices = step.get("test_step_indices", [step.get("step_index")]) or []
        test_indices = [index for index in test_indices if isinstance(index, int)]
        reason = step.get("reason", "")
        reasons = reason if isinstance(reason, list) else [reason] if reason else []
        if not reasons and not step.get("manual_edit_at") and test_indices and all(index in optimized_steps for index in test_indices):
            reasons = [optimized_steps[index] for index in test_indices]
        normalized = {
            "replay_index": len(replay_steps) + 1,
            "action_type": "batch",
            "action_detail": " → ".join(
                describe_action(SimpleNamespace(**action)) for action in actions
            ),
            "action_raw": {"type": "batch", "actions": deepcopy(actions)},
            "test_step_indices": test_indices,
            "reason": list(reasons),
        }
        if isinstance(step.get("original_step_indices"), list):
            normalized["original_step_indices"] = [index for index in step["original_step_indices"] if type(index) is int and index > 0]
        if step.get("action_detail_source") == "user":
            normalized["action_detail"] = step.get("action_detail", "")
        # Preserve per-call evidence through candidate/save/cache normalization.
        # The parent test description is context, never an action's criterion.
        for key in (
            "purpose", "purpose_source", "expected_outcome", "observed_outcome",
            "observation_source", "source_call_id", "source_response_id",
            "observation_response_id", "test_step_description",
            "expected_outcome_source", "action_detail_source", "manual_edit_at",
            "original_expected_outcome", "original_expected_outcome_source", "expected_outcome_basis",
        ):
            if isinstance(step.get(key), str):
                normalized[key] = step[key]
        if isinstance(step.get("recovery_steps"), list):
            normalized["recovery_steps"] = deepcopy(step["recovery_steps"])
        replay_steps.append(normalized)
    return replay_steps


# ────────────────────────────── Public Interface ──────────────────────────────

@_locked
def find_matching_task(user_input: str, team_id: str = "shared", test_case_id: str = "") -> Optional[dict]:
    """
    Search the memory store for a task matching the user input.
    Compares against `task_description` (raw original input) and `optimized_task`
    and uses the highest similarity score. A same-team case ID takes precedence;
    similarity candidates still require AI confirmation before replay.

    Returns
    -------
    dict | None
        The matching task record (containing a steps field), or None if not found.
    """
    memory = _load_memory()
    test_case_id = test_case_id.strip()
    if test_case_id:
        identified = next(
            (record for record in memory
             if record.get("team_id", "shared") == team_id
             and record.get("test_case_id") == test_case_id),
            None,
        )
        if identified is not None:
            identified["match_by"] = "id"
            identified["match_score"] = 1.0
            identified["steps"] = coalesce_replay_steps(
                identified.get("steps", []), identified.get("optimized_task", ""),
            )
            return identified
    best_match = None
    best_score = 0.0

    for record in memory:
        if record.get("team_id", "shared") != team_id or not record.get("steps"):
            continue
        score = _compute_similarity(user_input, record["task_description"])
        # Also compare against optimized_task if present
        optimized = record.get("optimized_task", "")
        if optimized:
            score = max(score, _compute_similarity(user_input, optimized))
        if score > best_score:
            best_score = score
            best_match = record

    if best_match and best_score >= SIMILARITY_THRESHOLD:
        best_match["match_by"] = "similarity"
        best_match["match_score"] = best_score
        best_match["steps"] = coalesce_replay_steps(
            best_match.get("steps", []),
            best_match.get("optimized_task", ""),
        )
        return best_match

    return None


@_locked
def save_replay_task(
    task_description: str,
    optimized_task: str,
    steps: list[dict],
    team_id: str,
    test_case_id: str = "",
) -> dict:
    """Save replayable steps using recorded observations as future replay criteria."""
    cleaned_description = task_description.strip()
    test_case_id = test_case_id.strip()
    replayable_steps = coalesce_replay_steps(steps, optimized_task)
    if not cleaned_description:
        raise ValueError("Test case description cannot be empty")
    if not replayable_steps:
        raise ValueError("This run has no replayable steps")
    promote_observation_expectations(replayable_steps)

    with _MEMORY_LOCK:
        memory = _load_memory()
        record = next(
            (item for item in memory
             if item.get("team_id", "shared") == team_id
             and test_case_id and item.get("test_case_id") == test_case_id),
            None,
        )
        if record is None:
            record = next(
                (
                    item for item in memory
                    if item.get("team_id", "shared") == team_id
                    and item.get("task_description", "").casefold() == cleaned_description.casefold()
                    and (not test_case_id or not item.get("test_case_id"))
                ),
                None,
            )
        now = datetime.utcnow().isoformat()
        if record is None:
            record = {
                "task_id": (
                    hashlib.sha256(f"{team_id}:id:{test_case_id}".encode("utf-8")).hexdigest()[:16]
                    if test_case_id else _task_hash(cleaned_description, team_id)
                ),
                "task_description": cleaned_description,
                "team_id": team_id,
                "created_at": now,
                "created_manually": False,
            }
            memory.append(record)

        record["optimized_task"] = optimized_task.strip()
        if test_case_id:
            record["test_case_id"] = test_case_id
        record["task_description"] = cleaned_description
        record["steps"] = replayable_steps
        record["updated_at"] = now
        record["success_count"] = record.get("success_count", 0) + 1
        _save_memory(memory)
        return record


@_locked
def create_manual_test_case(task_description: str, team_id: str) -> dict:
    """Create a test case explicitly entered by a user.

    Runs never create or update test cases. New manual cases deliberately have
    no replay steps; the agent executes them normally when selected.
    """
    cleaned_description = task_description.strip()
    if not cleaned_description:
        raise ValueError("Test case description cannot be empty")

    memory = _load_memory()
    if any(
        record.get("team_id", "shared") == team_id
        and record.get("task_description", "").casefold() == cleaned_description.casefold()
        for record in memory
    ):
        raise ValueError("This team already has the same test case")

    record = {
        "task_id": _task_hash(cleaned_description, team_id),
        "task_description": cleaned_description,
        "optimized_task": "",
        "steps": [],
        "metadata": {},
        "team_id": team_id,
        "created_at": datetime.utcnow().isoformat(),
        "success_count": 0,
        "created_manually": True,
    }
    memory.append(record)
    _save_memory(memory)
    return record


@_locked
def update_test_case(
    task_id: str, team_id: str, task_description: str, test_case_id: str | None = None,
) -> Optional[dict]:
    """Update a case without changing its internal identity or replay steps."""
    cleaned_description = task_description.strip()
    if not cleaned_description:
        raise ValueError("Test case description cannot be empty")

    memory = _load_memory()
    record = next(
        (
            item for item in memory
            if item.get("task_id") == task_id and item.get("team_id", "shared") == team_id
        ),
        None,
    )
    if record is None:
        return None
    if cleaned_description.casefold() != record.get("task_description", "").casefold() and any(
        item.get("task_id") != task_id
        and item.get("team_id", "shared") == team_id
        and item.get("task_description", "").casefold() == cleaned_description.casefold()
        for item in memory
    ):
        raise ValueError("This team already has the same test case")
    if test_case_id is not None:
        if not isinstance(test_case_id, str) or len(test_case_id.strip()) > 200:
            raise ValueError("Test Case ID must be a string of at most 200 characters")
        test_case_id = test_case_id.strip()
        if test_case_id and any(
            item.get("task_id") != task_id
            and item.get("team_id", "shared") == team_id
            and item.get("test_case_id") == test_case_id
            for item in memory
        ):
            raise ValueError("This team already has the same Test Case ID")
        record["test_case_id"] = test_case_id

    record["task_description"] = cleaned_description
    record["updated_at"] = datetime.utcnow().isoformat()
    _save_memory(memory)
    return record


@_locked
def update_execution_step(task_id: str, team_id: str, step_position: int, payload: ExecutionStepUpdateRequest) -> Optional[dict]:
    """Edit one stored checkpoint without replacing or renumbering its neighbors."""
    memory = _load_memory()
    record = next((item for item in memory if item.get("task_id") == task_id and item.get("team_id", "shared") == team_id), None)
    if record is None or step_position < 0 or step_position >= len(record.get("steps", [])):
        return None
    if payload.revision != task_revision(record):
        raise ValueError("Stale task revision")
    step = record["steps"][step_position]
    changes = payload.model_dump(exclude={"revision"})
    try:
        if changes["action_raw"] == validate_execution_action(step.get("action_raw", {})):
            changes["action_raw"] = deepcopy(step["action_raw"])
    except ValueError:
        pass
    action_changed = changes["action_raw"] != step.get("action_raw", {})
    detail_changed = changes["action_detail"] != step.get("action_detail", "")
    if action_changed and not detail_changed:
        changes["action_detail"] = " → ".join(describe_action(SimpleNamespace(**action)) for action in _raw_actions(changes["action_raw"]))
    if all(value == step.get(key, [] if key in {"reason", "test_step_indices"} else "") for key, value in changes.items()):
        return {"task": record, "revision": task_revision(record)}
    now = datetime.utcnow().isoformat()
    for field, source in (("purpose", "purpose_source"), ("expected_outcome", "expected_outcome_source"), ("observed_outcome", "observation_source")):
        if changes[field] != step.get(field, ""):
            step[source] = "user"
    if detail_changed:
        step["action_detail_source"] = "user"
    elif action_changed:
        step["action_detail_source"] = "generated"
    if action_changed:
        step["action_type"] = changes["action_raw"]["type"]
    step.update(deepcopy(changes))
    step["manual_edit_at"] = now
    record["updated_at"] = now
    _save_memory(memory)
    return {"task": record, "revision": task_revision(record)}


@_locked
def list_all_tasks(team_id: Optional[str] = None, include_steps: bool = False) -> list[dict]:
    """List saved tasks, optionally including execution steps for detail views."""
    memory = _load_memory()
    if team_id:
        memory = [record for record in memory if record.get("team_id", "shared") == team_id]
    tasks = []
    for record in memory:
        task = {
            "task_id": record["task_id"],
            "test_case_id": record.get("test_case_id", ""),
            "task_description": record["task_description"],
            "optimized_task": record.get("optimized_task", ""),
            "step_count": len(record.get("steps", [])),
            "success_count": record.get("success_count", 0),
            "created_at": record.get("created_at", ""),
            "team_id": record.get("team_id", "shared"),
            "created_manually": record.get("created_manually", False),
            "revision": task_revision(record),
        }
        if include_steps:
            task["steps"] = record.get("steps", [])
        tasks.append(task)
    return tasks


@_locked
def delete_task(task_id: str) -> bool:
    """Delete a record by task_id"""
    memory = _load_memory()
    new_memory = [r for r in memory if r.get("task_id") != task_id]
    if len(new_memory) == len(memory):
        return False
    _save_memory(new_memory)
    return True


@_locked
def delete_team_test_case(task_id: str, team_id: str) -> bool:
    """Delete a test case only when it belongs to the requested team."""
    memory = _load_memory()
    new_memory = [
        record for record in memory
        if not (record.get("task_id") == task_id and record.get("team_id", "shared") == team_id)
    ]
    if len(new_memory) == len(memory):
        return False
    _save_memory(new_memory)
    return True


@_locked
def delete_all_team_test_cases(team_id: str) -> int:
    """Delete every test case owned by a deleted team and return the count."""
    memory = _load_memory()
    new_memory = [record for record in memory if record.get("team_id", "shared") != team_id]
    deleted_count = len(memory) - len(new_memory)
    if deleted_count:
        _save_memory(new_memory)
    return deleted_count


@_locked
def clear_all_tasks():
    """Clear all task memory"""
    _save_memory([])

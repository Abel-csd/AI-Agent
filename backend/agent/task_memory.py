"""
Test-case storage module.
Test cases are created manually and grouped by team. Historical records with
captured steps remain readable for backwards compatibility and replay.
"""

import json
import os
import hashlib
import threading
from datetime import datetime
from typing import Optional
from difflib import SequenceMatcher


DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data")
MEMORY_FILE = os.path.join(DATA_DIR, "task_memory.json")

# Similarity threshold: treat user input as the same request when similarity to a stored task exceeds this value
SIMILARITY_THRESHOLD = 0.85
_MEMORY_LOCK = threading.RLock()


def _ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)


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


def _save_memory(memory: list[dict]):
    """Save task memory"""
    _ensure_data_dir()
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(memory, f, ensure_ascii=False, indent=2)


def _compute_similarity(text_a: str, text_b: str) -> float:
    """Compute similarity between two text strings (0~1)"""
    return SequenceMatcher(None, text_a.lower().strip(), text_b.lower().strip()).ratio()


def _task_hash(task_description: str, team_id: str = "") -> str:
    """Generate a stable ID for a test case within a team."""
    source = f"{team_id}:{task_description.strip().lower()}"
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


# ────────────────────────────── Public Interface ──────────────────────────────

def find_matching_task(user_input: str, team_id: str = "shared") -> Optional[dict]:
    """
    Search the memory store for a task matching the user input.
    Compares against `task_description` (raw original input) and `optimized_task`
    and uses the highest similarity score.

    Returns
    -------
    dict | None
        The matching task record (containing a steps field), or None if not found.
    """
    memory = _load_memory()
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
        best_match["match_score"] = best_score
        return best_match

    return None


def save_replay_task(
    task_description: str,
    optimized_task: str,
    steps: list[dict],
    team_id: str,
) -> dict:
    """Save replayable steps, updating an exact manual case when it exists."""
    cleaned_description = task_description.strip()
    replayable_steps = [
        step for step in steps
        if step.get("action_raw") and step.get("action_type") not in {"verify", "screenshot"}
    ]
    if not cleaned_description:
        raise ValueError("Test case description cannot be empty")
    if not replayable_steps:
        raise ValueError("This run has no replayable steps")

    with _MEMORY_LOCK:
        memory = _load_memory()
        record = next(
            (
                item for item in memory
                if item.get("team_id", "shared") == team_id
                and item.get("task_description", "").casefold() == cleaned_description.casefold()
            ),
            None,
        )
        now = datetime.utcnow().isoformat()
        if record is None:
            record = {
                "task_id": _task_hash(cleaned_description, team_id),
                "task_description": cleaned_description,
                "team_id": team_id,
                "created_at": now,
                "created_manually": False,
            }
            memory.append(record)

        record["optimized_task"] = optimized_task.strip()
        record["steps"] = replayable_steps
        record["updated_at"] = now
        record["success_count"] = record.get("success_count", 0) + 1
        _save_memory(memory)
        return record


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


def update_test_case(task_id: str, team_id: str, task_description: str) -> Optional[dict]:
    """Update the text of a test case owned by the specified team."""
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
    if any(
        item.get("task_id") != task_id
        and item.get("team_id", "shared") == team_id
        and item.get("task_description", "").casefold() == cleaned_description.casefold()
        for item in memory
    ):
        raise ValueError("This team already has the same test case")

    record["task_description"] = cleaned_description
    record["updated_at"] = datetime.utcnow().isoformat()
    _save_memory(memory)
    return record


def list_all_tasks(team_id: Optional[str] = None) -> list[dict]:
    """List all saved tasks (summary only, without step details)"""
    memory = _load_memory()
    if team_id:
        memory = [record for record in memory if record.get("team_id", "shared") == team_id]
    return [
        {
            "task_id": r["task_id"],
            "task_description": r["task_description"],
            "optimized_task": r.get("optimized_task", ""),
            "step_count": len(r.get("steps", [])),
            "success_count": r.get("success_count", 0),
            "created_at": r.get("created_at", ""),
            "team_id": r.get("team_id", "shared"),
            "created_manually": r.get("created_manually", False),
        }
        for r in memory
    ]


def delete_task(task_id: str) -> bool:
    """Delete a record by task_id"""
    memory = _load_memory()
    new_memory = [r for r in memory if r.get("task_id") != task_id]
    if len(new_memory) == len(memory):
        return False
    _save_memory(new_memory)
    return True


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


def delete_all_team_test_cases(team_id: str) -> int:
    """Delete every test case owned by a deleted team and return the count."""
    memory = _load_memory()
    new_memory = [record for record in memory if record.get("team_id", "shared") != team_id]
    deleted_count = len(memory) - len(new_memory)
    if deleted_count:
        _save_memory(new_memory)
    return deleted_count


def clear_all_tasks():
    """Clear all task memory"""
    _save_memory([])

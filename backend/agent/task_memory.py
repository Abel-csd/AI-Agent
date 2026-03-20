"""
Task Memory module
Saves successfully executed operation steps so identical requests can be replayed directly.
"""

import json
import os
import hashlib
from datetime import datetime
from typing import Optional
from difflib import SequenceMatcher


DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data")
MEMORY_FILE = os.path.join(DATA_DIR, "task_memory.json")

# Similarity threshold: treat user input as the same request when similarity to a stored task exceeds this value
SIMILARITY_THRESHOLD = 0.85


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


def _task_hash(task_description: str) -> str:
    """Generate a hash ID from a task description"""
    return hashlib.sha256(task_description.strip().lower().encode("utf-8")).hexdigest()[:16]


# ────────────────────────────── Public Interface ──────────────────────────────

def find_matching_task(user_input: str) -> Optional[dict]:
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


def save_successful_task(
    task_description: str,
    steps: list[dict],
    metadata: Optional[dict] = None,
    optimized_task: Optional[str] = None,
):
    """
    Save a successful task execution record.

    Parameters
    ----------
    task_description : str
        The raw original user input (primary search key)
    steps : list[dict]
        List of successfully executed steps
    metadata : dict, optional
        Additional info such as environment, display_width, etc.
    optimized_task : str, optional
        The AI-optimised version of the task (stored as a secondary search key)
    """
    memory = _load_memory()
    task_id = _task_hash(task_description)

    # Re-sequence step indices to 1, 2, 3 ... regardless of AI loop iteration gaps
    reindexed_steps = [
        {**step, "step_index": idx + 1}
        for idx, step in enumerate(steps)
    ]

    # If a record with the same hash already exists, update it
    existing_idx = None
    for i, rec in enumerate(memory):
        if rec.get("task_id") == task_id:
            existing_idx = i
            break

    record = {
        "task_id": task_id,
        "task_description": task_description.strip(),
        "optimized_task": (optimized_task or "").strip(),
        "steps": reindexed_steps,
        "metadata": metadata or {},
        "created_at": datetime.utcnow().isoformat(),
        "success_count": 1,
    }

    if existing_idx is not None:
        existing = memory[existing_idx]
        new_count = existing.get("success_count", 0) + 1
        if existing.get("success_count", 0) >= 1:
            # Steps have already been proven — preserve them.
            # Only refresh optimized_task description and increment the counter.
            existing["success_count"] = new_count
            existing["optimized_task"] = (optimized_task or "").strip()
            _save_memory(memory)
            return existing
        else:
            record["success_count"] = new_count
            memory[existing_idx] = record
    else:
        memory.append(record)

    _save_memory(memory)
    return record


def list_all_tasks() -> list[dict]:
    """List all saved tasks (summary only, without step details)"""
    memory = _load_memory()
    return [
        {
            "task_id": r["task_id"],
            "task_description": r["task_description"],
            "optimized_task": r.get("optimized_task", ""),
            "step_count": len(r.get("steps", [])),
            "success_count": r.get("success_count", 0),
            "created_at": r.get("created_at", ""),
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


def clear_all_tasks():
    """Clear all task memory"""
    _save_memory([])

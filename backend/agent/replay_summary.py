"""Build test-step summaries from current replay evidence, not saved observations."""

import re

from backend.agent.task_memory import count_execution_steps


def _cell(value: str) -> str:
    return " ".join(str(value or "").split()).replace("|", "\\|") or "—"


def _observation(entry: dict) -> str:
    reply = str(entry.get("verification_reply") or "").strip()
    return re.sub(r"^(?:YES|NO)\b[\s:：,.—–-]*", "", reply, flags=re.IGNORECASE).strip()


def _outcome(step: dict, entry: dict | None, *, absorbed: bool = False) -> tuple[str, str]:
    if not entry:
        return "No current execution evidence", "NOT VERIFIED"
    execution = entry.get("execution_status")
    verification = entry.get("verification_status")
    observation = _observation(entry)
    if execution == "failed" or verification == "failed":
        return observation or "Execution or verification failed", "FAIL"
    if execution != "succeeded":
        return "Execution did not complete with verified evidence", "NOT VERIFIED"
    if absorbed:
        wait = entry["absorbed_wait"]
        if wait.get("execution_status") != "succeeded":
            return "Absorbed wait did not complete", "NOT VERIFIED"
        criterion = step.get("expected_outcome") or step.get("original_expected_outcome")
        if not str(criterion or "").strip():
            return "Wait absorbed into preceding checkpoint; no separate visual verification criterion", "NOT VERIFIED"
    if verification == "passed":
        return observation or "AI verification passed; no detailed observation was returned", "PASS"
    if verification == "skipped":
        return "Executed; no visual verification was performed", "NOT VERIFIED"
    return "Executed; no current verified observation was recorded", "NOT VERIFIED"


def build_replay_summary(steps: list[dict], execution_log: list[dict]) -> str:
    entries = {entry.get("replay_index"): entry for entry in execution_log}
    absorbed = {
        entry["absorbed_wait"].get("replay_index"): entry
        for entry in execution_log if isinstance(entry.get("absorbed_wait"), dict)
    }
    groups: dict[int | None, dict] = {}
    for position, step in enumerate(steps, 1):
        if not count_execution_steps([step]):
            continue
        replay_index = step.get("replay_index", position)
        entry = entries.get(replay_index)
        parent = absorbed.get(replay_index) if entry is None else None
        actual, status = _outcome(step, entry or parent, absorbed=parent is not None)
        raw_indices = step.get("test_step_indices")
        indices = sorted({
            index for index in raw_indices if type(index) is int and index > 0
        }) if isinstance(raw_indices, list) else []
        for index in indices or [None]:
            group = groups.setdefault(index, {"descriptions": [], "actual_result": "", "statuses": []})
            description = step.get("test_step_description")
            if description and description not in group["descriptions"]:
                group["descriptions"].append(description)
            group["actual_result"] = actual
            group["statuses"].append(status)

    rows = []
    all_passed = bool(groups) and None not in groups
    failed = False
    for index in sorted(groups, key=lambda value: (value is None, value or 0)):
        group = groups[index]
        statuses = group["statuses"]
        if "FAIL" in statuses:
            status = "FAIL"
        elif all(value == "PASS" for value in statuses):
            status = "PASS"
        else:
            status = "NOT VERIFIED"
        failed = failed or status == "FAIL"
        all_passed = all_passed and status == "PASS"
        description = "; ".join(group["descriptions"]) if index is not None else "Unmapped test step"
        rows.append(
            f"| {index if index is not None else '—'} | {_cell(description)} | "
            f"{_cell(group['actual_result'])} | {status} |"
        )

    last_observation = next((
        _observation(entry) for entry in reversed(execution_log)
        if entry.get("execution_status") == "succeeded"
        and entry.get("verification_status") == "passed" and _observation(entry)
    ), "")
    observed = (
        f"Last verified observation: {_cell(last_observation)}" if last_observation
        else "No current verified visual observation is available."
    )
    verdict = "FAIL" if failed else "COMPLETE"
    label = "FAIL" if failed else "PASS" if all_passed else "COMPLETE"
    if not rows:
        rows.append("| — | — | No replayable checkpoint evidence is available | NOT VERIFIED |")
    return "\n".join([
        f"FINAL_VERDICT: {verdict}",
        f"OBSERVED_OUTCOME: {observed}",
        "",
        f"**Replay test-step summary — {label}**",
        "Generated from this run's replay verification evidence.",
        "",
        "| Steps | Test step | Actual result | Status |",
        "|---|---|---|---|",
        *rows,
    ])

"""Persistent execution-report history for the reports page."""

import json
import os
from datetime import datetime, timezone
from uuid import uuid4


DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data")
REPORTS_FILE = os.path.join(DATA_DIR, "reports.json")


def _ensure_data_dir() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)


def _load_reports() -> list[dict]:
    _ensure_data_dir()
    if not os.path.exists(REPORTS_FILE):
        return []
    try:
        with open(REPORTS_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _save_reports(reports: list[dict]) -> None:
    _ensure_data_dir()
    with open(REPORTS_FILE, "w", encoding="utf-8") as file:
        json.dump(reports, file, ensure_ascii=False, indent=2)


def save_report(
    *,
    task_description: str,
    team_id: str,
    success: bool,
    message: str,
    total_steps: int,
    total_cost_usd: float,
    duration_seconds: float,
    mode: str | None,
    cost_details: dict | None = None,
    worker_id: str | None = None,
    status: str | None = None,
    logs: list[dict] | None = None,
    replay_recording: dict | None = None,
) -> dict:
    """Append one completed, failed, or cancelled run to report history."""
    report = {
        "report_id": uuid4().hex,
        "task_description": task_description,
        "team_id": team_id,
        "status": status or ("success" if success else "failed"),
        "message": message,
        "total_steps": total_steps,
        "total_cost_usd": round(float(total_cost_usd or 0), 6),
        "cost_details": cost_details or {},
        "duration_seconds": round(duration_seconds, 2),
        "mode": mode or "cua",
        "worker_id": worker_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "logs": logs or [],
    }
    if replay_recording is not None:
        report["replay_recording"] = replay_recording
    reports = _load_reports()
    reports.insert(0, report)
    _save_reports(reports)
    return report


def list_reports() -> list[dict]:
    """List report summaries newest first, excluding potentially large details."""
    return [
        {
            key: value
            for key, value in report.items()
            if key not in {"logs", "cost_details", "replay_recording"}
        }
        for report in _load_reports()
    ]


def get_report(report_id: str) -> dict | None:
    return next((report for report in _load_reports() if report.get("report_id") == report_id), None)


def delete_report(report_id: str) -> bool:
    reports = _load_reports()
    remaining_reports = [report for report in reports if report.get("report_id") != report_id]
    if len(remaining_reports) == len(reports):
        return False
    _save_reports(remaining_reports)
    return True

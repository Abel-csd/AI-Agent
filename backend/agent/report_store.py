"""Independent report documents and images, with a transactional summary index."""

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data")
REPORTS_FILE = os.path.join(DATA_DIR, "reports.json")
logger = logging.getLogger(__name__)
_REPORT_ID = re.compile(r"[0-9a-f]{32}\Z")
_IMAGE_ID = re.compile(r"[0-9a-f]{64}\.(png|jpeg|webp)\Z")
_INLINE_IMAGE = re.compile(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=\r\n]+)\Z")


def _store_dir() -> Path:
    return Path(REPORTS_FILE).with_suffix("")


def _atomic_write(path: Path, *, document=None, content: bytes | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            if content is not None:
                file.write(content)
            else:
                file.write(json.dumps(document, ensure_ascii=False, indent=2).encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _load_legacy_reports() -> list[dict]:
    source = Path(REPORTS_FILE)
    if not source.exists():
        return []
    with source.open("r", encoding="utf-8") as file:
        reports = json.load(file)
    if not isinstance(reports, list):
        raise ValueError("Legacy report history must be an array")
    return reports


def _execution_type(report: dict) -> str:
    if report.get("execution_type"):
        return report["execution_type"]
    logs = report.get("logs") or []
    messages = [entry.get("message", "") for entry in logs]
    replayed = "Status: replaying" in messages or any(entry.get("status") == "replaying" for entry in logs)
    if replayed:
        resumed_ai = any("Sending test case to AI for analysis" in message for message in messages)
        return "cost_saving_ai" if resumed_ai else "cost_saving"
    return "full_ai" if logs else "unknown"


def _summary(report: dict) -> dict:
    return {key: value for key, value in report.items() if key not in {"logs", "cost_details", "replay_recording"}}


def _persist_report(report: dict) -> dict:
    """Persist an independent copy, including when importing legacy history."""
    report_id = report.get("report_id", "")
    if not isinstance(report_id, str) or not _REPORT_ID.fullmatch(report_id):
        raise ValueError("Invalid report ID")
    report = deepcopy(report)
    stored = {**report, "execution_type": _execution_type(report)}
    if "logs" in report:
        stored["logs"] = []
        for entry in report["logs"] or []:
            log = dict(entry)
            image_url = log.get("image_url")
            match = _INLINE_IMAGE.fullmatch(image_url) if isinstance(image_url, str) else None
            if match:
                content = base64.b64decode(match.group(2).replace("\r", "").replace("\n", ""), validate=True)
                image_id = f"{hashlib.sha256(content).hexdigest()}.{match.group(1)}"
                image_path = _store_dir() / report_id / "images" / image_id
                if not image_path.exists():
                    _atomic_write(image_path, content=content)
                log["image_url"] = f"/api/reports/{report_id}/images/{image_id}"
            stored["logs"].append(log)
    _atomic_write(_store_dir() / report_id / "report.json", document=stored)
    return stored


def _source_signature() -> tuple[int, int] | None:
    source = Path(REPORTS_FILE)
    if not source.exists():
        return None
    stat = source.stat()
    return stat.st_size, stat.st_mtime_ns


def _ensure_migrated(connection: sqlite3.Connection) -> None:
    if connection.execute("SELECT value FROM metadata WHERE key = 'migration_complete'").fetchone():
        return
    connection.execute("BEGIN IMMEDIATE")
    pending = set()
    try:
        if connection.execute("SELECT value FROM metadata WHERE key = 'migration_complete'").fetchone():
            connection.commit()
            return
        signature = _source_signature()
        reports = _load_legacy_reports()
        seen = set()
        for position, report in enumerate(reports):
            report_id = report.get("report_id") if isinstance(report, dict) else None
            if not isinstance(report_id, str) or not _REPORT_ID.fullmatch(report_id) or report_id in seen:
                raise ValueError("Legacy history contains an invalid or duplicate report")
            pending.add(report_id)
            stored = _persist_report(report)
            seen.add(stored["report_id"])
            connection.execute("INSERT INTO reports (report_id, sort_key, summary) VALUES (?, ?, ?)", (
                stored["report_id"], -position, json.dumps(_summary(stored), ensure_ascii=False),
            ))
        if _source_signature() != signature:
            raise RuntimeError("Legacy report history changed during migration; retry migration")
        connection.execute("INSERT INTO metadata (key, value) VALUES ('migration_complete', '1')")
        connection.commit()
    except Exception:
        connection.rollback()
        for report_id in pending:
            shutil.rmtree(_store_dir() / report_id, ignore_errors=True)
        raise


@contextmanager
def _index():
    root = _store_dir()
    root.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(root / "index.sqlite3", timeout=120)
    try:
        connection.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("CREATE TABLE IF NOT EXISTS reports (report_id TEXT PRIMARY KEY, sort_key INTEGER NOT NULL, summary TEXT NOT NULL)")
        _ensure_migrated(connection)
        yield connection
    finally:
        connection.close()


def migrate_legacy_reports() -> dict:
    """Migrate once, leaving the original history file untouched as a backup."""
    with _index() as connection:
        count = connection.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
    return {"report_count": count, "image_count": sum(1 for _ in _store_dir().glob("*/images/*"))}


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
    execution_type: str | None = None,
    test_case_id: str = "",
) -> dict:
    """Persist a run without structured observations or changes to caller data."""
    report = {
        "report_id": uuid4().hex,
        "task_description": task_description,
        "test_case_id": test_case_id,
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
    if execution_type is not None:
        report["execution_type"] = execution_type
    with _index() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            stored = _persist_report(report)
            sort_key = connection.execute("SELECT COALESCE(MAX(sort_key), 0) + 1 FROM reports").fetchone()[0]
            connection.execute("INSERT INTO reports (report_id, sort_key, summary) VALUES (?, ?, ?)", (
                stored["report_id"], sort_key, json.dumps(_summary(stored), ensure_ascii=False),
            ))
            connection.commit()
        except Exception:
            connection.rollback()
            shutil.rmtree(_store_dir() / report["report_id"], ignore_errors=True)
            raise
    return stored


def list_reports() -> list[dict]:
    """Read only small indexed summaries, newest first."""
    with _index() as connection:
        rows = connection.execute("SELECT summary FROM reports ORDER BY sort_key DESC").fetchall()
    return [json.loads(row[0]) for row in rows]


def get_report(report_id: str) -> dict | None:
    if not _REPORT_ID.fullmatch(report_id):
        return None
    with _index() as connection:
        if connection.execute("SELECT 1 FROM reports WHERE report_id = ?", (report_id,)).fetchone() is None:
            return None
        path = _store_dir() / report_id / "report.json"
        if not path.is_file():
            return None
        with path.open("r", encoding="utf-8") as file:
            return json.load(file)


def get_report_image(report_id: str, image_id: str) -> tuple[Path, str] | None:
    if not _REPORT_ID.fullmatch(report_id) or not _IMAGE_ID.fullmatch(image_id):
        return None
    with _index() as connection:
        if connection.execute("SELECT 1 FROM reports WHERE report_id = ?", (report_id,)).fetchone() is None:
            return None
        path = _store_dir() / report_id / "images" / image_id
        if not path.is_file():
            return None
        return path, f"image/{path.suffix[1:]}"


def delete_report(report_id: str) -> bool:
    if not _REPORT_ID.fullmatch(report_id):
        return False
    with _index() as connection:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute("DELETE FROM reports WHERE report_id = ?", (report_id,))
        if not cursor.rowcount:
            connection.rollback()
            return False
        connection.commit()
        try:
            shutil.rmtree(_store_dir() / report_id)
        except FileNotFoundError:
            pass
        except OSError:
            logger.exception("Could not remove files for deleted report %s", report_id)
    return True

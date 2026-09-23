"""
REST API routes.
All HTTP endpoints are registered on an APIRouter so they can be
included by the app factory in app.py without circular imports.
"""

import asyncio
import base64
import binascii

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from backend.agent.task_memory import (
    create_manual_test_case,
    delete_all_team_test_cases,
    delete_task,
    delete_team_test_case,
    list_all_tasks,
    update_test_case,
    clear_all_tasks,
)
from backend.agent.report_store import delete_report, get_report, list_reports
from backend.agent.screenshot import capture_jpeg_sync
from backend.agent.remote_desktop import worker_registry
from backend.agent.team_store import create_team, delete_team, list_teams, team_exists, update_team
from backend.config import settings
from backend.models.schemas import TeamCreateRequest, TestCaseCreateRequest, TestCaseUpdateRequest

router = APIRouter()


@router.get("/api/health")
async def health_check():
    return {"status": "ok", "model": settings.CUA_MODEL}


@router.get("/api/workers")
async def get_workers():
    """Return remote desktop workers currently connected to the controller."""
    return {"workers": await worker_registry.list_workers()}


@router.get("/api/webrtc/config")
async def get_webrtc_config():
    """Return the ICE configuration required by the browser peer."""
    return {"iceServers": settings.WEBRTC_ICE_SERVERS}


@router.get("/api/workers/{worker_id}/frame")
async def get_worker_frame(worker_id: str):
    """Return a cached JPEG frame or capture an initial PNG on demand."""
    frame = await worker_registry.get_frame(worker_id)
    media_type = "image/jpeg"
    if frame is None:
        try:
            response = await worker_registry.request(worker_id, "capture", timeout=5.0)
            screenshot = response.get("screenshot")
            if not isinstance(screenshot, str) or not screenshot:
                raise ValueError("Worker returned no screenshot")
            frame = base64.b64decode(screenshot, validate=True)
            media_type = "image/png"
        except (LookupError, TimeoutError, RuntimeError, ValueError, TypeError, binascii.Error) as exc:
            raise HTTPException(status_code=404, detail="Worker screen is not available") from exc
    return Response(content=frame, media_type=media_type, headers={"Cache-Control": "no-store"})


@router.get("/api/tasks")
async def get_saved_tasks(team_id: str | None = None):
    """Return all saved task records (summary only)."""
    return {"tasks": list_all_tasks(team_id)}


@router.get("/api/teams")
async def get_teams():
    """Return collaboration teams, including the shared legacy team."""
    return {"teams": list_teams()}


@router.post("/api/teams", status_code=201)
async def add_team(payload: TeamCreateRequest):
    """Create a collaboration team."""
    try:
        return {"team": create_team(payload.name)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/api/teams/{team_id}")
async def edit_team(team_id: str, payload: TeamCreateRequest):
    """Rename an existing team."""
    try:
        team = update_team(team_id, payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found")
    return {"team": team}


@router.delete("/api/teams/{team_id}")
async def remove_team(team_id: str):
    """Delete a custom team and all test cases it owns."""
    try:
        deleted = delete_team(team_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Team not found")
    return {"success": True, "deleted_test_case_count": delete_all_team_test_cases(team_id)}


@router.get("/api/teams/{team_id}/tasks")
async def get_team_tasks(team_id: str):
    """Return the saved test cases owned by one team."""
    if not team_exists(team_id):
        raise HTTPException(status_code=404, detail="Team not found")
    return {"tasks": list_all_tasks(team_id)}


@router.post("/api/teams/{team_id}/tasks", status_code=201)
async def add_team_test_case(team_id: str, payload: TestCaseCreateRequest):
    """Manually add a test case to a team."""
    if not team_exists(team_id):
        raise HTTPException(status_code=404, detail="Team not found")
    try:
        return {"task": create_manual_test_case(payload.task_description, team_id)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/api/teams/{team_id}/tasks/{task_id}")
async def edit_team_test_case(team_id: str, task_id: str, payload: TestCaseUpdateRequest):
    """Edit a test case that belongs to a team."""
    if not team_exists(team_id):
        raise HTTPException(status_code=404, detail="Team not found")
    try:
        task = update_test_case(task_id, team_id, payload.task_description)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if task is None:
        raise HTTPException(status_code=404, detail="Test case not found")
    return {"task": task}


@router.delete("/api/teams/{team_id}/tasks/{task_id}")
async def remove_team_test_case(team_id: str, task_id: str):
    """Delete a test case that belongs to a team."""
    if not team_exists(team_id):
        raise HTTPException(status_code=404, detail="Team not found")
    if not delete_team_test_case(task_id, team_id):
        raise HTTPException(status_code=404, detail="Test case not found")
    return {"success": True}


@router.get("/api/reports")
async def get_reports():
    """Return execution reports newest first."""
    return {"reports": list_reports()}


@router.get("/api/reports/{report_id}")
async def get_execution_report(report_id: str):
    """Return one execution report."""
    report = get_report(report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    return {"report": report}


@router.delete("/api/reports/{report_id}")
async def remove_execution_report(report_id: str):
    """Delete one execution report."""
    if not delete_report(report_id):
        raise HTTPException(status_code=404, detail="Report not found")
    return {"success": True}


@router.delete("/api/tasks/{task_id}")
async def remove_task(task_id: str):
    """Delete a single task by ID."""
    ok = delete_task(task_id)
    return {"success": ok}


@router.delete("/api/tasks")
async def remove_all_tasks():
    """Clear all stored task memory."""
    clear_all_tasks()
    return {"success": True}


@router.get("/stream")
async def screen_stream(request: Request):
    """MJPEG real-time screen stream — displayed in the frontend live view."""

    async def generate():
        loop = asyncio.get_event_loop()
        while True:
            if await request.is_disconnected():
                break
            jpeg = await loop.run_in_executor(None, capture_jpeg_sync)
            if jpeg:
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"
                )
            await asyncio.sleep(0.1)  # ~10 FPS

    return StreamingResponse(
        generate(),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )

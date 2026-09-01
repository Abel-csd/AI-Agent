"""
REST API routes.
All HTTP endpoints are registered on an APIRouter so they can be
included by the app factory in app.py without circular imports.
"""

import asyncio
from datetime import datetime, timezone
from typing import Any
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from backend.agent.task_memory import (
    create_manual_test_case,
    delete_all_team_test_cases,
    delete_task,
    delete_team_test_case,
    list_all_tasks,
    update_test_case,
    clear_all_tasks,
)
from backend.agent.report_store import get_report, list_reports
from backend.agent.screenshot import capture_jpeg_sync
from backend.agent.team_store import create_team, delete_team, list_teams, team_exists, update_team
from backend.config import settings
from backend.models.schemas import TeamCreateRequest, TestCaseCreateRequest, TestCaseUpdateRequest, AgentRegistration

router = APIRouter()
registered_agents: dict[str, dict[str, Any]] = {}

@router.get("/api/health")
async def health_check():
    return {"status": "ok", "model": settings.CUA_MODEL}


@router.post("/api/register")
async def register_agent(registration: AgentRegistration):
    """Register or refresh an Action Agent reported by mcp/app_core.py."""
    registered_agents[registration.agent_id] = {
        **registration.model_dump(),
        "last_seen": datetime.now(timezone.utc).isoformat(),
    }
    return {"success": True, "agent_id": registration.agent_id}


@router.get("/api/agents")
async def get_registered_agents():
    """Return Action Agents currently known by the control service."""
    return {"agents": list(registered_agents.values())}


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

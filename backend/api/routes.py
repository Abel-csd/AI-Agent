"""
REST API routes.
All HTTP endpoints are registered on an APIRouter so they can be
included by the app factory in app.py without circular imports.
"""

import asyncio
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from backend.agent.task_memory import list_all_tasks, delete_task, clear_all_tasks
from backend.agent.screenshot import capture_jpeg_sync
from backend.config import settings
from backend.models.schemas import AgentRegistration

router = APIRouter()
registered_agents: dict[str, dict[str, Any]] = {}


@router.get("/api/health")
async def health_check():
    return {"status": "ok", "model": settings.AZURE_OPENAI_MODEL}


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
async def get_saved_tasks():
    """Return all saved task records (summary only)."""
    return {"tasks": list_all_tasks()}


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

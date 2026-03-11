"""
REST API routes.
All HTTP endpoints are registered on an APIRouter so they can be
included by the app factory in app.py without circular imports.
"""

from fastapi import APIRouter

from backend.agent.task_memory import list_all_tasks, delete_task, clear_all_tasks
from backend.config import settings

router = APIRouter()


@router.get("/api/health")
async def health_check():
    return {"status": "ok", "model": settings.AZURE_OPENAI_MODEL}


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

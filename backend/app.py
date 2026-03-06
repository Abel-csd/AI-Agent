"""
FastAPI backend main application
Provides WebSocket real-time communication + REST API
"""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from backend.config import settings
from backend.agent.core import ComputerUseAgent
from backend.agent.task_memory import list_all_tasks, delete_task, clear_all_tasks
from backend.models.schemas import TaskRequest

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


# ────────────────────────────── App Lifespan ──────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("🚀 AI Agent service starting")
    logger.info(f"   Azure Endpoint : {settings.AZURE_OPENAI_ENDPOINT}")
    logger.info(f"   Model          : {settings.AZURE_OPENAI_MODEL}")
    logger.info(f"   Display        : {settings.DISPLAY_WIDTH}x{settings.DISPLAY_HEIGHT}")
    logger.info(f"   Auth Method    : {settings.AUTH_METHOD}")
    yield
    logger.info("🛑 AI Agent service stopped")


app = FastAPI(
    title="AI Computer Use Agent",
    description="AI automation agent based on Azure computer-use-preview",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ────────────────────────────── Static Files ──────────────────────────────
import os

FRONTEND_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")
if os.path.exists(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


@app.get("/")
async def index():
    """Return the frontend page"""
    index_path = os.path.join(FRONTEND_DIR, "index.html")
    return FileResponse(index_path)


# ────────────────────────────── REST API ──────────────────────────────

@app.get("/api/health")
async def health_check():
    return {"status": "ok", "model": settings.AZURE_OPENAI_MODEL}


@app.get("/api/tasks")
async def get_saved_tasks():
    """Get all saved tasks"""
    return {"tasks": list_all_tasks()}


@app.delete("/api/tasks/{task_id}")
async def remove_task(task_id: str):
    """Delete a specific task"""
    ok = delete_task(task_id)
    return {"success": ok}


@app.delete("/api/tasks")
async def remove_all_tasks():
    """Clear all tasks"""
    clear_all_tasks()
    return {"success": True}


# ────────────────────────────── WebSocket ──────────────────────────────

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    """
    WebSocket endpoint: receives tasks and pushes execution progress in real-time.

    Client sends:
      { "action": "run_task", "task": "...", "max_iterations": 30 }
      { "action": "stop_task" }

    Server pushes:
      { "type": "status|step|screenshot|error|complete|cached_hit|ai_message|safety_check", "data": {...} }
    """
    await ws.accept()
    logger.info("WebSocket client connected")

    current_agent: Optional[ComputerUseAgent] = None
    running_task: Optional[asyncio.Task] = None

    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await ws.send_json({"type": "error", "data": {"message": "Invalid JSON format"}})
                continue

            action = msg.get("action")

            if action == "stop_task":
                # ── Stop current task ──
                if current_agent:
                    current_agent.cancel()
                    logger.info("Stop task request received")
                    await ws.send_json({"type": "status", "data": {"status": "cancelling", "message": "Cancelling task..."}})
                else:
                    await ws.send_json({"type": "error", "data": {"message": "No task is currently running"}})
                continue

            elif action == "run_task":
                # ── Cancel any currently running task first ──
                if current_agent and running_task and not running_task.done():
                    current_agent.cancel()
                    try:
                        await asyncio.wait_for(running_task, timeout=5.0)
                    except (asyncio.TimeoutError, Exception):
                        running_task.cancel()

                task_text = msg.get("task", "").strip()
                if not task_text:
                    await ws.send_json({"type": "error", "data": {"message": "Task description cannot be empty"}})
                    continue

                # Notification callback
                async def on_status(payload: dict):
                    try:
                        await ws.send_json(payload)
                    except Exception:
                        pass

                agent = ComputerUseAgent(on_status=on_status)
                current_agent = agent

                # Run in a background asyncio.Task so the WebSocket can continue receiving messages (e.g. stop_task)
                async def _run_agent_task(a: ComputerUseAgent, t: str, mi: int, mr: int):
                    try:
                        result = await a.run_task(
                            task=t,
                            max_iterations=mi,
                            max_retries=mr,
                        )
                        # Final result
                        await ws.send_json({
                            "type": "final_result",
                            "data": {
                                "success": result["success"],
                                "message": result["message"],
                                "total_steps": len(result["steps"]),
                            },
                        })
                    except asyncio.CancelledError:
                        await ws.send_json({
                            "type": "complete",
                            "data": {"success": False, "message": "Task was forcibly cancelled", "total_steps": 0},
                        })
                    except Exception as e:
                        logger.exception("Agent task error")
                        await ws.send_json({
                            "type": "error", "data": {"message": str(e)},
                        })
                    finally:
                        nonlocal current_agent
                        current_agent = None

                running_task = asyncio.create_task(
                    _run_agent_task(
                        agent,
                        task_text,
                        msg.get("max_iterations", settings.MAX_ITERATIONS),
                        msg.get("max_retries", settings.MAX_RETRIES_PER_STEP),
                    )
                )

            elif action == "get_tasks":
                await ws.send_json({"type": "tasks_list", "data": {"tasks": list_all_tasks()}})

            elif action == "ping":
                await ws.send_json({"type": "pong", "data": {}})

            else:
                await ws.send_json({"type": "error", "data": {"message": f"Unknown action: {action}"}})

    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")
        if current_agent:
            current_agent.cancel()
        if running_task and not running_task.done():
            running_task.cancel()
    except Exception as e:
        logger.exception("WebSocket handling error")
        if current_agent:
            current_agent.cancel()
        if running_task and not running_task.done():
            running_task.cancel()
        try:
            await ws.send_json({"type": "error", "data": {"message": str(e)}})
        except Exception:
            pass

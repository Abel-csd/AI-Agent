"""
WebSocket handler.
The single /ws endpoint lives here so it can be maintained and tested
independently of the REST routes and the app factory.
"""

import asyncio
import json
import logging
from typing import Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from backend.agent.core import ComputerUseAgent
from backend.agent.task_memory import list_all_tasks
from backend.config import settings

logger = logging.getLogger(__name__)

router = APIRouter()


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    """
    Real-time task execution over WebSocket.

    Client → server messages:
      { "action": "run_task",  "task": "...", "max_iterations": 30, "max_retries": 3 }
      { "action": "stop_task" }
      { "action": "get_tasks" }
      { "action": "ping" }

    Server → client messages:
      { "type": "status|step|screenshot|error|complete|cached_hit|ai_message|safety_check|reasoning|final_result|tasks_list|pong", "data": {...} }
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
                if current_agent:
                    current_agent.cancel()
                    logger.info("Stop task request received")
                    await ws.send_json({
                        "type": "status",
                        "data": {"status": "cancelling", "message": "Cancelling task..."},
                    })
                else:
                    await ws.send_json({"type": "error", "data": {"message": "No task is currently running"}})

            elif action == "run_task":
                # Cancel any currently running task first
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

                async def on_status(payload: dict):
                    try:
                        await ws.send_json(payload)
                    except Exception:
                        pass

                agent = ComputerUseAgent(on_status=on_status, mode=msg.get("mode"))
                current_agent = agent

                async def _run_agent_task(a: ComputerUseAgent, t: str, mi: int, mr: int):
                    try:
                        result = await a.run_task(task=t, max_iterations=mi, max_retries=mr)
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
                        await ws.send_json({"type": "error", "data": {"message": str(e)}})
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

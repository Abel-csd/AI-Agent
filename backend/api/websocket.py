"""
WebSocket handler.
The single /ws endpoint lives here so it can be maintained and tested
independently of the REST routes and the app factory.
"""

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from backend.agent.core import ComputerUseAgent
from backend.agent.remote_desktop import RemoteDesktopSession, RemoteWorker, worker_registry
from backend.agent.report_store import save_report
from backend.agent.task_memory import list_all_tasks
from backend.agent.team_store import DEFAULT_TEAM_ID, team_exists
from backend.config import settings

logger = logging.getLogger(__name__)

router = APIRouter()


def _report_log_entries(payload: dict) -> list[dict]:
    """Convert agent WebSocket events into compact, human-readable report logs."""
    message_type = payload.get("type")
    data = payload.get("data", {})
    timestamp = datetime.now(timezone.utc).isoformat()

    if message_type == "screenshot":
        return []
    if message_type == "status":
        return [{"timestamp": timestamp, "level": "info", "message": data.get("message") or f"Status: {data.get('status', 'updated')}"}]
    if message_type == "step":
        outcome = "Succeeded" if data.get("success") else "Failed"
        detail = data.get("reason") or data.get("action_detail") or data.get("action_type", "Action")
        return [{"timestamp": timestamp, "level": "success" if data.get("success") else "error", "message": f"Step {data.get('step_index', '?')} {outcome}: {detail}"}]
    if message_type in {"ai_message", "reasoning"}:
        level = "ai" if message_type == "ai_message" else "reasoning"
        prefix = "AI: " if message_type == "ai_message" else "Reasoning: "
        return [
            {"timestamp": timestamp, "level": level, "message": f"{prefix}{message}"}
            for message in data.get("messages", [])
        ]
    if message_type == "safety_check":
        return [
            {"timestamp": timestamp, "level": "warning", "message": f"Safety check [{check.get('code', '?')}]: {check.get('message', '')}"}
            for check in data.get("checks", [])
        ]
    if message_type == "cached_hit":
        return [{"timestamp": timestamp, "level": "info", "message": data.get("message", "Cached test case found")}]
    if message_type == "complete":
        return [{"timestamp": timestamp, "level": "success" if data.get("success") else "error", "message": data.get("message", "Task completed")}]
    if message_type == "error":
        return [{"timestamp": timestamp, "level": "error", "message": data.get("message", "Unknown error")}]
    return []


@router.websocket("/ws/worker")
async def worker_websocket_endpoint(ws: WebSocket):
    """Authenticated worker transport for remote screenshots and desktop RPC."""
    await ws.accept()
    worker = None
    try:
        registration = json.loads(await ws.receive_text())
        if registration.get("type") != "register":
            await ws.close(code=1008, reason="Worker registration required")
            return
        if not settings.WORKER_TOKEN or registration.get("token") != settings.WORKER_TOKEN:
            await ws.close(code=1008, reason="Invalid worker token")
            return
        worker_id = str(registration.get("worker_id", "")).strip()
        if not worker_id:
            await ws.close(code=1008, reason="Worker ID required")
            return
        worker = RemoteWorker(
            worker_id=worker_id,
            name=str(registration.get("name") or worker_id),
            websocket=ws,
            display_width=int(registration.get("display_width") or settings.DISPLAY_WIDTH),
            display_height=int(registration.get("display_height") or settings.DISPLAY_HEIGHT),
        )
        await worker_registry.register(worker)
        await ws.send_json({"type": "registered", "worker_id": worker.worker_id})
        while True:
            await worker_registry.receive(worker.worker_id, worker, json.loads(await ws.receive_text()))
    except (WebSocketDisconnect, json.JSONDecodeError):
        pass
    except Exception:
        logger.exception("Remote worker transport failed")
    finally:
        if worker:
            await worker_registry.disconnect(worker.worker_id, worker)


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    """
    Real-time task execution over WebSocket.

    Client → server messages:
    { "action": "run_task",  "task": "...", "team_id": "...", "max_iterations": 30, "max_retries": 3 }
      { "action": "stop_task" }
      { "action": "get_tasks" }
      { "action": "ping" }

    Server → client messages:
    { "type": "status|step|screenshot|error|complete|cached_hit|ai_message|safety_check|reasoning|final_result|report_created|tasks_list|pong", "data": {...} }
    """
    await ws.accept()
    logger.info("WebSocket client connected")

    current_agents: dict[str, ComputerUseAgent] = {}
    running_tasks: dict[str, asyncio.Task] = {}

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
                target_worker_ids = msg.get("target_worker_ids") or list(current_agents)
                agents_to_stop = [current_agents[worker_id] for worker_id in target_worker_ids if worker_id in current_agents]
                if agents_to_stop:
                    for agent in agents_to_stop:
                        agent.cancel()
                    logger.info("Stop task request received")
                    for worker_id in target_worker_ids:
                        if worker_id != "local":
                            try:
                                await worker_registry.request(worker_id, "stop", timeout=3.0)
                            except Exception:
                                pass
                    await ws.send_json({
                        "type": "status",
                        "data": {"status": "cancelling", "message": "Cancelling task..."},
                    })
                else:
                    await ws.send_json({"type": "error", "data": {"message": "No task is currently running"}})

            elif action == "run_task":
                for agent in current_agents.values():
                    agent.cancel()

                task_text = msg.get("task", "").strip()
                if not task_text:
                    await ws.send_json({"type": "error", "data": {"message": "Task description cannot be empty"}})
                    continue

                team_id = msg.get("team_id") or DEFAULT_TEAM_ID
                if not team_exists(team_id):
                    await ws.send_json({"type": "error", "data": {"message": "Selected team no longer exists"}})
                    continue

                target_worker_ids = msg.get("target_worker_ids") or ["local"]
                online_worker_ids = {worker["worker_id"] for worker in await worker_registry.list_workers()}
                invalid_worker_ids = [worker_id for worker_id in target_worker_ids if worker_id != "local" and worker_id not in online_worker_ids]
                if invalid_worker_ids:
                    await ws.send_json({"type": "error", "data": {"message": f"Target machine is offline: {', '.join(invalid_worker_ids)}"}})
                    continue

                async def _run_agent_task(worker_id: str, a: ComputerUseAgent, t: str, team: str, mi: int, mr: int):
                    started_at = time.perf_counter()
                    result = {"success": False, "steps": [], "message": "Task did not start", "total_cost_usd": 0.0}
                    execution_logs: list[dict] = []

                    async def on_status(payload: dict):
                        execution_logs.extend(_report_log_entries(payload))
                        payload["data"]["worker_id"] = worker_id
                        try:
                            await ws.send_json(payload)
                        except Exception:
                            pass

                    a.on_status = on_status
                    a.replay._notify = a._notify
                    try:
                        result = await a.run_task(
                            task=t,
                            team_id=team,
                            max_iterations=mi,
                            max_retries=mr,
                        )
                        await ws.send_json({
                            "type": "final_result",
                            "data": {
                                "success": result["success"],
                                "message": result["message"],
                                "total_steps": len(result["steps"]),
                                "total_cost_usd": result.get("total_cost_usd", 0.0),
                                "worker_id": worker_id,
                            },
                        })
                    except asyncio.CancelledError:
                        result = {"success": False, "steps": [], "message": "Task was forcibly cancelled", "total_cost_usd": 0.0}
                        payload = {
                            "type": "complete",
                            "data": {
                                "success": False,
                                "message": "Task was forcibly cancelled",
                                "total_steps": 0,
                                "worker_id": worker_id,
                            },
                        }
                        execution_logs.extend(_report_log_entries(payload))
                        await ws.send_json(payload)
                    except Exception as e:
                        logger.exception("Agent task error")
                        result = {"success": False, "steps": [], "message": str(e), "total_cost_usd": 0.0}
                        payload = {"type": "error", "data": {"message": str(e)}}
                        execution_logs.extend(_report_log_entries(payload))
                        await ws.send_json(payload)
                    finally:
                        report = save_report(
                            task_description=t,
                            team_id=team,
                            success=result["success"],
                            message=result["message"],
                            total_steps=len(result["steps"]),
                            total_cost_usd=result.get("total_cost_usd", 0.0),
                            duration_seconds=time.perf_counter() - started_at,
                            mode=a._mode,
                            worker_id=worker_id,
                            status=(
                                "cancelled"
                                if not result["success"] and "cancel" in result["message"].lower()
                                else None
                            ),
                            logs=execution_logs,
                        )
                        try:
                            await ws.send_json({"type": "report_created", "data": {"report": report}})
                        except Exception:
                            pass
                        if current_agents.get(worker_id) is a:
                            current_agents.pop(worker_id, None)
                        if running_tasks.get(worker_id) is asyncio.current_task():
                            running_tasks.pop(worker_id, None)

                for worker_id in target_worker_ids:
                    desktop_session = None if worker_id == "local" else RemoteDesktopSession(worker_registry, worker_id)
                    agent = ComputerUseAgent(on_status=lambda payload: asyncio.sleep(0), mode=msg.get("mode"), desktop_session=desktop_session)
                    current_agents[worker_id] = agent
                    running_tasks[worker_id] = asyncio.create_task(_run_agent_task(
                        worker_id, agent, task_text, team_id,
                        msg.get("max_iterations", settings.MAX_ITERATIONS),
                        msg.get("max_retries", settings.MAX_RETRIES_PER_STEP),
                    ))
                await ws.send_json({"type": "parallel_task_started", "data": {"worker_ids": target_worker_ids}})

            elif action == "get_tasks":
                team_id = msg.get("team_id") or DEFAULT_TEAM_ID
                await ws.send_json({"type": "tasks_list", "data": {"tasks": list_all_tasks(team_id)}})

            elif action == "ping":
                await ws.send_json({"type": "pong", "data": {}})

            else:
                await ws.send_json({"type": "error", "data": {"message": f"Unknown action: {action}"}})

    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")
        for agent in current_agents.values():
            agent.cancel()
        for task in running_tasks.values():
            if not task.done():
                task.cancel()
    except Exception as e:
        logger.exception("WebSocket handling error")
        for agent in current_agents.values():
            agent.cancel()
        for task in running_tasks.values():
            if not task.done():
                task.cancel()
        try:
            await ws.send_json({"type": "error", "data": {"message": str(e)}})
        except Exception:
            pass

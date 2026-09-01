"""WebSocket handler for local single-machine task execution."""

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from backend.agent.core import ComputerUseAgent
from backend.agent.report_store import save_report
from backend.agent.task_memory import list_all_tasks
from backend.agent.team_store import DEFAULT_TEAM_ID, team_exists
from backend.config import settings

logger = logging.getLogger(__name__)

router = APIRouter()


def _report_log_entries(payload: dict) -> list[dict]:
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
        return [{"timestamp": timestamp, "level": level, "message": f"{prefix}{message}"} for message in data.get("messages", [])]
    if message_type == "safety_check":
        return [{"timestamp": timestamp, "level": "warning", "message": f"Safety check [{check.get('code', '?')}]: {check.get('message', '')}"} for check in data.get("checks", [])]
    if message_type == "cached_hit":
        return [{"timestamp": timestamp, "level": "info", "message": data.get("message", "Cached test case found")}]
    if message_type == "complete":
        return [{"timestamp": timestamp, "level": "success" if data.get("success") else "error", "message": data.get("message", "Task completed")}]
    if message_type == "error":
        return [{"timestamp": timestamp, "level": "error", "message": data.get("message", "Unknown error")}]
    return []


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    logger.info("WebSocket client connected")
    current_agent: Optional[ComputerUseAgent] = None
    running_task: Optional[asyncio.Task] = None

    try:
        while True:
            try:
                msg = json.loads(await ws.receive_text())
            except json.JSONDecodeError:
                await ws.send_json({"type": "error", "data": {"message": "Invalid JSON format"}})
                continue

            action = msg.get("action")
            if action == "stop_task":
                if not current_agent:
                    await ws.send_json({"type": "error", "data": {"message": "No task is currently running"}})
                    continue
                current_agent.cancel()
                await ws.send_json({"type": "status", "data": {"status": "cancelling", "message": "Cancelling task..."}})
                continue

            if action == "run_task":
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

                target_agent = msg.get("agent")
                user_id = msg.get("user_id")
                if (
                    not isinstance(target_agent, dict)
                    or not isinstance(target_agent.get("host"), str)
                    or not target_agent["host"].strip()
                    or not isinstance(target_agent.get("port"), int)
                    or isinstance(target_agent["port"], bool)
                    or not 1 <= target_agent["port"] <= 65535
                    or not isinstance(user_id, str)
                    or not user_id.strip()
                ):
                    await ws.send_json({"type": "error", "data": {"message": "Select and occupy an agent before starting a task"}})
                    continue


                team_id = msg.get("team_id") or DEFAULT_TEAM_ID
                if not team_exists(team_id):
                    await ws.send_json({"type": "error", "data": {"message": "Selected team no longer exists"}})
                    continue

                execution_logs: list[dict] = []

                async def on_status(payload: dict):
                    execution_logs.extend(_report_log_entries(payload))
                    try:
                        await ws.send_json(payload)
                    except Exception:
                        pass

                agent = ComputerUseAgent(
                    agent_host=target_agent["host"].strip(),
                    agent_port=target_agent["port"],
                    user_id=user_id.strip(),
                    on_status=on_status, mode=msg.get("mode"))
                current_agent = agent

                async def run_agent_task(agent_to_run: ComputerUseAgent):
                    nonlocal current_agent
                    started_at = time.perf_counter()
                    result = {"success": False, "steps": [], "message": "Task did not start", "total_cost_usd": 0.0}
                    try:
                        result = await agent_to_run.run_task(task=task_text, team_id=team_id, max_iterations=msg.get("max_iterations", settings.MAX_ITERATIONS), max_retries=msg.get("max_retries", settings.MAX_RETRIES_PER_STEP))
                        await ws.send_json({"type": "final_result", "data": {"success": result["success"], "message": result["message"], "total_steps": len(result["steps"]), "total_cost_usd": result.get("total_cost_usd", 0.0)}})
                    except asyncio.CancelledError:
                        result = {"success": False, "steps": [], "message": "Task was forcibly cancelled", "total_cost_usd": 0.0}
                        payload = {"type": "complete", "data": {"success": False, "message": "Task was forcibly cancelled", "total_steps": 0}}
                        execution_logs.extend(_report_log_entries(payload))
                        await ws.send_json(payload)
                    except Exception as exc:
                        logger.exception("Agent task error")
                        result = {"success": False, "steps": [], "message": str(exc), "total_cost_usd": 0.0}
                        payload = {"type": "error", "data": {"message": str(exc)}}
                        execution_logs.extend(_report_log_entries(payload))
                        await ws.send_json(payload)
                    finally:
                        report = save_report(task_description=task_text, team_id=team_id, success=result["success"], message=result["message"], total_steps=len(result["steps"]), total_cost_usd=result.get("total_cost_usd", 0.0), duration_seconds=time.perf_counter() - started_at, mode=agent_to_run._mode, status="cancelled" if not result["success"] and "cancel" in result["message"].lower() else None, logs=execution_logs)
                        try:
                            await ws.send_json({"type": "report_created", "data": {"report": report}})
                        except Exception:
                            pass
                        current_agent = None

                running_task = asyncio.create_task(run_agent_task(agent))
                continue

            if action == "get_tasks":
                team_id = msg.get("team_id") or DEFAULT_TEAM_ID
                await ws.send_json({"type": "tasks_list", "data": {"tasks": list_all_tasks(team_id)}})
            elif action == "ping":
                await ws.send_json({"type": "pong", "data": {}})
            else:
                await ws.send_json({"type": "error", "data": {"message": f"Unknown action: {action}"}})
    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")
    finally:
        if current_agent:
            current_agent.cancel()
        if running_task and not running_task.done():
            running_task.cancel()
"""
WebSocket handler.
The single /ws endpoint lives here so it can be maintained and tested
independently of the REST routes and the app factory.
"""

import asyncio
import json
import logging
import time
import uuid
from copy import deepcopy
from datetime import datetime, timezone

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from backend.api.event_hub import controller_event_hub
from backend.agent.core import ComputerUseAgent
from backend.agent.remote_desktop import RemoteDesktopSession, RemoteWorker, worker_registry
from backend.agent.report_store import save_report
from backend.agent.replay_progress import can_save_recording, INCOMPLETE_RECORDING_MESSAGE
from backend.agent.task_memory import coalesce_replay_steps, count_execution_steps, list_all_tasks, save_replay_task
from backend.agent.team_store import DEFAULT_TEAM_ID, team_exists
from backend.config import settings

logger = logging.getLogger(__name__)

router = APIRouter()

_active_agents: dict[str, ComputerUseAgent] = {}
_running_tasks: dict[str, asyncio.Task] = {}
_task_owners: dict[str, str] = {}
_stopping_workers: set[str] = set()


def _user_name(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Enter your name before using machine controls")
    name = value.strip()
    if not name or len(name) > 100 or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise ValueError("Name must contain 1 to 100 characters without control characters")
    return name


async def shutdown_agent_tasks() -> None:
    for agent in tuple(_active_agents.values()):
        agent.cancel()
    tasks = dict(_running_tasks)
    for task in tasks.values():
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks.values(), return_exceptions=True)
    for worker_id, task in tasks.items():
        if _running_tasks.get(worker_id) is task:
            _running_tasks.pop(worker_id, None)
            _active_agents.pop(worker_id, None)
            _task_owners.pop(worker_id, None)


def _normalise_manual_action(value: object) -> dict:
    """Return only the bounded fields accepted by the desktop executor."""
    if not isinstance(value, dict):
        raise ValueError("Invalid manual input")
    action_type = value.get("type")

    def coordinate(name: str) -> int:
        return max(-100_000, min(100_000, int(value.get(name, 0))))

    if action_type == "click":
        button = str(value.get("button", "left"))
        return {"type": "click", "x": coordinate("x"), "y": coordinate("y"), "button": button if button in {"left", "right", "middle"} else "left", "_manual": True}
    if action_type == "double_click":
        return {"type": "double_click", "x": coordinate("x"), "y": coordinate("y"), "_manual": True}
    if action_type == "move":
        return {"type": "move", "x": coordinate("x"), "y": coordinate("y"), "_manual": True}
    if action_type == "drag":
        return {
            "type": "drag",
            "start_x": coordinate("start_x"),
            "start_y": coordinate("start_y"),
            "end_x": coordinate("end_x"),
            "end_y": coordinate("end_y"),
            "_manual": True,
        }
    if action_type == "scroll":
        return {
            "type": "scroll",
            "x": coordinate("x"),
            "y": coordinate("y"),
            "scroll_x": max(-2400, min(2400, int(value.get("scroll_x", 0)))),
            "scroll_y": max(-2400, min(2400, int(value.get("scroll_y", 0)))),
            "_manual": True,
        }
    if action_type == "keypress":
        keys = value.get("keys", [])
        if not isinstance(keys, list) or not keys:
            raise ValueError("Keyboard input requires at least one key")
        return {"type": "keypress", "keys": [str(key)[:24] for key in keys[:8]]}
    if action_type == "type":
        return {"type": "type", "text": str(value.get("text", ""))[:2000]}
    raise ValueError("Unsupported manual input")


def _report_log_entries(payload: dict) -> list[dict]:
    """Convert agent WebSocket events into compact, human-readable report logs."""
    message_type = payload.get("type")
    data = payload.get("data", {})
    timestamp = datetime.now(timezone.utc).isoformat()

    if message_type == "test_step":
        return [{
            "timestamp": timestamp, "level": "info", "type": "test_step",
            "step_index": data["step_index"],
            "step_description": data.get("step_description", ""),
            "original_step_indices": data.get("original_step_indices", []),
            "message": f"Step {data['step_index']}: {data.get('step_description', '')}",
        }]
    if message_type == "screenshot":
        return []
    if message_type == "ai_image":
        return [{
            "timestamp": timestamp, "level": "ai", "message": "Image sent to AI",
            "image_url": data["image_url"],
            "phase": data.get("phase"), "iteration": data.get("iteration"),
        }]
    if message_type == "status":
        status = data.get("status", "updated")
        labels = {
            "initializing": "Initialising...",
            "analyzing_testcase": "Analysing and optimising test case...",
            "launching_browser": "Launching browser...",
            "checking_cache": "Checking cache...",
            "planning": "AI is planning actions...",
            "executing": "Executing actions...",
            "retrying": f"Retrying step {data.get('step_index')} (attempt {data.get('retry')})...",
            "replaying": "Replaying cached actions...",
            "replay_failed_fallback": "Cache replay failed, re-executing...",
            "cancelling": "Cancelling task...",
            "cancelled": data.get("message") or "Task cancelled",
            "ai_done": data.get("message") or "AI considers task complete",
        }
        return [{
            "timestamp": timestamp, "level": "info", "status": status,
            "message": f"📡 {labels.get(status, status)}",
        }]
    if message_type == "step":
        icon = "✅" if data.get("success") else "❌"
        if data.get("is_replay"):
            detail = f"{data.get('reason') or data.get('action_detail', '')} [Replay]"
        else:
            detail = f"{data.get('action_type', '')} - {data.get('reason', '')}"
        return [{"timestamp": timestamp, "level": "success" if data.get("success") else "error", "message": f"{icon} Step {data.get('step_index', '?')}: {detail}"}]
    if message_type == "assistant_output":
        text = data.get("text", "")
        if not text or not text.strip():
            return []
        return [{
            "timestamp": timestamp, "level": "ai", "message": f"📝 AI says: {text}",
        }]
    if message_type in {"ai_message", "reasoning"}:
        level = "ai"
        prefix = "" if message_type == "ai_message" else "💭 AI thinking: "
        return [
            {"timestamp": timestamp, "level": level, "message": f"{prefix}{message}"}
            for message in data.get("messages", [])
        ]
    if message_type == "safety_check":
        return [
            {"timestamp": timestamp, "level": "warning", "message": f"⚠️ Safety check [{check.get('code', '?')}]: {check.get('message', '')}"}
            for check in data.get("checks", [])
        ]
    if message_type == "cached_hit":
        return [
            {"timestamp": timestamp, "level": "success", "message": f"📦 {data.get('message', '')}"},
            {"timestamp": timestamp, "level": "info", "message": f"   Original task: {data.get('task_description', '')}"},
            {"timestamp": timestamp, "level": "info", "message": f"   Steps: {data.get('step_count', '')}"},
        ]
    if message_type == "complete":
        icon = "🎉" if data.get("success") else "💔"
        return [{"timestamp": timestamp, "level": "success" if data.get("success") else "error", "message": f"{icon} {data.get('message', 'Task completed')}"}]
    if message_type == "error":
        return [{"timestamp": timestamp, "level": "error", "message": f"❌ Error: {data.get('message', 'Unknown error')}"}]
    return []


@router.websocket("/ws/worker")
async def worker_websocket_endpoint(ws: WebSocket):
    """Authenticated worker transport for remote screenshots and desktop RPC."""
    await ws.accept()
    worker = None
    client = getattr(ws, "client", None)
    connection_id = uuid.uuid4().hex
    close_code = 1000
    close_reason = "Worker connection ended"
    logger.info("Worker WebSocket connected connection_id=%s client=%s path=/ws/worker", connection_id, client)
    try:
        registration = json.loads(await ws.receive_text())
        if registration.get("type") != "register":
            close_code, close_reason = 1008, "Worker registration required"
            await ws.close(code=close_code, reason=close_reason)
            return
        if not settings.WORKER_TOKEN or registration.get("token") != settings.WORKER_TOKEN:
            close_code, close_reason = 1008, "Invalid worker token"
            await ws.close(code=close_code, reason=close_reason)
            return
        worker_id = str(registration.get("worker_id", "")).strip()
        if not worker_id:
            close_code, close_reason = 1008, "Worker ID required"
            await ws.close(code=close_code, reason=close_reason)
            return
        worker = RemoteWorker(
            worker_id=worker_id,
            name=str(registration.get("name") or worker_id),
            websocket=ws,
            display_width=int(registration.get("display_width") or settings.DISPLAY_WIDTH),
            display_height=int(registration.get("display_height") or settings.DISPLAY_HEIGHT),
            capabilities=[str(item) for item in registration.get("capabilities", [])],
        )
        await worker_registry.register(worker)
        await ws.send_json({"type": "registered", "worker_id": worker.worker_id})
        while True:
            await worker_registry.receive(worker.worker_id, worker, json.loads(await ws.receive_text()))
    except WebSocketDisconnect as exc:
        close_code = exc.code
        close_reason = exc.reason or "Peer disconnected without a close reason"
    except json.JSONDecodeError:
        close_code, close_reason = None, "Invalid worker JSON; close code unavailable"
    except asyncio.CancelledError:
        close_code, close_reason = 1001, "Worker handler cancelled"
        raise
    except Exception:
        close_code, close_reason = None, "Worker transport failed; close code unavailable"
        logger.exception("Remote worker transport failed connection_id=%s client=%s", connection_id, client)
    finally:
        logger.info(
            "Worker WebSocket disconnected connection_id=%s client=%s worker_id=%s code=%s reason=%s",
            connection_id, client, worker.worker_id if worker else "unregistered", close_code, close_reason,
        )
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
    { "type": "status|step|screenshot|error|complete|cached_hit|ai_message|safety_check|reasoning|worker_occupancy|final_result|report_created|tasks_list|pong", "data": {...} }
    """
    await ws.accept()
    await controller_event_hub.connect(ws)
    controller_id = uuid.uuid4().hex
    controller_name = ""
    client = getattr(ws, "client", None)
    logger.info("WebSocket client connected controller_id=%s client=%s", controller_id, client)
    close_code = 1000
    close_reason = "Controller connection ended"

    current_agents = _active_agents
    running_tasks = _running_tasks
    pending_completions: dict[str, dict] = {}
    media_peers: dict[str, str] = {}
    media_tasks: set[asyncio.Task] = set()
    media_operation_lock = asyncio.Lock()
    media_setup_task: asyncio.Task | None = None

    def schedule_media_operation(operation, *args) -> None:
        nonlocal media_setup_task
        if media_setup_task and not media_setup_task.done():
            media_setup_task.cancel()

        async def run_serialized() -> None:
            async with media_operation_lock:
                await operation(*args)

        task = asyncio.create_task(run_serialized())
        media_setup_task = task
        media_tasks.add(task)
        task.add_done_callback(media_tasks.discard)

    def schedule_media_cleanup(peer_id: str) -> None:
        task = asyncio.create_task(close_media_peer(peer_id))
        media_tasks.add(task)
        task.add_done_callback(media_tasks.discard)

    async def close_media_peer(peer_id: str) -> None:
        worker_id = media_peers.pop(peer_id, None)
        if not worker_id:
            return
        worker_peer_id = f"{controller_id}:{peer_id}"
        try:
            await worker_registry.request(worker_id, "webrtc_close", {"peer_id": worker_peer_id}, timeout=3.0)
        except Exception:
            pass

    async def start_media_peer(worker_id: str, peer_id: str, offer: dict) -> None:
        for existing_peer_id in list(media_peers):
            await close_media_peer(existing_peer_id)
        try:
            response = await worker_registry.request(worker_id, "webrtc_offer", {
                "peer_id": f"{controller_id}:{peer_id}",
                "offer": {"type": str(offer.get("type", "")), "sdp": str(offer.get("sdp", ""))},
                "ice_servers": settings.WEBRTC_ICE_SERVERS,
            }, timeout=25.0)
            media_peers[peer_id] = worker_id
            await controller_event_hub.send(ws, {"type": "webrtc_answer", "data": {
                "worker_id": worker_id,
                "peer_id": peer_id,
                "answer": response["answer"],
            }})
        except Exception as exc:
            await controller_event_hub.send(ws, {"type": "webrtc_error", "data": {
                "worker_id": worker_id,
                "peer_id": peer_id,
                "message": str(exc),
                "fallback": True,
            }})

    async def start_frame_fallback(worker_id: str, peer_id: str) -> None:
        try:
            try:
                await worker_registry.request(worker_id, "webrtc_close", {
                    "peer_id": f"{controller_id}:{peer_id}",
                }, timeout=3.0)
            except Exception:
                pass
            media_peers[peer_id] = worker_id
            await controller_event_hub.send(ws, {"type": "frame_fallback_ready", "data": {"worker_id": worker_id, "peer_id": peer_id}})
        except Exception as exc:
            await controller_event_hub.send(ws, {"type": "webrtc_error", "data": {"worker_id": worker_id, "peer_id": peer_id, "message": str(exc), "fallback": False}})

    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await controller_event_hub.send(ws, {"type": "error", "data": {"message": "Invalid JSON format"}})
                continue

            action = msg.get("action")
            if action in {"identify", "run_task", "stop_task", "manual_control"}:
                try:
                    supplied_name = msg.get("user_name", controller_name)
                    name = _user_name(supplied_name)
                    if controller_name and name != controller_name:
                        raise ValueError("Reconnect to change your name")
                    controller_name = name
                except ValueError as exc:
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": str(exc), "action": action,
                        "code": "RUN_REJECTED" if action == "run_task" else "IDENTITY_REQUIRED",
                        "worker_id": msg.get("worker_id") or (msg.get("target_worker_ids") or [None])[0],
                    }})
                    continue

            if action == "identify":
                await controller_event_hub.send(ws, {"type": "identity_confirmed", "data": {"user_name": controller_name}})

            elif action == "webrtc_start":
                worker_id = str(msg.get("worker_id", "")).strip()
                peer_id = str(msg.get("peer_id", ""))[:128]
                offer = msg.get("offer")
                if not worker_id or not peer_id or not isinstance(offer, dict):
                    await controller_event_hub.send(ws, {"type": "webrtc_error", "data": {"worker_id": worker_id, "peer_id": peer_id, "message": "Invalid WebRTC offer", "fallback": True}})
                    continue
                schedule_media_operation(start_media_peer, worker_id, peer_id, offer)

            elif action == "webrtc_stop":
                schedule_media_cleanup(str(msg.get("peer_id", "")))

            elif action == "frame_fallback":
                worker_id = str(msg.get("worker_id", "")).strip()
                peer_id = str(msg.get("peer_id", ""))[:128]
                schedule_media_operation(start_frame_fallback, worker_id, peer_id)

            elif action == "manual_control":
                worker_id = str(msg.get("worker_id", "")).strip()
                operation = msg.get("operation")
                if not worker_id:
                    await controller_event_hub.send(ws, {"type": "manual_control_error", "data": {"message": "Target machine is required"}})
                    continue
                if operation == "acquire":
                    if worker_id in current_agents or worker_id in _stopping_workers:
                        await controller_event_hub.send(ws, {"type": "manual_control_error", "data": {
                            "worker_id": worker_id,
                            "message": "Stop the AI task before taking manual control",
                        }})
                        continue
                    try:
                        acquired = await worker_registry.acquire_control(worker_id, controller_id)
                    except LookupError as exc:
                        await controller_event_hub.send(ws, {"type": "manual_control_error", "data": {"worker_id": worker_id, "message": str(exc)}})
                        continue
                    if not acquired:
                        await controller_event_hub.send(ws, {"type": "manual_control_error", "data": {
                            "worker_id": worker_id,
                            "message": "This machine is controlled by another browser",
                        }})
                        continue
                    await worker_registry.set_control_name(worker_id, controller_id, controller_name)
                    await controller_event_hub.broadcast({"type": "worker_occupancy", "data": {
                        "worker_id": worker_id, "busy": True,
                        "control_mode": "manual", "owner_name": controller_name,
                    }})
                    await controller_event_hub.send(ws, {"type": "manual_control_state", "data": {"worker_id": worker_id, "active": True}})
                elif operation == "release":
                    if await worker_registry.has_control(worker_id, controller_id):
                        await worker_registry.release_control(worker_id, controller_id)
                        await controller_event_hub.broadcast({"type": "worker_occupancy", "data": {
                            "worker_id": worker_id, "busy": False,
                            "control_mode": None, "owner_name": None,
                        }})
                    await controller_event_hub.send(ws, {"type": "manual_control_state", "data": {"worker_id": worker_id, "active": False}})
                elif operation == "input":
                    if not await worker_registry.has_control(worker_id, controller_id):
                        await controller_event_hub.send(ws, {"type": "manual_control_error", "data": {
                            "worker_id": worker_id,
                            "message": "Take control before sending input",
                        }})
                        continue
                    try:
                        manual_action = _normalise_manual_action(msg.get("input"))
                    except (TypeError, ValueError) as exc:
                        await controller_event_hub.send(ws, {"type": "manual_control_error", "data": {
                            "worker_id": worker_id,
                            "message": str(exc),
                        }})
                        continue
                    try:
                        result = await worker_registry.request(worker_id, "execute", {"action": manual_action}, timeout=10.0)
                        await controller_event_hub.send(ws, {"type": "manual_control_result", "data": {
                            "worker_id": worker_id,
                            "input_type": manual_action["type"],
                            "result": result,
                        }})
                    except Exception as exc:
                        await controller_event_hub.send(ws, {"type": "manual_control_error", "data": {"worker_id": worker_id, "message": str(exc)}})
                else:
                    await controller_event_hub.send(ws, {"type": "manual_control_error", "data": {"worker_id": worker_id, "message": "Unknown control operation"}})

            elif action == "stop_task":
                target_worker_ids = msg.get("target_worker_ids") or [
                    worker_id for worker_id in current_agents
                    if _task_owners.get(worker_id) == controller_name
                ]
                if not isinstance(target_worker_ids, list) or any(not isinstance(worker_id, str) for worker_id in target_worker_ids):
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": "Invalid target machines", "action": "stop_task", "code": "STOP_REJECTED",
                    }})
                    continue
                denied_ids = [
                    worker_id for worker_id in target_worker_ids
                    if worker_id in current_agents and _task_owners.get(worker_id) != controller_name
                ]
                if denied_ids:
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": "Only the person who started this task can stop it",
                        "action": "stop_task", "code": "STOP_REJECTED", "worker_id": denied_ids[0],
                    }})
                    continue
                if any(worker_id in _stopping_workers for worker_id in target_worker_ids):
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": "A stop request is already in progress", "action": "stop_task", "code": "STOP_REJECTED",
                    }})
                    continue
                target_worker_ids = list(dict.fromkeys(
                    worker_id for worker_id in target_worker_ids if worker_id in current_agents
                ))
                agents_to_stop = [current_agents[worker_id] for worker_id in target_worker_ids]
                if agents_to_stop:
                    tasks_to_stop = [running_tasks.get(worker_id) for worker_id in target_worker_ids]
                    _stopping_workers.update(target_worker_ids)
                    try:
                        for agent in agents_to_stop:
                            agent.cancel()
                        logger.info("Stop task request received")
                        await controller_event_hub.send(ws, {
                            "type": "status",
                            "data": {
                                "status": "cancelling",
                                "message": "Cancelling task...",
                                "worker_id": target_worker_ids[0] if len(target_worker_ids) == 1 else None,
                            },
                        })
                        for task in tasks_to_stop:
                            if task and not task.done():
                                task.cancel()
                        for worker_id in target_worker_ids:
                            if worker_id != "local":
                                try:
                                    await worker_registry.request(worker_id, "stop", timeout=3.0)
                                except Exception:
                                    pass
                    finally:
                        _stopping_workers.difference_update(target_worker_ids)
                else:
                    await controller_event_hub.send(ws, {"type": "error", "data": {"message": "No task is currently running"}})

            elif action == "run_task":
                task_text = msg.get("task", "").strip()
                target_worker_ids = msg.get("target_worker_ids") or ["local"]
                requested_worker_id = target_worker_ids[0] if len(target_worker_ids) == 1 else None
                test_case_id = msg.get("test_case_id", "")
                if not isinstance(test_case_id, str) or len(test_case_id.strip()) > 200:
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": "Test Case ID must be a string of at most 200 characters",
                        "action": "run_task", "code": "RUN_REJECTED",
                        "worker_id": requested_worker_id,
                    }})
                    continue
                test_case_id = test_case_id.strip()
                if not task_text:
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": "Task description cannot be empty",
                        "action": "run_task",
                        "code": "RUN_REJECTED",
                        "worker_id": requested_worker_id,
                    }})
                    continue

                team_id = msg.get("team_id") or DEFAULT_TEAM_ID
                if not team_exists(team_id):
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": "Selected team no longer exists",
                        "action": "run_task",
                        "code": "RUN_REJECTED",
                        "worker_id": requested_worker_id,
                    }})
                    continue

                if len(target_worker_ids) != 1:
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": "Select exactly one target machine",
                        "action": "run_task",
                        "code": "RUN_REJECTED",
                        "worker_id": requested_worker_id,
                    }})
                    continue
                already_running_ids = [
                    worker_id for worker_id in target_worker_ids
                    if worker_id in current_agents or worker_id in _stopping_workers
                ]
                if already_running_ids:
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": f"A task is already running on: {', '.join(already_running_ids)}",
                        "action": "run_task",
                        "code": "RUN_REJECTED",
                        "worker_id": already_running_ids[0],
                    }})
                    continue
                online_workers = {worker["worker_id"]: worker for worker in await worker_registry.list_workers()}
                online_worker_ids = set(online_workers)
                invalid_worker_ids = [worker_id for worker_id in target_worker_ids if worker_id != "local" and worker_id not in online_worker_ids]
                if invalid_worker_ids:
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": f"Target machine is offline: {', '.join(invalid_worker_ids)}",
                        "action": "run_task",
                        "code": "RUN_REJECTED",
                        "worker_id": requested_worker_id,
                    }})
                    continue
                controlled_worker_ids = [
                    worker_id for worker_id in target_worker_ids
                    if await worker_registry.is_controlled_by_other(worker_id, controller_id)
                ]
                if controlled_worker_ids:
                    task_controlled = any(
                        online_workers.get(worker_id, {}).get("control_mode") == "task"
                        for worker_id in controlled_worker_ids
                    )
                    message = (
                        f"A task is already running on: {', '.join(controlled_worker_ids)}"
                        if task_controlled else
                        f"Target machine is under manual control: {', '.join(controlled_worker_ids)}"
                    )
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": message,
                        "action": "run_task",
                        "code": "RUN_REJECTED",
                        "worker_id": requested_worker_id,
                    }})
                    continue
                for worker_id in target_worker_ids:
                    await worker_registry.release_control(worker_id, controller_id)
                execution_owner_id = f"agent:{controller_id}:{target_worker_ids[0]}"
                if (
                    target_worker_ids[0] != "local"
                    and not await worker_registry.acquire_control(target_worker_ids[0], execution_owner_id)
                ):
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": "Target machine control is currently unavailable",
                        "action": "run_task",
                        "code": "RUN_REJECTED",
                        "worker_id": requested_worker_id,
                    }})
                    continue
                async def _run_agent_task(worker_id: str, a: ComputerUseAgent, t: str, team: str, mi: int, mr: int, control_owner_id: str, case_id: str, start_signal: asyncio.Event):
                    started_at = time.perf_counter()
                    result = {"success": False, "steps": [], "message": "Task did not start", "total_cost_usd": 0.0}
                    execution_logs: list[dict] = []

                    async def on_status(payload: dict):
                        execution_logs.extend(_report_log_entries(payload))
                        payload["data"]["worker_id"] = worker_id
                        await controller_event_hub.broadcast(payload)

                    a.on_status = on_status
                    a.replay._notify = a._notify
                    try:
                        await start_signal.wait()
                        result = await a.run_task(
                            task=t,
                            team_id=team,
                            test_case_id=case_id,
                            max_iterations=mi,
                            max_retries=mr,
                        )
                        await controller_event_hub.broadcast({
                            "type": "final_result",
                            "data": {
                                "success": result["success"],
                                "message": result["message"],
                                "total_steps": count_execution_steps(result["steps"]),
                                "total_cost_usd": result.get("total_cost_usd", 0.0),
                                "worker_id": worker_id,
                            },
                        })
                    except asyncio.CancelledError:
                        result = {"success": False, "steps": [], "message": "Task was forcibly cancelled", **a.cost_summary()}
                        result["replay_recording"] = a.replay_recording_metadata()
                        payload = {
                            "type": "complete",
                            "data": {
                                "success": False,
                                "message": "Task was forcibly cancelled",
                                "total_steps": 0,
                                "total_cost_usd": result["total_cost_usd"],
                                "worker_id": worker_id,
                            },
                        }
                        execution_logs.extend(_report_log_entries(payload))
                        await controller_event_hub.broadcast(payload)
                    except Exception as e:
                        logger.exception("Agent task error")
                        result = {"success": False, "steps": [], "message": str(e), "total_cost_usd": 0.0}
                        result["replay_recording"] = a.replay_recording_metadata()
                        payload = {
                            "type": "error",
                            "data": {
                                "message": str(e),
                                "worker_id": worker_id,
                                "terminal": True,
                            },
                        }
                        execution_logs.extend(_report_log_entries(payload))
                        await controller_event_hub.broadcast(payload)
                    finally:
                        try:
                            report = await run_in_threadpool(
                                save_report,
                                task_description=t,
                                test_case_id=case_id,
                                team_id=team,
                                success=result["success"],
                                message=result["message"],
                                total_steps=count_execution_steps(result["steps"]),
                                total_cost_usd=result.get("total_cost_usd", 0.0),
                                cost_details=result.get("cost_details"),
                                duration_seconds=time.perf_counter() - started_at,
                                mode=a._mode,
                                worker_id=worker_id,
                                status=(
                                    "cancelled"
                                    if not result["success"] and "cancel" in result["message"].lower()
                                    else None
                                ),
                                logs=execution_logs,
                                replay_recording=result.get("replay_recording"),
                                execution_type=a.execution_type(),
                            )
                            try:
                                report_summary = {key: value for key, value in report.items()
                                                  if key not in {"logs", "cost_details", "replay_recording"}}
                                await controller_event_hub.broadcast({"type": "report_created", "data": {"report": report_summary}})
                            except Exception:
                                pass
                            optimized_task = result.get("optimized_task", t)
                            replayable_steps = coalesce_replay_steps(
                                [
                                    step for step in result.get("steps", [])
                                    if step.get("action_raw")
                                    and step.get("action_type") not in {"verify", "screenshot"}
                                ],
                                optimized_task,
                            )
                            recording = result.get("replay_recording")
                            save_eligible = can_save_recording(recording)
                            if result.get("success") and not result.get("from_cache") and not save_eligible:
                                reason = recording.get("reason") if isinstance(recording, dict) else ""
                                try:
                                    await controller_event_hub.send(ws, {"type": "memory_save_unavailable", "data": {
                                        "worker_id": worker_id,
                                        "message": reason or INCOMPLETE_RECORDING_MESSAGE,
                                    }})
                                except Exception:
                                    pass
                            if result.get("success") and not result.get("from_cache") and replayable_steps and save_eligible:
                                completion_id = uuid.uuid4().hex
                                pending_completions[completion_id] = {
                                    "task_description": t,
                                    "test_case_id": case_id,
                                    "optimized_task": optimized_task,
                                    "steps": replayable_steps,
                                    "team_id": team,
                                    "worker_id": worker_id,
                                    "replay_recording": deepcopy(recording),
                                }
                                try:
                                    delivered = await controller_event_hub.send(ws, {
                                        "type": "save_prompt",
                                        "data": {
                                            "completion_id": completion_id,
                                            "worker_id": worker_id,
                                            "task_description": t,
                                            "test_case_id": case_id,
                                            "step_count": len(replayable_steps),
                                        },
                                    })
                                    if not delivered:
                                        pending_completions.pop(completion_id, None)
                                except Exception:
                                    pending_completions.pop(completion_id, None)
                        except Exception:
                            logger.exception("Failed to persist task completion")
                        finally:
                            try:
                                await worker_registry.release_control(worker_id, control_owner_id)
                                await controller_event_hub.broadcast({
                                    "type": "worker_occupancy",
                                    "data": {
                                        "worker_id": worker_id,
                                        "busy": False,
                                        "control_mode": None,
                                        "owner_name": None,
                                    },
                                })
                            finally:
                                if current_agents.get(worker_id) is a:
                                    current_agents.pop(worker_id, None)
                                    _task_owners.pop(worker_id, None)
                                if running_tasks.get(worker_id) is asyncio.current_task():
                                    running_tasks.pop(worker_id, None)

                if any(worker_id in current_agents or worker_id in _stopping_workers for worker_id in target_worker_ids):
                    await worker_registry.release_control(target_worker_ids[0], execution_owner_id)
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": f"A task is already running on: {target_worker_ids[0]}",
                        "action": "run_task", "code": "RUN_REJECTED",
                        "worker_id": requested_worker_id,
                    }})
                    continue

                agents_to_start = []
                for worker_id in target_worker_ids:
                    desktop_session = None if worker_id == "local" else RemoteDesktopSession(worker_registry, worker_id)
                    agent = ComputerUseAgent(
                        on_status=lambda _payload: asyncio.sleep(0),
                        mode=msg.get("mode"),
                        desktop_session=desktop_session,
                        replay_verification_attempts=msg.get("replay_verification_attempts", 3),
                        replay_verification_delay_seconds=msg.get("replay_verification_delay_seconds", 5.0),
                    )
                    current_agents[worker_id] = agent
                    _task_owners[worker_id] = controller_name
                    await worker_registry.set_control_name(worker_id, execution_owner_id, controller_name)
                    agents_to_start.append((worker_id, agent))
                start_signal = asyncio.Event()
                for worker_id, agent in agents_to_start:
                    running_tasks[worker_id] = asyncio.create_task(_run_agent_task(
                        worker_id, agent, task_text, team_id,
                        msg.get("max_iterations", settings.MAX_ITERATIONS),
                        msg.get("max_retries", settings.MAX_RETRIES_PER_STEP),
                        execution_owner_id,
                        test_case_id,
                        start_signal,
                    ))
                try:
                    await controller_event_hub.broadcast({
                        "type": "worker_occupancy",
                        "data": {
                            "worker_id": target_worker_ids[0],
                            "busy": True,
                            "control_mode": "task",
                            "owner_name": controller_name,
                        },
                    })
                    await controller_event_hub.send(ws, {"type": "parallel_task_started", "data": {"worker_ids": target_worker_ids}})
                finally:
                    start_signal.set()

            elif action == "save_completion":
                completion_id = str(msg.get("completion_id", ""))
                candidate = pending_completions.get(completion_id)
                if not candidate:
                    await controller_event_hub.send(ws, {"type": "memory_save_error", "data": {"message": "Save request expired"}})
                    continue
                if not can_save_recording(candidate.get("replay_recording")):
                    pending_completions.pop(completion_id, None)
                    await controller_event_hub.send(ws, {"type": "memory_save_error", "data": {
                        "completion_id": completion_id,
                        "worker_id": candidate["worker_id"],
                        "message": INCOMPLETE_RECORDING_MESSAGE,
                    }})
                    continue
                if not team_exists(candidate["team_id"]):
                    await controller_event_hub.send(ws, {"type": "memory_save_error", "data": {
                        "completion_id": completion_id,
                        "message": "The selected team no longer exists",
                    }})
                    continue
                try:
                    record = save_replay_task(**{
                        key: candidate[key]
                        for key in ("task_description", "optimized_task", "steps", "team_id", "test_case_id")
                    })
                    pending_completions.pop(completion_id, None)
                    await controller_event_hub.send(ws, {
                        "type": "memory_saved",
                        "data": {
                            "completion_id": completion_id,
                            "task": record,
                            "worker_id": candidate["worker_id"],
                        },
                    })
                except Exception as e:
                    await controller_event_hub.send(ws, {"type": "memory_save_error", "data": {
                        "completion_id": completion_id,
                        "worker_id": candidate["worker_id"],
                        "message": str(e),
                    }})

            elif action == "discard_completion":
                completion_id = str(msg.get("completion_id", ""))
                candidate = pending_completions.pop(completion_id, None)
                await controller_event_hub.send(ws, {
                    "type": "memory_discarded",
                    "data": {
                        "completion_id": completion_id,
                        "worker_id": candidate.get("worker_id") if candidate else None,
                    },
                })

            elif action == "get_tasks":
                team_id = msg.get("team_id") or DEFAULT_TEAM_ID
                await controller_event_hub.send(ws, {"type": "tasks_list", "data": {"tasks": list_all_tasks(team_id)}})

            elif action == "ping":
                await controller_event_hub.send(ws, {"type": "pong", "data": {}})

            else:
                await controller_event_hub.send(ws, {"type": "error", "data": {"message": f"Unknown action: {action}"}})

    except WebSocketDisconnect as exc:
        close_code = exc.code
        close_reason = exc.reason or "Peer disconnected without a close reason"
    except asyncio.CancelledError:
        close_code = 1001
        close_reason = "Controller handler cancelled"
        raise
    except Exception as e:
        close_code = None
        close_reason = f"{type(e).__name__}; close code unavailable"
        logger.exception("WebSocket handling error controller_id=%s client=%s", controller_id, client)
        await controller_event_hub.send(ws, {"type": "error", "data": {"message": str(e)}})
    finally:
        logger.info(
            "WebSocket client disconnected controller_id=%s client=%s code=%s reason=%s active_tasks=%s",
            controller_id, client, close_code, close_reason, len(current_agents),
        )
        await controller_event_hub.disconnect(ws, code=close_code, reason=close_reason)
        pending_completions.clear()
        media_tasks_to_stop = list(media_tasks)
        for task in media_tasks_to_stop:
            task.cancel()
        if media_tasks_to_stop:
            await asyncio.gather(*media_tasks_to_stop, return_exceptions=True)
        for peer_id in list(media_peers):
            await close_media_peer(peer_id)
        manual_worker_ids = [
            worker["worker_id"] for worker in await worker_registry.list_workers()
            if await worker_registry.has_control(worker["worker_id"], controller_id)
        ]
        await worker_registry.release_all_control(controller_id)
        for worker in await worker_registry.list_workers():
            if worker["worker_id"] in manual_worker_ids:
                await controller_event_hub.broadcast({"type": "worker_occupancy", "data": {
                    key: worker[key] for key in ("worker_id", "busy", "control_mode", "owner_name")
                }})

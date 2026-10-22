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

from backend.api.event_hub import controller_event_hub
from backend.agent.core import ComputerUseAgent
from backend.agent.remote_desktop import RemoteDesktopSession, RemoteWorker, worker_registry
from backend.agent.report_store import save_report
from backend.agent.replay_progress import can_save_recording, INCOMPLETE_RECORDING_MESSAGE
from backend.agent.task_memory import coalesce_replay_steps, list_all_tasks, save_replay_task
from backend.agent.team_store import DEFAULT_TEAM_ID, team_exists
from backend.config import settings

logger = logging.getLogger(__name__)

router = APIRouter()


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
            capabilities=[str(item) for item in registration.get("capabilities", [])],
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
    { "type": "status|step|screenshot|error|complete|cached_hit|ai_message|safety_check|reasoning|worker_occupancy|final_result|report_created|tasks_list|pong", "data": {...} }
    """
    await ws.accept()
    await controller_event_hub.connect(ws)
    logger.info("WebSocket client connected")

    controller_id = uuid.uuid4().hex
    current_agents: dict[str, ComputerUseAgent] = {}
    running_tasks: dict[str, asyncio.Task] = {}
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

            if action == "webrtc_start":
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
                    if worker_id in current_agents:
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
                    await controller_event_hub.send(ws, {"type": "manual_control_state", "data": {"worker_id": worker_id, "active": True}})
                elif operation == "release":
                    await worker_registry.release_control(worker_id, controller_id)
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
                target_worker_ids = msg.get("target_worker_ids") or list(current_agents)
                agents_to_stop = [current_agents[worker_id] for worker_id in target_worker_ids if worker_id in current_agents]
                if agents_to_stop:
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
                    for worker_id in target_worker_ids:
                        task = running_tasks.get(worker_id)
                        if task and not task.done():
                            task.cancel()
                    for worker_id in target_worker_ids:
                        if worker_id != "local":
                            try:
                                await worker_registry.request(worker_id, "stop", timeout=3.0)
                            except Exception:
                                pass
                else:
                    await controller_event_hub.send(ws, {"type": "error", "data": {"message": "No task is currently running"}})

            elif action == "run_task":
                task_text = msg.get("task", "").strip()
                target_worker_ids = msg.get("target_worker_ids") or ["local"]
                requested_worker_id = target_worker_ids[0] if len(target_worker_ids) == 1 else None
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
                already_running_ids = [worker_id for worker_id in target_worker_ids if worker_id in current_agents]
                if already_running_ids:
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": f"A task is already running on: {', '.join(already_running_ids)}",
                        "action": "run_task",
                        "code": "RUN_REJECTED",
                        "worker_id": already_running_ids[0],
                    }})
                    continue
                online_worker_ids = {worker["worker_id"] for worker in await worker_registry.list_workers()}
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
                    await controller_event_hub.send(ws, {"type": "error", "data": {
                        "message": f"Target machine is under manual control: {', '.join(controlled_worker_ids)}",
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
                await controller_event_hub.broadcast({
                    "type": "worker_occupancy",
                    "data": {
                        "worker_id": target_worker_ids[0],
                        "busy": True,
                        "control_mode": "task",
                    },
                })

                async def _run_agent_task(worker_id: str, a: ComputerUseAgent, t: str, team: str, mi: int, mr: int, control_owner_id: str):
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
                        result = await a.run_task(
                            task=t,
                            team_id=team,
                            max_iterations=mi,
                            max_retries=mr,
                        )
                        await controller_event_hub.send(ws, {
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
                        await controller_event_hub.send(ws, payload)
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
                        await controller_event_hub.send(ws, payload)
                    finally:
                        report = save_report(
                            task_description=t,
                            team_id=team,
                            success=result["success"],
                            message=result["message"],
                            total_steps=len(result["steps"]),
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
                        )
                        try:
                            report_summary = {key: value for key, value in report.items()
                                              if key not in {"logs", "cost_details", "replay_recording"}}
                            await controller_event_hub.send(ws, {"type": "report_created", "data": {"report": report_summary}})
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
                                "optimized_task": optimized_task,
                                "steps": replayable_steps,
                                "team_id": team,
                                "worker_id": worker_id,
                                "replay_recording": deepcopy(recording),
                            }
                            try:
                                await controller_event_hub.send(ws, {
                                    "type": "save_prompt",
                                    "data": {
                                        "completion_id": completion_id,
                                        "worker_id": worker_id,
                                        "task_description": t,
                                        "step_count": len(replayable_steps),
                                    },
                                })
                            except Exception:
                                pending_completions.pop(completion_id, None)
                        if current_agents.get(worker_id) is a:
                            current_agents.pop(worker_id, None)
                        if running_tasks.get(worker_id) is asyncio.current_task():
                            running_tasks.pop(worker_id, None)
                        await worker_registry.release_control(worker_id, control_owner_id)
                        await controller_event_hub.broadcast({
                            "type": "worker_occupancy",
                            "data": {
                                "worker_id": worker_id,
                                "busy": False,
                                "control_mode": None,
                            },
                        })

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
                    agents_to_start.append((worker_id, agent))
                await controller_event_hub.send(ws, {"type": "parallel_task_started", "data": {"worker_ids": target_worker_ids}})
                for worker_id, agent in agents_to_start:
                    running_tasks[worker_id] = asyncio.create_task(_run_agent_task(
                        worker_id, agent, task_text, team_id,
                        msg.get("max_iterations", settings.MAX_ITERATIONS),
                        msg.get("max_retries", settings.MAX_RETRIES_PER_STEP),
                        execution_owner_id,
                    ))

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
                        for key in ("task_description", "optimized_task", "steps", "team_id")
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

    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")
    except Exception as e:
        logger.exception("WebSocket handling error")
        await controller_event_hub.send(ws, {"type": "error", "data": {"message": str(e)}})
    finally:
        await controller_event_hub.disconnect(ws)
        media_tasks_to_stop = list(media_tasks)
        for task in media_tasks_to_stop:
            task.cancel()
        if media_tasks_to_stop:
            await asyncio.gather(*media_tasks_to_stop, return_exceptions=True)
        for agent in current_agents.values():
            agent.cancel()
        tasks_to_stop = list(running_tasks.values())
        for task in tasks_to_stop:
            if not task.done():
                task.cancel()
        if tasks_to_stop:
            await asyncio.gather(*tasks_to_stop, return_exceptions=True)
        for peer_id in list(media_peers):
            await close_media_peer(peer_id)
        await worker_registry.release_all_control(controller_id)

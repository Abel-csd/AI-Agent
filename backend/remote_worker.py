"""Run this module on a target Windows PC to provide a controlled desktop worker.

Example:
  set CONTROLLER_URL=ws://controller-host:8000/ws/worker
  set WORKER_TOKEN=replace-with-a-shared-secret
  set WORKER_ID=qa-pc-01
  python -m backend.remote_worker
"""

import asyncio
import base64
import json
import logging
import os
from types import SimpleNamespace

import websockets

from backend.agent.action_library import ActionExecutor
from backend.agent.screenshot import capture_jpeg_sync, get_primary_monitor_info, take_screenshot
from backend.agent.webrtc import WorkerWebRTCManager

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _media_capabilities(mode: str) -> list[str]:
    normalized = mode.strip().lower()
    if normalized == "jpeg":
        return []
    if normalized != "auto":
        raise ValueError("WORKER_MEDIA_MODE must be 'auto' or 'jpeg'")
    return ["webrtc"]


class DesktopWorker:
    def __init__(self) -> None:
        self.controller_url = os.environ.get("CONTROLLER_URL", "")
        self.token = os.environ.get("WORKER_TOKEN", "")
        self.worker_id = os.environ.get("WORKER_ID", os.environ.get("COMPUTERNAME", "worker"))
        self.worker_name = os.environ.get("WORKER_NAME", self.worker_id)
        self.capabilities = _media_capabilities(os.environ.get("WORKER_MEDIA_MODE", "auto"))
        self.display_width = int(os.environ.get("DISPLAY_WIDTH", "1920"))
        self.display_height = int(os.environ.get("DISPLAY_HEIGHT", "1080"))
        self.webrtc = WorkerWebRTCManager(self.display_width, self.display_height, fps=8)
        self._jpeg_viewers: set[str] = set()
        self._frame_task: asyncio.Task | None = None
        self._command_tasks: set[asyncio.Task] = set()
        self._send_lock = asyncio.Lock()
        monitor = get_primary_monitor_info()
        self.executor = ActionExecutor(
            self.display_width,
            self.display_height,
            monitor_left=monitor["left"],
            monitor_top=monitor["top"],
            monitor_width=monitor["width"],
            monitor_height=monitor["height"],
        )

    async def _respond(self, websocket, request_id: str, ok: bool, payload: dict | None = None, error: str = "") -> None:
        async with self._send_lock:
            await websocket.send(json.dumps({
                "type": "response",
                "request_id": request_id,
                "ok": ok,
                "payload": payload or {},
                "error": error,
            }))

    async def _send_preview_frame(self, websocket) -> None:
        frame = await asyncio.to_thread(capture_jpeg_sync, 60)
        if frame is None:
            return
        async with self._send_lock:
            await websocket.send(json.dumps({
                "type": "frame",
                "jpeg_base64": base64.b64encode(frame).decode("ascii"),
            }))

    def _dispatch_command(self, websocket, message: dict) -> asyncio.Task:
        task = asyncio.create_task(self._handle_command(websocket, message))
        self._command_tasks.add(task)
        task.add_done_callback(self._command_tasks.discard)
        return task

    async def _handle_command(self, websocket, message: dict) -> None:
        request_id = message.get("request_id", "")
        command = message.get("command")
        payload = message.get("payload", {})
        try:
            if command == "execute":
                action = SimpleNamespace(**payload["action"])
                result = await self.executor.execute(action)
                await self._respond(websocket, request_id, True, result)
            elif command == "capture":
                screenshot = await take_screenshot(
                    int(payload.get("display_width", self.display_width)),
                    int(payload.get("display_height", self.display_height)),
                )
                await self._respond(websocket, request_id, True, {"screenshot": screenshot})
            elif command == "capture_preview":
                frame = await asyncio.to_thread(capture_jpeg_sync, 60)
                await self._respond(
                    websocket,
                    request_id,
                    frame is not None,
                    {"jpeg_base64": base64.b64encode(frame).decode("ascii")} if frame else None,
                    "Desktop capture failed" if frame is None else "",
                )
            elif command == "stop":
                await self._respond(websocket, request_id, True)
            elif command == "webrtc_offer":
                answer = await self.webrtc.answer(
                    str(payload["peer_id"]),
                    payload["offer"],
                    payload.get("ice_servers"),
                )
                await self._respond(websocket, request_id, True, {"answer": answer})
            elif command == "webrtc_close":
                await self.webrtc.close(str(payload.get("peer_id", "")))
                await self._respond(websocket, request_id, True)
            elif command == "jpeg_start":
                self._jpeg_viewers.add(str(payload.get("peer_id", "legacy")))
                if self._frame_task is None or self._frame_task.done():
                    self._frame_task = asyncio.create_task(self._stream_frames(websocket))
                await self._respond(websocket, request_id, True)
            elif command == "jpeg_stop":
                self._jpeg_viewers.discard(str(payload.get("peer_id", "legacy")))
                if not self._jpeg_viewers and self._frame_task:
                    self._frame_task.cancel()
                    await asyncio.gather(self._frame_task, return_exceptions=True)
                    self._frame_task = None
                await self._respond(websocket, request_id, True)
            else:
                await self._respond(websocket, request_id, False, error=f"Unknown command: {command}")
        except Exception as exc:
            logger.exception("Worker command failed")
            await self._respond(websocket, request_id, False, error=str(exc))

    async def _stream_frames(self, websocket) -> None:
        while self._jpeg_viewers:
            frame = await asyncio.to_thread(capture_jpeg_sync, 60)
            if frame is None:
                logger.warning("Desktop capture failed; retrying JPEG fallback")
                await asyncio.sleep(0.5)
                continue
            async with self._send_lock:
                await websocket.send(json.dumps({
                    "type": "frame",
                    "jpeg_base64": base64.b64encode(frame).decode("ascii"),
                }))
            await asyncio.sleep(0.12)

    async def run(self) -> None:
        if not self.controller_url or not self.token:
            raise RuntimeError("CONTROLLER_URL and WORKER_TOKEN must be configured")
        while True:
            try:
                async with websockets.connect(self.controller_url, ping_interval=20, max_size=20 * 1024 * 1024) as websocket:
                    await websocket.send(json.dumps({
                        "type": "register",
                        "token": self.token,
                        "worker_id": self.worker_id,
                        "name": self.worker_name,
                        "display_width": self.display_width,
                        "display_height": self.display_height,
                        "capabilities": self.capabilities,
                    }))
                    try:
                        async for raw_message in websocket:
                            message = json.loads(raw_message)
                            if message.get("type") == "registered":
                                logger.info(
                                    "Registered with controller as %s (%s)",
                                    self.worker_name,
                                    self.worker_id,
                                )
                                preview_task = asyncio.create_task(self._send_preview_frame(websocket))
                                self._command_tasks.add(preview_task)
                                preview_task.add_done_callback(self._command_tasks.discard)
                            elif message.get("type") == "command":
                                self._dispatch_command(websocket, message)
                    finally:
                        command_tasks = list(self._command_tasks)
                        for task in command_tasks:
                            task.cancel()
                        if command_tasks:
                            await asyncio.gather(*command_tasks, return_exceptions=True)
                        self._jpeg_viewers.clear()
                        if self._frame_task:
                            self._frame_task.cancel()
                            await asyncio.gather(self._frame_task, return_exceptions=True)
                            self._frame_task = None
                        await self.webrtc.close_all()
            except Exception as exc:
                if getattr(exc, "code", None) == 4009:
                    logger.error(
                        "Worker ID '%s' is also being used by another machine. "
                        "Set a unique WORKER_ID, then restart this worker.",
                        self.worker_id,
                    )
                    return
                logger.warning("Controller connection lost: %s; retrying", exc)
                await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(DesktopWorker().run())

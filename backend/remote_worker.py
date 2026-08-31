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

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class DesktopWorker:
    def __init__(self) -> None:
        self.controller_url = os.environ.get("CONTROLLER_URL", "")
        self.token = os.environ.get("WORKER_TOKEN", "")
        self.worker_id = os.environ.get("WORKER_ID", os.environ.get("COMPUTERNAME", "worker"))
        self.worker_name = os.environ.get("WORKER_NAME", self.worker_id)
        self.display_width = int(os.environ.get("DISPLAY_WIDTH", "1920"))
        self.display_height = int(os.environ.get("DISPLAY_HEIGHT", "1080"))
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
        await websocket.send(json.dumps({
            "type": "response",
            "request_id": request_id,
            "ok": ok,
            "payload": payload or {},
            "error": error,
        }))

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
            elif command == "stop":
                await self._respond(websocket, request_id, True)
            else:
                await self._respond(websocket, request_id, False, error=f"Unknown command: {command}")
        except Exception as exc:
            logger.exception("Worker command failed")
            await self._respond(websocket, request_id, False, error=str(exc))

    async def _stream_frames(self, websocket) -> None:
        while True:
            frame = await asyncio.to_thread(capture_jpeg_sync, 65)
            await websocket.send(json.dumps({
                "type": "frame",
                "jpeg_base64": base64.b64encode(frame).decode("ascii"),
            }))
            await asyncio.sleep(0.4)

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
                    }))
                    frame_task = asyncio.create_task(self._stream_frames(websocket))
                    try:
                        async for raw_message in websocket:
                            message = json.loads(raw_message)
                            if message.get("type") == "command":
                                await self._handle_command(websocket, message)
                    finally:
                        frame_task.cancel()
                        await asyncio.gather(frame_task, return_exceptions=True)
            except Exception as exc:
                logger.warning("Controller connection lost: %s; retrying", exc)
                await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(DesktopWorker().run())

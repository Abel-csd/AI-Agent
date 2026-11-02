"""Remote desktop worker registry and desktop-session adapter for the controller."""

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

from fastapi import WebSocket

logger = logging.getLogger(__name__)


@dataclass
class RemoteWorker:
    worker_id: str
    name: str
    websocket: WebSocket
    display_width: int
    display_height: int
    capabilities: list[str] = field(default_factory=list)
    connected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    last_seen_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    pending: dict[str, asyncio.Future] = field(default_factory=dict)

    def summary(self) -> dict:
        return {
            "worker_id": self.worker_id,
            "name": self.name,
            "display_width": self.display_width,
            "display_height": self.display_height,
            "connected_at": self.connected_at,
            "last_seen_at": self.last_seen_at,
            "status": "online",
            "capabilities": self.capabilities,
        }


class RemoteWorkerRegistry:
    """Owns connected remote workers and multiplexes controller RPC commands."""

    def __init__(self) -> None:
        self._workers: dict[str, RemoteWorker] = {}
        self._control_owners: dict[str, str] = {}
        self._control_names: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def register(self, worker: RemoteWorker) -> None:
        async with self._lock:
            previous = self._workers.pop(worker.worker_id, None)
            self._control_owners.pop(worker.worker_id, None)
            self._control_names.pop(worker.worker_id, None)
            self._workers[worker.worker_id] = worker
        if previous:
            for future in previous.pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("Remote worker was replaced by a new connection"))
            previous.pending.clear()
            try:
                await previous.websocket.close(
                    code=4009,
                    reason=f"Duplicate WORKER_ID '{worker.worker_id}' was replaced",
                )
            except Exception:
                logger.debug("Previous worker socket was already closed: %s", worker.worker_id)
            logger.warning(
                "Duplicate worker ID replaced an existing connection: %s. "
                "Configure a unique WORKER_ID on every machine.",
                worker.worker_id,
            )
        logger.info("Remote worker connected: %s (%s)", worker.name, worker.worker_id)

    async def disconnect(self, worker_id: str, expected: RemoteWorker | None = None) -> None:
        async with self._lock:
            worker = self._workers.get(worker_id)
            if worker is None or (expected is not None and worker is not expected):
                return
            self._workers.pop(worker_id, None)
            self._control_owners.pop(worker_id, None)
            self._control_names.pop(worker_id, None)
        for future in worker.pending.values():
            if not future.done():
                future.set_exception(ConnectionError("Remote worker disconnected"))
        logger.info("Remote worker disconnected: %s", worker_id)

    async def list_workers(self) -> list[dict]:
        async with self._lock:
            summaries = []
            for worker_id, worker in self._workers.items():
                summary = worker.summary()
                owner = self._control_owners.get(worker_id)
                control_mode = (
                    "task" if owner and owner.startswith("agent:")
                    else "manual" if owner
                    else None
                )
                summary["busy"] = owner is not None
                summary["status"] = "running" if control_mode == "task" else "busy" if owner else "free"
                summary["control_mode"] = control_mode
                summary["owner_name"] = self._control_names.get(worker_id)
                summaries.append(summary)
            return summaries

    async def acquire_control(self, worker_id: str, owner_id: str) -> bool:
        """Exclusively lease one online worker to a browser controller."""
        async with self._lock:
            if worker_id not in self._workers:
                raise LookupError("Target machine is offline")
            owner = self._control_owners.get(worker_id)
            if owner and owner != owner_id:
                return False
            self._control_owners[worker_id] = owner_id
            return True

    async def set_control_name(self, worker_id: str, owner_id: str, name: str) -> None:
        async with self._lock:
            if self._control_owners.get(worker_id) == owner_id:
                self._control_names[worker_id] = name

    async def release_control(self, worker_id: str, owner_id: str) -> None:
        async with self._lock:
            if self._control_owners.get(worker_id) == owner_id:
                self._control_owners.pop(worker_id, None)
                self._control_names.pop(worker_id, None)

    async def release_all_control(self, owner_id: str) -> None:
        async with self._lock:
            for worker_id in [key for key, owner in self._control_owners.items() if owner == owner_id]:
                self._control_owners.pop(worker_id, None)
                self._control_names.pop(worker_id, None)

    async def has_control(self, worker_id: str, owner_id: str) -> bool:
        async with self._lock:
            return self._control_owners.get(worker_id) == owner_id

    async def is_controlled_by_other(self, worker_id: str, owner_id: str) -> bool:
        async with self._lock:
            owner = self._control_owners.get(worker_id)
            return owner is not None and owner != owner_id

    async def receive(self, worker_id: str, worker: RemoteWorker, message: dict) -> None:
        async with self._lock:
            if self._workers.get(worker_id) is not worker:
                return
        worker.last_seen_at = datetime.now(timezone.utc).isoformat()
        message_type = message.get("type")
        if message_type == "response":
            request_id = message.get("request_id")
            future = worker.pending.pop(request_id, None)
            if future and not future.done():
                future.set_result(message)

    async def request(self, worker_id: str, command: str, payload: dict | None = None, timeout: float = 30.0) -> dict:
        async with self._lock:
            worker = self._workers.get(worker_id)
            if worker is None:
                raise LookupError("Target machine is offline")
            request_id = uuid4().hex
            future = asyncio.get_running_loop().create_future()
            worker.pending[request_id] = future
        try:
            await worker.websocket.send_text(json.dumps({
                "type": "command",
                "request_id": request_id,
                "command": command,
                "payload": payload or {},
            }))
            response = await asyncio.wait_for(future, timeout=timeout)
            if not response.get("ok", False):
                raise RuntimeError(response.get("error", "Remote worker command failed"))
            return response.get("payload", {})
        finally:
            worker.pending.pop(request_id, None)


class RemoteDesktopSession:
    """Executor-compatible desktop adapter which runs commands on one worker."""

    def __init__(self, registry: RemoteWorkerRegistry, worker_id: str) -> None:
        self._registry = registry
        self.worker_id = worker_id

    async def execute(self, action) -> dict:
        action_data = vars(action) if hasattr(action, "__dict__") else action
        return await self._registry.request(self.worker_id, "execute", {"action": action_data})

    async def capture_screenshot(self, display_width: int, display_height: int) -> Optional[str]:
        response = await self._registry.request(
            self.worker_id,
            "capture",
            {"display_width": display_width, "display_height": display_height},
        )
        return response.get("screenshot")


worker_registry = RemoteWorkerRegistry()

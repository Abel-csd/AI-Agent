import asyncio
import json
import unittest
from unittest.mock import patch

from fastapi import WebSocketDisconnect

from backend.agent.remote_desktop import RemoteWorker, RemoteWorkerRegistry
from backend.api.websocket import websocket_endpoint


class ControllerTaskLeaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_failure_releases_task_lease(self):
        registry = RemoteWorkerRegistry()
        released = asyncio.Event()
        messages = []
        original_release = registry.release_control

        async def release(worker_id, owner_id):
            await original_release(worker_id, owner_id)
            if owner_id.startswith("agent:"):
                released.set()

        class Socket:
            received = False

            async def accept(self):
                pass

            async def send_json(self, payload):
                messages.append(payload)

            async def receive_text(self):
                if not self.received:
                    self.received = True
                    return json.dumps({"action": "run_task", "user_name": "Alice", "task": "Test",
                                       "target_worker_ids": ["machine-a"]})
                try:
                    await asyncio.wait_for(released.wait(), timeout=1)
                    await asyncio.sleep(0)
                except asyncio.TimeoutError:
                    pass
                raise WebSocketDisconnect()

        await registry.register(RemoteWorker("machine-a", "Machine A", object(), 1920, 1080))
        with (
            patch("backend.api.websocket.worker_registry", registry),
            patch.object(registry, "release_control", side_effect=release),
            patch("backend.api.websocket.ComputerUseAgent.run_task", return_value={
                "success": True, "message": "Complete", "steps": [],
            }),
            patch("backend.api.websocket.save_report", side_effect=OSError("Disk unavailable")),
        ):
            await websocket_endpoint(Socket())

        worker = (await registry.list_workers())[0]
        self.assertFalse(worker["busy"])
        self.assertEqual(worker["status"], "free")
        self.assertTrue(any(m["type"] == "worker_occupancy" and not m["data"]["busy"]
                            for m in messages))

    async def test_other_browser_task_is_not_reported_as_manual_control(self):
        registry = RemoteWorkerRegistry()
        await registry.register(RemoteWorker("machine-a", "Machine A", object(), 1920, 1080))
        await registry.acquire_control("machine-a", "agent:other-browser:machine-a")
        messages = []

        class Socket:
            received = False

            async def accept(self):
                pass

            async def send_json(self, payload):
                messages.append(payload)

            async def receive_text(self):
                if self.received:
                    raise WebSocketDisconnect()
                self.received = True
                return json.dumps({"action": "run_task", "user_name": "Alice", "task": "Test",
                                   "target_worker_ids": ["machine-a"]})

        with patch("backend.api.websocket.worker_registry", registry):
            await websocket_endpoint(Socket())

        error = next(m for m in messages if m["type"] == "error")
        self.assertIn("task is already running", error["data"]["message"])
        self.assertNotIn("manual control", error["data"]["message"])
        self.assertTrue(await registry.has_control("machine-a", "agent:other-browser:machine-a"))


if __name__ == "__main__":
    unittest.main()

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import WebSocketDisconnect

from backend.agent.remote_desktop import RemoteWorker, RemoteWorkerRegistry
from backend.agent.report_store import get_report
from backend.agent.response_stream import create_response, settings
from backend.api.event_hub import ControllerEventHub
from backend.api.websocket import shutdown_agent_tasks, websocket_endpoint, worker_websocket_endpoint
import backend.api.websocket as websocket_module


class ControllerSocket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()
        self.client = SimpleNamespace(host="127.0.0.1", port=1234)

    async def accept(self):
        pass

    async def receive_text(self):
        message = await self.incoming.get()
        if isinstance(message, WebSocketDisconnect):
            raise message
        return json.dumps(message)

    async def send_text(self, text):
        await self.outgoing.put(json.loads(text))

    async def send_json(self, payload):
        await self.send_text(json.dumps(payload))

    async def close(self, code=1000, reason=""):
        await self.incoming.put(WebSocketDisconnect(code=code, reason=reason))

    async def receive(self, message_type):
        async with asyncio.timeout(2):
            while True:
                message = await self.outgoing.get()
                if message["type"] == message_type:
                    return message


class ControllerConnectionLifetimeTests(unittest.IsolatedAsyncioTestCase):
    async def exercise_detached_task(self, *, stop=False, shutdown=False):
        registry = RemoteWorkerRegistry()
        hub = ControllerEventHub()
        await registry.register(RemoteWorker("machine-a", "Machine A", object(), 1920, 1080))
        started, finish = asyncio.Event(), asyncio.Event()

        async def run_task(agent, **kwargs):
            await agent._notify("ai_message", {"messages": ["Original task log"]})
            started.set()
            await finish.wait()
            return {"success": True, "message": "Complete", "steps": []}

        first, second = ControllerSocket(), ControllerSocket()
        handlers = []
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("backend.agent.report_store.REPORTS_FILE", str(Path(directory) / "reports.json")),
            patch("backend.api.websocket.worker_registry", registry),
            patch("backend.api.websocket.controller_event_hub", hub),
            patch("backend.api.websocket.ComputerUseAgent.run_task", autospec=True, side_effect=run_task),
            patch.object(registry, "request", return_value={}),
        ):
            try:
                handlers.append(asyncio.create_task(websocket_endpoint(first)))
                await first.incoming.put({"action": "run_task", "user_name": "Alice", "task": "Original task",
                                          "test_case_id": "CASE-1", "target_worker_ids": ["machine-a"]})
                await asyncio.wait_for(started.wait(), 2)
                task = websocket_module._running_tasks["machine-a"]
                await first.close(code=1011, reason="keepalive ping timeout")
                await asyncio.wait_for(handlers[0], 2)
                self.assertFalse(task.done())
                self.assertIn("machine-a", websocket_module._active_agents)
                self.assertTrue((await registry.list_workers())[0]["busy"])

                handlers.append(asyncio.create_task(websocket_endpoint(second)))
                await second.incoming.put({"action": "ping"})
                await second.receive("pong")
                if stop:
                    await second.incoming.put({"action": "run_task", "user_name": "Alice", "task": "Duplicate",
                                               "target_worker_ids": ["machine-a"]})
                    rejected = await second.receive("error")
                    self.assertEqual(rejected["data"]["code"], "RUN_REJECTED")
                    await second.incoming.put({"action": "stop_task", "target_worker_ids": ["machine-a"]})
                elif shutdown:
                    await shutdown_agent_tasks()
                else:
                    finish.set()

                await asyncio.wait_for(asyncio.shield(task), 2)
                created = await second.receive("report_created")
                report = get_report(created["data"]["report"]["report_id"])
                self.assertEqual(report["task_description"], "Original task")
                self.assertEqual(report["test_case_id"], "CASE-1")
                self.assertEqual(report["status"], "cancelled" if stop or shutdown else "success")
                self.assertTrue(any("Original task log" in entry["message"] for entry in report["logs"]))
                self.assertNotIn("machine-a", websocket_module._active_agents)
                self.assertNotIn("machine-a", websocket_module._running_tasks)
                self.assertFalse((await registry.list_workers())[0]["busy"])
            finally:
                finish.set()
                await shutdown_agent_tasks()
                for socket in (first, second):
                    await socket.close()
                await asyncio.gather(*handlers, return_exceptions=True)

    async def test_disconnect_preserves_task_lease_and_persists_report_for_reconnected_browser(self):
        await self.exercise_detached_task()

    async def test_same_name_reconnected_browser_can_stop_task_and_cannot_start_duplicate(self):
        await self.exercise_detached_task(stop=True)

    async def test_server_shutdown_cancels_detached_task_and_saves_report(self):
        await self.exercise_detached_task(shutdown=True)

    async def test_worker_disconnect_diagnostics_include_peer_and_reason_without_token(self):
        registry = RemoteWorkerRegistry()
        socket = ControllerSocket()
        await socket.incoming.put({"type": "register", "worker_id": "machine-a", "token": "private-test-token"})
        await socket.close(code=1011, reason="keepalive ping timeout")
        with (
            patch("backend.api.websocket.worker_registry", registry),
            patch.object(settings, "WORKER_TOKEN", "private-test-token"),
            self.assertLogs("backend.api.websocket", level="INFO") as captured,
        ):
            await worker_websocket_endpoint(socket)
        logs = "\n".join(captured.output)
        self.assertIn("127.0.0.1", logs)
        self.assertIn("machine-a", logs)
        self.assertIn("code=1011", logs)
        self.assertIn("keepalive ping timeout", logs)
        self.assertNotIn("private-test-token", logs)
        self.assertEqual(await registry.list_workers(), [])

    async def test_slow_client_does_not_delay_model_request_after_image_notification(self):
        hub = ControllerEventHub()
        entered, release = asyncio.Event(), asyncio.Event()
        model_called = asyncio.Event()

        class SlowSocket:
            async def send_text(self, text):
                entered.set()
                await release.wait()

            async def close(self, **kwargs):
                pass

        socket = SlowSocket()
        await hub.connect(socket)

        async def notify(message_type, data):
            await hub.broadcast({"type": message_type, "data": data})

        async def model_create(**kwargs):
            model_called.set()
            return "Complete"

        client = SimpleNamespace(responses=SimpleNamespace(create=model_create))
        task = None
        try:
            with patch.object(settings, "STREAM_RESPONSES", False):
                task = asyncio.create_task(create_response(
                    client, notify, iteration=1,
                    input=[{"type": "input_image", "image_url": "data:image/png;base64,aGVsbG8="}],
                ))
                await asyncio.wait_for(model_called.wait(), 1)
                self.assertEqual(await task, "Complete")
                await asyncio.wait_for(entered.wait(), 1)
                self.assertFalse(release.is_set())
        finally:
            release.set()
            if task is not None:
                await asyncio.gather(task, return_exceptions=True)
            await hub.disconnect(socket)


if __name__ == "__main__":
    unittest.main()

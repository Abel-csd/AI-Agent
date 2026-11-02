import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import app
from backend.agent.cost_tracker import CostTracker
from backend.agent.remote_desktop import RemoteWorker, RemoteWorkerRegistry
from backend.agent.report_store import get_report
from backend.api.event_hub import ControllerEventHub
from backend.api.websocket import shutdown_agent_tasks, websocket_endpoint
import backend.api.websocket as websocket_module


class ControllerStopTaskTests(unittest.TestCase):
    def test_missing_or_invalid_name_cannot_start_or_stop(self):
        with (
            patch("backend.api.websocket.ComputerUseAgent.run_task") as run,
            TestClient(app) as client,
            client.websocket_connect("/ws") as websocket,
        ):
            for name in (None, "", "   ", "x" * 101, 123, "A\nB"):
                for action in ("run_task", "stop_task"):
                    websocket.send_json({"action": action, "user_name": name,
                                         "task": "Test", "target_worker_ids": ["local"]})
                    reply = websocket.receive_json()
                    self.assertEqual(reply["type"], "error")
                    self.assertEqual(reply["data"]["action"], action)
            run.assert_not_called()

    def test_forced_cancel_saves_incurred_cost_and_token_details(self):
        async def wait_for_reply(agent, *_args, **_kwargs):
            agent._execution_context = SimpleNamespace(
                execution_type="cost_saving_ai", replay_execution_log=[],
                live_execution_log=[], response_chain_images=1, context_rollovers=0,
            )
            agent._cost_tracker = CostTracker()
            agent._cost_tracker.add_analysis({
                "input_tokens": 100, "output_tokens": 10,
                "cached_input_tokens": 40, "cost_usd": 0.01,
            })
            agent._cost_tracker.add_execution_tokens(200, 20, 10, 50, cached_input_tokens=80)
            await agent._cost_tracker.emit_current_cost(agent._notify)
            await asyncio.Event().wait()

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("backend.agent.report_store.REPORTS_FILE", str(Path(directory) / "reports.json")),
            patch("backend.api.websocket.ComputerUseAgent.run_task", autospec=True, side_effect=wait_for_reply),
            TestClient(app) as client,
            client.websocket_connect("/ws") as websocket,
        ):
            websocket.send_json({"action": "run_task", "user_name": "Alice", "task": "Paid run", "target_worker_ids": ["local"]})
            while True:
                message = websocket.receive_json()
                if message["type"] == "usage_update":
                    incurred_cost = message["data"]["current_cost_usd"]
                    break
            websocket.send_json({"action": "stop_task", "target_worker_ids": ["local"]})
            messages = []
            while True:
                message = websocket.receive_json()
                messages.append(message)
                if message["type"] == "worker_occupancy" and not message["data"]["busy"]:
                    break
            summary = next(m for m in messages if m["type"] == "report_created")["data"]["report"]
            report = get_report(summary["report_id"])
            self.assertEqual(report["status"], "cancelled")
            self.assertEqual(report["execution_type"], "cost_saving_ai")
            self.assertEqual(summary["execution_type"], "cost_saving_ai")
            self.assertGreater(incurred_cost, 0)
            self.assertAlmostEqual(report["total_cost_usd"], incurred_cost)
            self.assertAlmostEqual(summary["total_cost_usd"], incurred_cost)
            self.assertEqual(report["cost_details"]["totals"]["input_tokens"], 300)
            self.assertEqual(report["cost_details"]["totals"]["output_tokens"], 30)
            self.assertEqual(report["cost_details"]["totals"]["cached_input_tokens"], 120)
            complete = next(m for m in messages if m["type"] == "complete")
            self.assertAlmostEqual(complete["data"]["total_cost_usd"], incurred_cost)

    def test_stop_cancels_task_while_waiting_for_reply(self):
        async def wait_for_reply(*_args, **_kwargs):
            await asyncio.Event().wait()

        with (
            patch("backend.api.websocket.ComputerUseAgent.run_task", side_effect=wait_for_reply),
            patch("backend.api.websocket.save_report", return_value={}),
        ):
            with TestClient(app) as client:
                with client.websocket_connect("/ws") as websocket:
                    websocket.send_json({
                        "action": "run_task",
                        "user_name": "Alice",
                        "task": "wait for model reply",
                        "target_worker_ids": ["local"],
                    })

                    while websocket.receive_json()["type"] != "parallel_task_started":
                        pass

                    websocket.send_json({
                        "action": "stop_task",
                        "target_worker_ids": ["local"],
                    })

                    messages = []
                    while not any(message["type"] == "complete" for message in messages):
                        messages.append(websocket.receive_json())

                    self.assertTrue(any(
                        message["type"] == "status"
                        and message["data"]["status"] == "cancelling"
                        for message in messages
                    ))
                    complete = next(message for message in messages if message["type"] == "complete")
                    self.assertEqual(complete["data"]["message"], "Task was forcibly cancelled")


class ControllerOwnershipTests(unittest.IsolatedAsyncioTestCase):
    async def test_inflight_remote_stop_cannot_interrupt_a_new_owner(self):
        from test_controller_connection_lifetime import ControllerSocket

        registry = RemoteWorkerRegistry()
        hub = ControllerEventHub()
        await registry.register(RemoteWorker("machine-a", "Machine A", object(), 1920, 1080))
        first, second = ControllerSocket(), ControllerSocket()
        entered, release = asyncio.Event(), asyncio.Event()
        handlers = []

        async def run_task(*args, **kwargs):
            await asyncio.Event().wait()

        async def stop_request(*args, **kwargs):
            entered.set()
            await release.wait()
            return {}

        with (
            patch("backend.api.websocket.worker_registry", registry),
            patch("backend.api.websocket.controller_event_hub", hub),
            patch("backend.api.websocket.ComputerUseAgent.run_task", side_effect=run_task),
            patch("backend.api.websocket.save_report", return_value={}),
            patch.object(registry, "request", side_effect=stop_request),
        ):
            try:
                for socket in (first, second):
                    handlers.append(asyncio.create_task(websocket_endpoint(socket)))
                await first.incoming.put({"action": "run_task", "user_name": "Alice",
                                          "task": "Wait", "target_worker_ids": ["machine-a"]})
                await first.receive("parallel_task_started")
                task = websocket_module._running_tasks["machine-a"]
                await first.incoming.put({"action": "stop_task", "target_worker_ids": ["machine-a"]})
                await asyncio.wait_for(entered.wait(), 2)
                await asyncio.wait_for(asyncio.shield(task), 2)
                self.assertNotIn("machine-a", websocket_module._active_agents)
                await second.incoming.put({"action": "run_task", "user_name": "Bob",
                                           "task": "New run", "target_worker_ids": ["machine-a"]})
                error = await second.receive("error")
                self.assertEqual(error["data"]["code"], "RUN_REJECTED")
                await second.incoming.put({"action": "manual_control", "operation": "acquire", "worker_id": "machine-a"})
                await second.receive("manual_control_error")
                release.set()
                await first.incoming.put({"action": "ping"})
                await first.receive("pong")
                self.assertFalse(websocket_module._stopping_workers)
                await second.incoming.put({"action": "run_task", "task": "New run", "target_worker_ids": ["machine-a"]})
                await second.receive("parallel_task_started")
                self.assertEqual(websocket_module._task_owners["machine-a"], "Bob")
            finally:
                release.set()
                await shutdown_agent_tasks()
                for socket in (first, second):
                    await socket.close()
                await asyncio.gather(*handlers, return_exceptions=True)

    async def test_other_names_and_mixed_targets_cannot_cancel_tasks(self):
        from test_controller_connection_lifetime import ControllerSocket

        registry = RemoteWorkerRegistry()
        hub = ControllerEventHub()
        for worker_id in ("machine-a", "machine-b"):
            await registry.register(RemoteWorker(worker_id, worker_id, object(), 1920, 1080))
        first, second = ControllerSocket(), ControllerSocket()
        handlers = []

        async def run_task(*args, **kwargs):
            await asyncio.Event().wait()

        with (
            patch("backend.api.websocket.worker_registry", registry),
            patch("backend.api.websocket.controller_event_hub", hub),
            patch("backend.api.websocket.ComputerUseAgent.run_task", side_effect=run_task),
            patch("backend.api.websocket.save_report", return_value={}),
            patch.object(registry, "request", return_value={}) as request,
        ):
            try:
                for socket, name, worker_id in ((first, "Alice", "machine-a"), (second, "Bob", "machine-b")):
                    handlers.append(asyncio.create_task(websocket_endpoint(socket)))
                    await socket.incoming.put({"action": "run_task", "user_name": name,
                                               "task": "Wait", "target_worker_ids": [worker_id]})
                    await socket.receive("parallel_task_started")
                tasks = dict(websocket_module._running_tasks)
                owners = {worker["worker_id"]: worker["owner_name"] for worker in await registry.list_workers()}
                self.assertEqual(owners, {"machine-a": "Alice", "machine-b": "Bob"})
                for targets in (["machine-a"], ["machine-b", "machine-a"]):
                    await second.incoming.put({"action": "stop_task", "target_worker_ids": targets})
                    error = await second.receive("error")
                    self.assertEqual(error["data"]["code"], "STOP_REJECTED")
                    self.assertTrue(all(not task.done() for task in tasks.values()))
                    request.assert_not_called()
                await second.incoming.put({"action": "stop_task", "user_name": "Alice", "target_worker_ids": ["machine-a"]})
                error = await second.receive("error")
                self.assertEqual(error["data"]["code"], "IDENTITY_REQUIRED")
                request.assert_not_called()
                # Without explicit targets Bob may stop only Bob's own tasks.
                await second.incoming.put({"action": "stop_task"})
                await asyncio.wait_for(asyncio.shield(tasks["machine-b"]), 2)
                self.assertFalse(tasks["machine-a"].done())
                request.assert_awaited_once_with("machine-b", "stop", timeout=3.0)
                await first.incoming.put({"action": "stop_task", "target_worker_ids": ["machine-a"]})
                await asyncio.wait_for(asyncio.shield(tasks["machine-a"]), 2)
                self.assertFalse(websocket_module._task_owners)
                self.assertTrue(all(worker["owner_name"] is None for worker in await registry.list_workers()))
            finally:
                await shutdown_agent_tasks()
                for socket in (first, second):
                    await socket.close()
                await asyncio.gather(*handlers, return_exceptions=True)

    async def test_manual_busy_name_is_cleared_on_release_and_disconnect(self):
        from test_controller_connection_lifetime import ControllerSocket

        registry = RemoteWorkerRegistry()
        hub = ControllerEventHub()
        await registry.register(RemoteWorker("machine-a", "Machine A", object(), 1920, 1080))
        socket = ControllerSocket()
        with (
            patch("backend.api.websocket.worker_registry", registry),
            patch("backend.api.websocket.controller_event_hub", hub),
        ):
            handler = asyncio.create_task(websocket_endpoint(socket))
            try:
                await socket.incoming.put({"action": "manual_control", "operation": "acquire",
                                           "worker_id": "machine-a", "user_name": "  Alice  "})
                await socket.receive("manual_control_state")
                worker = (await registry.list_workers())[0]
                self.assertEqual(worker["owner_name"], "Alice")
                self.assertEqual(worker["status"], "busy")
                await socket.incoming.put({"action": "manual_control", "operation": "release", "worker_id": "machine-a"})
                await socket.receive("manual_control_state")
                self.assertIsNone((await registry.list_workers())[0]["owner_name"])
                await socket.incoming.put({"action": "manual_control", "operation": "acquire", "worker_id": "machine-a"})
                await socket.receive("manual_control_state")
            finally:
                await socket.close()
                await asyncio.wait_for(handler, 2)
            self.assertIsNone((await registry.list_workers())[0]["owner_name"])


if __name__ == "__main__":
    unittest.main()
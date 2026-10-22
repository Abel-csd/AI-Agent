import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import app
from backend.agent.cost_tracker import CostTracker
from backend.agent.report_store import get_report


class ControllerStopTaskTests(unittest.TestCase):
    def test_forced_cancel_saves_incurred_cost_and_token_details(self):
        async def wait_for_reply(agent, *_args, **_kwargs):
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
            websocket.send_json({"action": "run_task", "task": "Paid run", "target_worker_ids": ["local"]})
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


if __name__ == "__main__":
    unittest.main()
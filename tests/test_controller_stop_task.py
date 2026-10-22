import asyncio
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import app


class ControllerStopTaskTests(unittest.TestCase):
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
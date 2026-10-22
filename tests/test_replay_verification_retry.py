import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.agent.replay import ReplayEngine
from backend.agent.task_memory import coalesce_replay_steps


class ReplayVerificationRetryTests(unittest.TestCase):
    def test_verification_extracts_cached_tokens(self):
        response = SimpleNamespace(
            usage=SimpleNamespace(input_tokens=100, output_tokens=10,
                                  input_tokens_details=SimpleNamespace(cached_tokens=60)),
            output=[SimpleNamespace(type="text", text="YES")],
        )
        replay = ReplayEngine(
            client=SimpleNamespace(responses=SimpleNamespace(create=AsyncMock(return_value=response))),
            model="test-model", cost_input_per_m=0, cost_output_per_m=0,
            executor=object(), notify_fn=AsyncMock(), is_cancelled_fn=lambda: False,
        )
        result = asyncio.run(replay.verify_step_with_ai("shot", "Click"))
        self.assertEqual(result["cached_input_tokens"], 60)

    def test_same_test_step_keeps_each_replay_verification_checkpoint(self):
        executor = SimpleNamespace(execute=AsyncMock(return_value={
            "success": True, "action_type": "click", "detail": "Click",
        }))
        capture = AsyncMock(side_effect=["shot-1", "shot-2", "shot-3"])
        replay = ReplayEngine(
            client=object(), model="test-model", cost_input_per_m=0, cost_output_per_m=0,
            executor=executor, notify_fn=AsyncMock(), is_cancelled_fn=lambda: False,
            capture_screenshot=capture, verification_attempts=1, verification_delay_seconds=0,
        )
        replay.verify_step_with_ai = AsyncMock(return_value={
            "success": True, "input_tokens": 0, "output_tokens": 0,
            "cost_usd": 0, "reply": "YES",
        })
        steps = coalesce_replay_steps([{
            "step_index": 1, "action_type": "click", "reason": "Open settings",
            "action_raw": {"type": "click", "x": index, "y": 20},
        } for index in range(3)])

        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
            result = asyncio.run(replay.replay_steps(steps))

        self.assertTrue(result["ok"])
        self.assertEqual(len(result["completed_steps"]), 3)
        self.assertEqual(executor.execute.await_count, 3)
        self.assertEqual(capture.await_count, 3)
        self.assertEqual(
            [call.args[0] for call in replay.verify_step_with_ai.await_args_list],
            ["shot-1", "shot-2", "shot-3"],
        )

    def test_uses_replay_delay_between_batch_actions(self):
        executor = SimpleNamespace(execute=AsyncMock(return_value={
            "success": True,
            "action_type": "click",
            "detail": "Click test button",
        }))
        replay = ReplayEngine(
            client=object(),
            model="test-model",
            cost_input_per_m=0,
            cost_output_per_m=0,
            executor=executor,
            notify_fn=AsyncMock(),
            is_cancelled_fn=lambda: False,
            capture_screenshot=AsyncMock(return_value="shot-1"),
            verification_attempts=1,
            verification_delay_seconds=0.25,
        )
        replay.verify_step_with_ai = AsyncMock(return_value={
            "success": True,
            "input_tokens": 1,
            "output_tokens": 1,
            "cost_usd": 0,
            "reply": "YES ready",
        })
        steps = [{
            "replay_index": 1,
            "action_type": "batch",
            "action_raw": {
                "type": "batch",
                "actions": [
                    {"type": "click", "x": 10, "y": 20},
                    {"type": "click", "x": 30, "y": 40},
                ],
            },
            "reason": "Open and confirm",
        }]

        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()) as sleep:
            result = asyncio.run(replay.replay_steps(steps))

        self.assertTrue(result["ok"])
        self.assertEqual(executor.execute.await_count, 2)
        self.assertEqual(
            sleep.await_args_list,
            [unittest.mock.call(0.25), unittest.mock.call(0.25)],
        )

    def test_retries_verification_with_fresh_screenshot_after_five_seconds(self):
        executor = SimpleNamespace(execute=AsyncMock(return_value={
            "success": True,
            "action_type": "click",
            "detail": "Click test button",
        }))
        capture_screenshot = AsyncMock(side_effect=["shot-1", "shot-2", "shot-3"])
        notify = AsyncMock()
        replay = ReplayEngine(
            client=object(),
            model="test-model",
            cost_input_per_m=0,
            cost_output_per_m=0,
            executor=executor,
            notify_fn=notify,
            is_cancelled_fn=lambda: False,
            capture_screenshot=capture_screenshot,
        )
        replay.verify_step_with_ai = AsyncMock(side_effect=[
            {"success": False, "input_tokens": 1, "output_tokens": 1, "cached_input_tokens": 1, "cost_usd": 0.1, "reply": "NO loading"},
            {"success": False, "input_tokens": 1, "output_tokens": 1, "cached_input_tokens": 0, "cost_usd": 0.2, "reply": "NO loading"},
            {"success": True, "input_tokens": 1, "output_tokens": 1, "cached_input_tokens": 1, "cost_usd": 0.3, "reply": "YES ready"},
        ])
        steps = [{
            "replay_index": 1,
            "action_type": "click",
            "action_raw": {"type": "click", "x": 10, "y": 20},
            "reason": "Open the page",
        }]

        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()) as sleep:
            result = asyncio.run(replay.replay_steps(steps))

        self.assertTrue(result["ok"])
        self.assertEqual(result["total_input_tokens"], 3)
        self.assertEqual(result["total_output_tokens"], 3)
        self.assertAlmostEqual(result["total_cost_usd"], 0.6)
        self.assertEqual(sleep.await_args_list, [unittest.mock.call(5.0)] * 3)
        self.assertEqual(capture_screenshot.await_count, 3)
        self.assertEqual(
            [call.args[0] for call in replay.verify_step_with_ai.await_args_list],
            ["shot-1", "shot-2", "shot-3"],
        )
        usage_updates = [
            call.args[1]["current_cost_usd"]
            for call in notify.await_args_list
            if call.args[0] == "usage_update"
        ]
        for actual, expected in zip(usage_updates, [0.1, 0.3, 0.6], strict=True):
            self.assertAlmostEqual(actual, expected)
        token_updates = [
            (call.args[1]["input_tokens"], call.args[1]["output_tokens"])
            for call in notify.await_args_list
            if call.args[0] == "usage_update"
        ]
        self.assertEqual(token_updates, [(1, 1), (2, 2), (3, 3)])
        self.assertEqual([
            call.args[1]["cached_input_tokens"] for call in notify.await_args_list
            if call.args[0] == "usage_update"
        ], [1, 1, 2])
        self.assertEqual(result["total_cached_input_tokens"], 2)
        cost_messages = [
            message
            for call in notify.await_args_list
            if call.args[0] == "ai_message"
            for message in call.args[1]["messages"]
            if "Verification attempt" in message and "cost" in message
        ]
        self.assertEqual(len(cost_messages), 3)
        self.assertIn("attempt 1/3", cost_messages[0])
        self.assertIn("attempt 2/3", cost_messages[1])
        self.assertIn("attempt 3/3", cost_messages[2])

    def test_uses_custom_attempts_and_delay(self):
        executor = SimpleNamespace(execute=AsyncMock(return_value={
            "success": True,
            "action_type": "click",
            "detail": "Click test button",
        }))
        capture_screenshot = AsyncMock(side_effect=["shot-1", "shot-2", "shot-3"])
        replay = ReplayEngine(
            client=object(),
            model="test-model",
            cost_input_per_m=0,
            cost_output_per_m=0,
            executor=executor,
            notify_fn=AsyncMock(),
            is_cancelled_fn=lambda: False,
            capture_screenshot=capture_screenshot,
            verification_attempts=2,
            verification_delay_seconds=0.25,
        )
        replay.verify_step_with_ai = AsyncMock(side_effect=[
            {"success": False, "input_tokens": 1, "output_tokens": 1, "cost_usd": 0, "reply": "NO loading"},
            {"success": False, "input_tokens": 1, "output_tokens": 1, "cost_usd": 0, "reply": "NO still loading"},
        ])
        steps = [{
            "replay_index": 1,
            "action_type": "click",
            "action_raw": {"type": "click", "x": 10, "y": 20},
            "reason": "Open the page",
        }]

        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()) as sleep:
            result = asyncio.run(replay.replay_steps(steps))

        self.assertFalse(result["ok"])
        self.assertEqual(result["failed_at"], 0)
        self.assertEqual(result["screenshot_b64"], "shot-2")
        self.assertEqual(sleep.await_args_list, [unittest.mock.call(0.25)] * 2)
        self.assertEqual(capture_screenshot.await_count, 2)
        self.assertEqual(replay.verify_step_with_ai.await_count, 2)


if __name__ == "__main__":
    unittest.main()
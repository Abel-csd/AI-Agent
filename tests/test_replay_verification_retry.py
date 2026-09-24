import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.agent.replay import ReplayEngine


class ReplayVerificationRetryTests(unittest.TestCase):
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
        replay = ReplayEngine(
            client=object(),
            model="test-model",
            cost_input_per_m=0,
            cost_output_per_m=0,
            executor=executor,
            notify_fn=AsyncMock(),
            is_cancelled_fn=lambda: False,
            capture_screenshot=capture_screenshot,
        )
        replay.verify_step_with_ai = AsyncMock(side_effect=[
            {"success": False, "input_tokens": 1, "output_tokens": 1, "cost_usd": 0, "reply": "NO loading"},
            {"success": False, "input_tokens": 1, "output_tokens": 1, "cost_usd": 0, "reply": "NO loading"},
            {"success": True, "input_tokens": 1, "output_tokens": 1, "cost_usd": 0, "reply": "YES ready"},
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
        self.assertEqual(sleep.await_args_list, [unittest.mock.call(5.0)] * 3)
        self.assertEqual(capture_screenshot.await_count, 3)
        self.assertEqual(
            [call.args[0] for call in replay.verify_step_with_ai.await_args_list],
            ["shot-1", "shot-2", "shot-3"],
        )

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
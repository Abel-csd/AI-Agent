import asyncio
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.agent.replay import ReplayEngine, _is_wait_step


def action_step(kind="click", **metadata):
    return {"action_type": kind, "action_raw": {"type": kind}, **metadata}


class ReplayWaitLookaheadTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.cancelled = False

        async def execute(action):
            self.events.append(("execute", action.type))
            return {"success": True, "action_type": action.type, "detail": action.type}

        async def capture(*args):
            self.events.append(("capture",))
            return "fresh-screen"

        async def verify(*args, **kwargs):
            self.events.append(("verify",))
            return self.verdict(True)

        self.executor = SimpleNamespace(execute=AsyncMock(side_effect=execute))
        self.capture = AsyncMock(side_effect=capture)
        self.notify = AsyncMock()
        self.replay = ReplayEngine(
            client=object(), model="test", cost_input_per_m=0, cost_output_per_m=0,
            executor=self.executor, notify_fn=self.notify,
            is_cancelled_fn=lambda: self.cancelled, capture_screenshot=self.capture,
            verification_attempts=2, verification_delay_seconds=2,
        )
        self.replay.verify_step_with_ai = AsyncMock(side_effect=verify)

    @staticmethod
    def verdict(success):
        return {"success": success, "input_tokens": 1, "output_tokens": 1,
                "cost_usd": 0.1, "reply": "YES ready" if success else "NO loading"}

    def run_steps(self, steps, *, cancel_during_wait=False):
        async def sleep(seconds):
            self.events.append(("sleep", seconds))
            if cancel_during_wait and seconds == 5:
                self.cancelled = True

        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock(side_effect=sleep)):
            return asyncio.run(self.replay.replay_steps(steps))

    def test_wait_only_detection_uses_actual_actions_not_labels(self):
        self.assertTrue(_is_wait_step(action_step("wait")))
        self.assertTrue(_is_wait_step({"action_raw": {"type": "batch", "actions": [{"type": "wait"}]}}))
        self.assertTrue(_is_wait_step({"action_raw": {"type": "batch", "actions": [{"type": "wait"}] * 2}}))
        for step in (
            {}, {"action_type": "wait"},
            {"action_type": "wait", "action_raw": {"type": "click"}},
            {"action_type": "verify", "action_raw": {"type": "wait"}},
            {"action_raw": {"type": "batch", "actions": []}},
            {"action_raw": {"type": "batch", "actions": [{"type": "wait"}, {"type": "click"}]}},
        ):
            with self.subTest(step=step):
                self.assertFalse(_is_wait_step(step))

    def test_wait_is_absorbed_before_fresh_screenshot_and_never_dispatched(self):
        steps = [action_step(), action_step("wait"), action_step("keypress")]
        original = copy.deepcopy(steps)
        result = self.run_steps(steps)
        self.assertTrue(result["ok"])
        self.assertEqual(self.events, [
            ("execute", "click"), ("sleep", 2), ("sleep", 5), ("capture",), ("verify",),
            ("execute", "keypress"), ("sleep", 2), ("capture",), ("verify",),
        ])
        self.assertEqual(result["completed_steps"], steps)
        self.assertEqual(steps, original, "lookahead must not rewrite cached records")
        log = result["replay_recording"]["execution_log"]
        self.assertEqual(len(log), 2)
        self.assertEqual(log[0]["absorbed_wait"]["execution_status"], "succeeded")
        self.assertEqual(log[0]["absorbed_wait"]["replay_index"], 2)
        self.assertEqual(len(log[0]["actions"]), 1, "do not invent a remote wait receipt")
        messages = [message for call in self.notify.await_args_list
                    if call.args[0] == "ai_message" for message in call.args[1]["messages"]]
        self.assertTrue(any("next step 2 is wait" in message for message in messages))

    def test_normalized_wait_preserves_readiness_condition_in_combined_verification(self):
        steps = [action_step(expected_outcome="Solution opens"), {
            "replay_index": 2, "action_type": "batch",
            "action_raw": {"type": "batch", "actions": [{"type": "wait"}]},
            "expected_outcome": "Source editor is ready",
            "observed_outcome": "HISTORICAL READY",
        }]
        result = self.run_steps(steps)
        self.assertTrue(result["ok"])
        self.executor.execute.assert_awaited_once()
        self.capture.assert_awaited_once()
        self.replay.verify_step_with_ai.assert_awaited_once()
        criterion = self.replay.verify_step_with_ai.await_args.kwargs["expected_outcome"]
        self.assertIn("Solution opens", criterion)
        self.assertIn("Source editor is ready", criterion)
        self.assertNotIn("HISTORICAL", criterion)

    def test_verification_retry_does_not_repeat_extra_wait(self):
        self.replay.verify_step_with_ai.side_effect = [self.verdict(False), self.verdict(True)]
        result = self.run_steps([action_step(), action_step("wait")])
        self.assertTrue(result["ok"])
        self.assertEqual([event for event in self.events if event[0] == "sleep"],
                         [("sleep", 2), ("sleep", 5), ("sleep", 2)])
        self.executor.execute.assert_awaited_once()
        self.assertEqual(self.capture.await_count, 2)

    def test_absorbed_wait_preserves_both_original_expectations_on_retry(self):
        self.replay.verify_step_with_ai.side_effect = [self.verdict(False), self.verdict(True)]
        steps = [
            action_step(expected_outcome="Solution opens", original_expected_outcome="Solution dialog closes"),
            action_step("wait", expected_outcome="Source editor is ready",
                        original_expected_outcome="Program.cs is visible"),
        ]
        original = copy.deepcopy(steps)
        result = self.run_steps(steps)
        self.assertTrue(result["ok"])
        self.assertEqual(steps, original)
        self.assertEqual(self.replay.verify_step_with_ai.await_count, 2)
        for call in self.replay.verify_step_with_ai.await_args_list:
            self.assertIn("Solution opens", call.kwargs["expected_outcome"])
            self.assertIn("Source editor is ready", call.kwargs["expected_outcome"])
            history = call.kwargs["original_expected_outcome"]
            self.assertIn("Solution dialog closes", history)
            self.assertIn("Following wait", history)
            self.assertIn("Program.cs is visible", history)

    def test_failed_combined_condition_completes_neither_checkpoint(self):
        self.replay.verify_step_with_ai.side_effect = [self.verdict(False)] * 2
        result = self.run_steps([action_step(), action_step("wait", expected_outcome="Ready")])
        self.assertFalse(result["ok"])
        self.assertEqual(result["failed_at"], 0)
        self.assertEqual(result["completed_steps"], [])
        self.assertFalse(result["replay_recording"]["save_eligible"])
        self.executor.execute.assert_awaited_once()

    def test_cancel_during_absorbed_wait_does_not_capture_verify_or_complete(self):
        result = self.run_steps([action_step(), action_step("wait")], cancel_during_wait=True)
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["completed_steps"], [])
        self.assertFalse(result["replay_recording"]["save_eligible"])
        self.capture.assert_not_awaited()
        self.replay.verify_step_with_ai.assert_not_awaited()
        self.executor.execute.assert_awaited_once()

    def test_last_step_and_non_wait_successor_have_no_extra_delay(self):
        self.assertTrue(self.run_steps([action_step(), action_step("keypress")])["ok"])
        self.assertNotIn(("sleep", 5), self.events)

    def test_mixed_batch_is_not_absorbed(self):
        result = self.run_steps([action_step(), {
            "action_type": "batch", "action_raw": {"type": "batch", "actions": [
                {"type": "wait"}, {"type": "keypress", "keys": ["enter"]},
            ]},
        }])
        self.assertTrue(result["ok"])
        self.assertEqual([event for event in self.events if event[0] == "execute"],
                         [("execute", "click"), ("execute", "wait"), ("execute", "keypress")])
        self.assertNotIn(("sleep", 5), self.events)

    def test_executor_failure_does_not_absorb_next_wait(self):
        self.executor.execute.side_effect = None
        self.executor.execute.return_value = {"success": False, "action_type": "click", "detail": "Failed"}
        result = self.run_steps([action_step(), action_step("wait")])
        self.assertFalse(result["ok"])
        self.assertNotIn(("sleep", 5), self.events)
        self.assertNotIn("absorbed_wait", result["replay_recording"]["execution_log"][0])
        self.replay.verify_step_with_ai.assert_not_awaited()

    def test_failure_after_absorbed_wait_keeps_original_resume_index(self):
        self.replay.verify_step_with_ai.side_effect = [self.verdict(True), self.verdict(False), self.verdict(False)]
        steps = [action_step(), action_step("wait"), action_step("keypress")]
        result = self.run_steps(steps)
        self.assertFalse(result["ok"])
        self.assertEqual(result["failed_at"], 2)
        self.assertEqual(result["completed_steps"], steps[:2])


if __name__ == "__main__":
    unittest.main()
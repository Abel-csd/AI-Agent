import unittest
from copy import deepcopy

from backend.agent.task_memory import coalesce_replay_steps, count_execution_steps


class ExecutionStepCountTests(unittest.TestCase):
    def test_counts_match_saved_checkpoints_without_mutating_records(self):
        steps = [
            {"action_type": "screenshot", "action_raw": {"type": "screenshot"}},
            {"action_type": "click", "action_raw": {"type": "click", "x": 1, "y": 2}},
            {"action_type": "batch", "action_raw": {"type": "batch", "actions": [
                {"type": "screenshot"}, {"type": "keypress", "keys": ["ENTER"]},
                {"type": "wait"},
            ]}},
            {"action_type": "batch", "action_raw": {"type": "batch", "actions": [
                {"type": "screenshot"},
            ]}},
            {"action_type": "batch", "action_raw": {"type": "batch", "actions": []}},
            {"action_type": "wait", "action_raw": {"type": "wait"}},
            {"action_type": "verify", "action_raw": {}, "action_detail": "Final verdict"},
            {"action_type": "click", "action_raw": {}},
        ]
        original = deepcopy(steps)
        self.assertEqual(count_execution_steps(steps), 3)
        saved = coalesce_replay_steps(steps)
        self.assertEqual(count_execution_steps(steps), len(saved))
        self.assertEqual(count_execution_steps(saved), 3)
        self.assertEqual(steps, original)

    def test_empty_and_screenshot_only_runs_count_zero(self):
        for steps in ([], [{"action_type": "screenshot", "action_raw": {"type": "screenshot"}}],
                      [{"action_type": "verify", "action_raw": {}}]):
            with self.subTest(steps=steps):
                self.assertEqual(count_execution_steps(steps), 0)


if __name__ == "__main__":
    unittest.main()

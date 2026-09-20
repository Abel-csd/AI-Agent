import unittest
from unittest.mock import patch

from backend.agent.task_memory import coalesce_replay_steps, save_replay_task


def replay_step(step_index, reason, action_raw, action_type="wait"):
    return {
        "step_index": step_index,
        "action_type": action_type,
        "action_detail": "original detail",
        "action_raw": action_raw,
        "reason": reason,
    }


class TaskMemoryGroupingTests(unittest.TestCase):
    def test_consecutive_records_for_one_test_step_become_one_batch(self):
        steps = [
            replay_step(2, "Enable scrollbar", {
                "type": "batch",
                "actions": [{"type": "click", "x": 301, "y": 19}, {"type": "wait"}],
            }),
            replay_step(2, "Enable scrollbar", {
                "type": "batch",
                "actions": [{"type": "click", "x": 352, "y": 645}, {"type": "wait"}],
            }),
            replay_step(2, "Enable scrollbar", {
                "type": "batch",
                "actions": [
                    {"type": "click", "x": 144, "y": 136},
                    {"type": "type", "text": "horizontal scrollbar"},
                    {"type": "wait"},
                ],
            }),
        ]

        grouped = coalesce_replay_steps(steps)

        self.assertEqual(len(grouped), 1)
        self.assertEqual(
            [action["type"] for action in grouped[0]["action_raw"]["actions"]],
            ["click", "wait", "click", "wait", "click", "type", "wait"],
        )

    def test_different_test_steps_remain_separate(self):
        grouped = coalesce_replay_steps([
            replay_step(1, "Launch", {"type": "keypress", "keys": ["WIN"]}, "keypress"),
            replay_step(2, "Enable", {"type": "click", "x": 10, "y": 20}, "click"),
        ])

        self.assertEqual([step["replay_index"] for step in grouped], [1, 2])
        self.assertEqual([step["test_step_indices"] for step in grouped], [[1], [2]])

    def test_single_actions_and_batches_preserve_order(self):
        grouped = coalesce_replay_steps([
            replay_step(1, "Launch", {"type": "keypress", "keys": ["WIN"]}, "keypress"),
            replay_step(1, "Launch", {
                "type": "batch",
                "actions": [{"type": "type", "text": "Visual Studio"}, {"type": "wait"}],
            }),
        ])

        self.assertEqual(
            [action["type"] for action in grouped[0]["action_raw"]["actions"]],
            ["keypress", "type", "wait"],
        )

    def test_infers_test_steps_until_the_next_replay_action(self):
        optimized = """1. Launch.
2. Enable scrollbar.
3. Verify default.
4. Open a file.
5. Verify file opened.
6. Verify scrollbar visible.
7. Open options.
"""
        grouped = coalesce_replay_steps([
            replay_step(1, "Launch", {"type": "keypress", "keys": ["WIN"]}, "keypress"),
            replay_step(2, "Enable", {"type": "click", "x": 10, "y": 20}, "click"),
            replay_step(4, "Open", {"type": "click", "x": 30, "y": 40}, "click"),
            replay_step(7, "Options", {"type": "click", "x": 50, "y": 60}, "click"),
        ], optimized)

        self.assertEqual(
            [step["test_step_indices"] for step in grouped],
            [[1], [2, 3], [4, 5, 6], [7]],
        )
        self.assertEqual(
            grouped[1]["reason"],
            ["Enable scrollbar.", "Verify default."],
        )

    @patch("backend.agent.task_memory._save_memory")
    @patch("backend.agent.task_memory._load_memory", return_value=[])
    def test_save_writes_new_replay_schema(self, _load_memory, save_memory):
        optimized = """1. Launch.
2. Enable scrollbar.
3. Verify default.
"""
        record = save_replay_task(
            "test case",
            optimized,
            [
                replay_step(1, "Launch", {"type": "keypress", "keys": ["WIN"]}, "keypress"),
                replay_step(2, "Enable", {"type": "click", "x": 10, "y": 20}, "click"),
            ],
            "shared",
        )

        self.assertNotIn("step_index", record["steps"][0])
        self.assertEqual([step["replay_index"] for step in record["steps"]], [1, 2])
        self.assertEqual(record["steps"][1]["test_step_indices"], [2, 3])
        self.assertEqual(record["steps"][1]["reason"], ["Enable scrollbar.", "Verify default."])
        save_memory.assert_called_once()


if __name__ == "__main__":
    unittest.main()
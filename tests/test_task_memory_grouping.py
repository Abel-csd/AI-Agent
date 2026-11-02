import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.agent.task_memory import (
    coalesce_replay_steps,
    find_matching_task,
    list_all_tasks,
    save_replay_task,
)


def replay_step(step_index, reason, action_raw, action_type="wait"):
    return {
        "step_index": step_index,
        "action_type": action_type,
        "action_detail": "original detail",
        "action_raw": action_raw,
        "reason": reason,
    }


class TaskMemoryGroupingTests(unittest.TestCase):
    @patch("backend.agent.task_memory._load_memory")
    def test_task_details_include_steps_only_when_requested(self, load_memory):
        load_memory.return_value = [{
            "task_id": "task-1",
            "task_description": "Open settings",
            "team_id": "shared",
            "steps": [{"replay_index": 1, "action_detail": "Click settings"}],
        }]

        self.assertNotIn("steps", list_all_tasks("shared")[0])
        self.assertEqual(
            list_all_tasks("shared", include_steps=True)[0]["steps"],
            [{"replay_index": 1, "action_detail": "Click settings"}],
        )

    def test_consecutive_records_for_one_test_step_preserve_execution_boundaries(self):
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

        self.assertEqual(len(grouped), 3)
        self.assertEqual([step["replay_index"] for step in grouped], [1, 2, 3])
        self.assertEqual([len(step["action_raw"]["actions"]) for step in grouped], [2, 2, 3])
        self.assertEqual(
            [action["type"] for step in grouped for action in step["action_raw"]["actions"]],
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
            [action["type"] for step in grouped for action in step["action_raw"]["actions"]],
            ["keypress", "type", "wait"],
        )
        self.assertEqual(len(grouped), 2)

    def test_does_not_infer_unobserved_test_step_coverage(self):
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
            [[1], [2], [4], [7]],
        )
        self.assertEqual(
            grouped[1]["reason"],
            ["Enable"],
        )

    def test_repeated_normalization_is_idempotent_with_sparse_numbering(self):
        steps = [
            replay_step(1, "Launch", {"type": "click", "x": 10, "y": 20}),
            replay_step(1, "Launch", {"type": "wait"}),
            replay_step(3, "Check", {"type": "click", "x": 30, "y": 40}),
        ]
        original = copy.deepcopy(steps)
        optimized = "1. Launch.\n3. Check.\n"

        normalized = coalesce_replay_steps(steps, optimized)

        self.assertEqual(coalesce_replay_steps(normalized, optimized), normalized)
        self.assertEqual([step["test_step_indices"] for step in normalized], [[1], [1], [3]])
        self.assertEqual(steps, original)

    def test_unknown_mappings_and_non_action_records(self):
        steps = [
            replay_step(None, "", {"type": "click", "x": 10, "y": 20}),
            replay_step(None, "", {"type": "wait"}),
            replay_step(1, "View", {"type": "screenshot"}, "screenshot"),
            replay_step(1, "Done", {}, "verify"),
        ]

        normalized = coalesce_replay_steps(steps, "1. Launch.\n2. Check.")

        self.assertEqual(len(normalized), 2)
        self.assertEqual([step["test_step_indices"] for step in normalized], [[], []])

    def test_existing_batch_is_not_split_or_assigned_additional_coverage(self):
        legacy = {
            "replay_index": 1,
            "action_type": "batch",
            "action_raw": {"type": "batch", "actions": [
                {"type": "click", "x": 10, "y": 20}, {"type": "wait"},
            ]},
            "test_step_indices": [1, 2],
            "reason": ["Launch.", "Check."],
        }

        normalized = coalesce_replay_steps([legacy], "1. Launch.\n2. Check.\n3. Exit.")

        self.assertEqual(len(normalized), 1)
        self.assertEqual(normalized[0]["action_raw"], legacy["action_raw"])
        self.assertEqual(normalized[0]["test_step_indices"], [1, 2])
        self.assertEqual(normalized[0]["reason"], ["Launch.", "Check."])

    def test_save_reload_and_cache_lookup_keep_all_execution_records(self):
        steps = [
            replay_step(1, "Launch", {"type": "click", "x": index, "y": 20}, "click")
            for index in range(14)
        ]
        optimized = "1. Launch.\n2. Check.\n3. Exit."
        candidate = coalesce_replay_steps(steps, optimized)
        with tempfile.TemporaryDirectory() as directory, patch(
            "backend.agent.task_memory.MEMORY_FILE", str(Path(directory) / "memory.json")
        ):
            saved = save_replay_task("test case", optimized, candidate, "team-a")
            stored = json.loads((Path(directory) / "memory.json").read_text(encoding="utf-8"))
            listed = list_all_tasks("team-a", include_steps=True)[0]
            cached = find_matching_task("test case", "team-a")

            self.assertEqual(len(stored[0]["steps"]), 14)
            self.assertEqual(listed["step_count"], 14)
            self.assertEqual(saved["steps"], candidate)
            self.assertEqual(stored[0]["steps"], candidate)
            self.assertEqual(listed["steps"], candidate)
            self.assertEqual(cached["steps"], candidate)
            self.assertEqual(
                [step["action_raw"]["actions"][0]["x"] for step in cached["steps"]],
                list(range(14)),
            )
            self.assertIsNone(find_matching_task("test case", "team-b"))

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
        self.assertEqual(record["steps"][1]["test_step_indices"], [2])
        self.assertEqual(record["steps"][1]["reason"], ["Enable"])
        save_memory.assert_called_once()

    def test_specific_purpose_and_evidence_survive_save_reload_and_lookup(self):
        step = replay_step(2, "Execute the positive query", {"type": "click", "x": 722, "y": 797})
        metadata = {
            "purpose": "Execute the positive query",
            "purpose_source": "model_explicit",
            "expected_outcome": "Find Results contains Hello World in Program.cs",
            "observed_outcome": "One matching line is visible in Program.cs",
            "observation_source": "model_explicit",
            "source_call_id": "call-search",
            "source_response_id": "response-9",
            "observation_response_id": "response-10",
            "test_step_description": 'Test "Find in Files" tool.',
        }
        step.update(metadata)
        optimized = '1. Open Visual Studio.\n2. Test "Find in Files" tool.'
        with tempfile.TemporaryDirectory() as directory, patch(
            "backend.agent.task_memory.MEMORY_FILE", str(Path(directory) / "memory.json")
        ):
            candidate = coalesce_replay_steps([step], optimized)
            saved = save_replay_task("Test search", optimized, candidate, "shared")
            listed = list_all_tasks("shared", include_steps=True)[0]
            cached = find_matching_task("Test search", "shared")
            stored_metadata = {
                **metadata,
                "expected_outcome": metadata["observed_outcome"],
                "original_expected_outcome": metadata["expected_outcome"],
                "expected_outcome_source": "original_observation",
                "expected_outcome_basis": "original_observation",
            }
            expected_steps = [{**candidate[0], **stored_metadata}]
            self.assertEqual(candidate[0]["expected_outcome"], metadata["expected_outcome"])
            for record in (saved, listed, cached):
                self.assertEqual(record["steps"], expected_steps)
                self.assertEqual(record["steps"][0]["reason"], ["Execute the positive query"])
                for key, value in stored_metadata.items():
                    self.assertEqual(record["steps"][0][key], value)

    def test_legacy_records_do_not_gain_invented_expectations(self):
        normalized = coalesce_replay_steps([
            replay_step(2, 'Test "Find in Files" tool.', {"type": "wait"}),
        ], '1. Launch.\n2. Test "Find in Files" tool.')

        self.assertNotIn("expected_outcome", normalized[0])
        self.assertNotIn("purpose", normalized[0])
        self.assertNotIn("observed_outcome", normalized[0])


if __name__ == "__main__":
    unittest.main()
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.agent import task_memory
from backend.agent.case_expectations import promote_observation_expectations
from backend.models.schemas import ExecutionStepUpdateRequest


class CaseExpectationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.memory_file = Path(directory.name) / "memory.json"
        self.backup_file = Path(directory.name) / "backup.json"
        patcher = patch.object(task_memory, "MEMORY_FILE", str(self.memory_file))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.step = {
            "action_type": "click", "action_raw": {"type": "click", "x": 664, "y": 191},
            "purpose": "Initialize the WSL launch profile.", "reason": ["Select WSL"],
            "action_detail": "Click WSL", "test_step_description": "Select WSL",
            "test_step_indices": [9], "source_call_id": "call-a",
            "expected_outcome": "WSL is selected and configuration warm-up begins.",
            "expected_outcome_source": "model_explicit",
            "observed_outcome": "WSL is selected in the launch toolbar.",
            "observation_source": "model_explicit", "observation_response_id": "response-a",
        }

    def test_new_save_promotes_observation_and_preserves_archive_through_cache_and_resave(self):
        original = copy.deepcopy(self.step)
        saved = task_memory.save_replay_task("Select WSL", "1. Select WSL", [self.step], "team-a")
        step = saved["steps"][0]
        self.assertEqual(step["expected_outcome"], original["observed_outcome"])
        self.assertEqual(step["original_expected_outcome"], original["expected_outcome"])
        self.assertEqual(step["original_expected_outcome_source"], "model_explicit")
        self.assertEqual(step["observed_outcome"], original["observed_outcome"])
        self.assertEqual(self.step, original)
        cached = task_memory.find_matching_task("Select WSL", "team-a")
        self.assertEqual(cached["steps"], saved["steps"])
        resaved = task_memory.save_replay_task("Select WSL", "1. Select WSL", cached["steps"], "team-a")
        self.assertEqual(resaved["steps"], saved["steps"])

    def test_missing_or_blank_observation_keeps_existing_expected(self):
        for observation in (None, "", "  \n "):
            with self.subTest(observation=observation):
                step = copy.deepcopy(self.step)
                step["observed_outcome"] = observation
                self.assertEqual(promote_observation_expectations([step]), 0)
                self.assertEqual(step["expected_outcome"], self.step["expected_outcome"])
                self.assertNotIn("original_expected_outcome", step)
        step = copy.deepcopy(self.step)
        del step["observed_outcome"]
        self.assertEqual(promote_observation_expectations([step]), 0)

    def test_observation_without_original_expected_keeps_an_empty_archive_on_resave(self):
        step = copy.deepcopy(self.step)
        del step["expected_outcome"]
        self.assertEqual(promote_observation_expectations([step]), 1)
        self.assertEqual(step["original_expected_outcome"], "")
        normalized = task_memory.coalesce_replay_steps([step])[0]
        normalized["expected_outcome"] = ""
        self.assertEqual(promote_observation_expectations([normalized]), 0)
        self.assertEqual(normalized["expected_outcome"], "")
        self.assertEqual(normalized["original_expected_outcome"], "")

    def test_promotion_includes_recovery_steps_and_does_not_reapply_after_manual_edit(self):
        step = copy.deepcopy(self.step)
        step["recovery_steps"] = [copy.deepcopy(self.step)]
        self.assertEqual(promote_observation_expectations([step]), 2)
        step["expected_outcome"] = "Manually changed criterion"
        self.assertEqual(promote_observation_expectations([step]), 0)
        self.assertEqual(step["expected_outcome"], "Manually changed criterion")
        normalized = task_memory.coalesce_replay_steps([step])[0]
        self.assertEqual(normalized["expected_outcome"], "Manually changed criterion")
        self.assertEqual(normalized["original_expected_outcome"], self.step["expected_outcome"])
        self.assertEqual(normalized["recovery_steps"], step["recovery_steps"])

    def test_existing_memory_migration_is_backed_up_and_idempotent(self):
        records = [{"task_id": "task-a", "team_id": "team-a", "created_at": "original",
                    "updated_at": "original", "success_count": 7, "steps": [copy.deepcopy(self.step)]},
                   {"task_id": "empty", "steps": []}]
        task_memory._save_memory(records)
        before = self.memory_file.read_bytes()
        stats = task_memory.migrate_observation_expectations(str(self.backup_file))
        self.assertEqual(stats, {"updated_cases": 1, "updated_steps": 1})
        self.assertEqual(self.backup_file.read_bytes(), before)
        migrated = task_memory._load_memory()
        self.assertEqual(migrated[0]["steps"][0]["expected_outcome"], self.step["observed_outcome"])
        self.assertEqual(migrated[0]["steps"][0]["original_expected_outcome"], self.step["expected_outcome"])
        for field in ("created_at", "updated_at", "success_count", "task_id", "team_id"):
            self.assertEqual(migrated[0][field], records[0][field])
        self.assertEqual(migrated[1], records[1])
        after = self.memory_file.read_bytes()
        self.assertEqual(task_memory.migrate_observation_expectations(str(self.backup_file)),
                         {"updated_cases": 0, "updated_steps": 0})
        self.assertEqual(self.memory_file.read_bytes(), after)
        self.assertEqual(self.backup_file.read_bytes(), before)

    def test_manual_expected_edit_preserves_archive_and_survives_resave(self):
        saved = task_memory.save_replay_task("Select WSL", "1. Select WSL", [self.step], "team-a")
        step = saved["steps"][0]
        fields = ("purpose", "reason", "action_detail", "action_raw", "expected_outcome",
                  "observed_outcome", "test_step_description", "test_step_indices")
        payload = ExecutionStepUpdateRequest(**{
            "revision": task_memory.task_revision(saved), **{key: step[key] for key in fields},
            "expected_outcome": "Custom criterion",
        })
        edited = task_memory.update_execution_step(saved["task_id"], "team-a", 0, payload)["task"]
        resaved = task_memory.save_replay_task("Select WSL", "1. Select WSL", edited["steps"], "team-a")
        self.assertEqual(resaved["steps"][0]["expected_outcome"], "Custom criterion")
        self.assertEqual(resaved["steps"][0]["original_expected_outcome"], self.step["expected_outcome"])

    def test_concurrent_file_change_aborts_migration_and_cleans_temporary_file(self):
        task_memory._save_memory([{"steps": [self.step]}])
        original = self.memory_file.read_bytes()
        concurrent = b'[{"steps": [], "external": true}]'
        original_dump = task_memory.json.dump

        def write_and_change(*args, **kwargs):
            original_dump(*args, **kwargs)
            self.memory_file.write_bytes(concurrent)

        with patch.object(task_memory.json, "dump", side_effect=write_and_change):
            with self.assertRaisesRegex(ValueError, "changed during migration"):
                task_memory.migrate_observation_expectations(str(self.backup_file))
        self.assertEqual(self.memory_file.read_bytes(), concurrent)
        self.assertEqual(self.backup_file.read_bytes(), original)
        self.assertEqual({path.name for path in self.memory_file.parent.iterdir()}, {"memory.json", "backup.json"})

    def test_corrupt_memory_and_existing_backup_are_not_overwritten(self):
        self.memory_file.write_text("not json", encoding="utf-8")
        with self.assertRaises(ValueError):
            task_memory.migrate_observation_expectations(str(self.backup_file))
        self.assertEqual(self.memory_file.read_text(encoding="utf-8"), "not json")
        self.assertFalse(self.backup_file.exists())
        task_memory._save_memory([{"steps": [self.step]}])
        before = self.memory_file.read_bytes()
        self.backup_file.write_text("existing backup", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            task_memory.migrate_observation_expectations(str(self.backup_file))
        self.assertEqual(self.memory_file.read_bytes(), before)
        self.assertEqual(self.backup_file.read_text(encoding="utf-8"), "existing backup")


if __name__ == "__main__":
    unittest.main()

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.agent.report_store import delete_report, get_report, list_reports, save_report


class ReportStoreTests(unittest.TestCase):
    def test_execution_types_survive_persistence_and_summary_projection(self):
        with tempfile.TemporaryDirectory() as directory, patch(
            "backend.agent.report_store.REPORTS_FILE", str(Path(directory) / "reports.json")
        ):
            for execution_type in ("full_ai", "cost_saving", "cost_saving_ai"):
                with self.subTest(execution_type=execution_type):
                    report = save_report(
                        task_description="Case", team_id="team", success=False,
                        message="Task cancelled", total_steps=0, total_cost_usd=0,
                        duration_seconds=1, mode="gpt54", status="cancelled",
                        execution_type=execution_type,
                        logs=[{"message": "Status: replaying"}],
                    )
                    self.assertEqual(get_report(report["report_id"])["execution_type"], execution_type)
                    summary = list_reports()[0]
                    self.assertEqual(summary["execution_type"], execution_type)
                    self.assertNotIn("logs", summary)
                    self.assertNotIn("cost_details", summary)
                    self.assertNotIn("replay_recording", summary)

    @patch("backend.agent.report_store._load_legacy_reports")
    def test_legacy_reports_are_classified_without_modifying_history(self, load_reports):
        cases = (
            ([], "unknown"),
            ([{"message": "Status: checking_cache"}], "full_ai"),
            ([{"message": "Status: replaying"}, {"level": "ai", "message": "Verification YES"}],
             "cost_saving"),
            ([{"message": "Status: replaying"}, {"message": "Cache replay failed at step 1"}],
             "cost_saving"),
            ([{"status": "replaying", "message": "📡 Replaying cached actions..."}], "cost_saving"),
            ([{"status": "replaying", "message": "📡 Replaying cached actions..."},
              {"message": "Sending test case to AI for analysis and optimisation..."}], "cost_saving_ai"),
            ([{"message": "Status: replaying"},
              {"message": "AI: Sending test case to AI for analysis and optimisation..."}],
             "cost_saving_ai"),
        )
        for logs, expected in cases:
            with (
                self.subTest(expected=expected, logs=logs),
                tempfile.TemporaryDirectory() as directory,
                patch("backend.agent.report_store.REPORTS_FILE", str(Path(directory) / "reports.json")),
            ):
                original = {"report_id": "1" * 32, "logs": logs}
                load_reports.return_value = [original]
                self.assertEqual(list_reports()[0]["execution_type"], expected)
                self.assertEqual(get_report("1" * 32)["execution_type"], expected)
                self.assertNotIn("execution_type", original)
        self.assertIsNone(get_report("missing"))

    def test_delete_report_removes_only_matching_report(self):
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "reports.json"
            legacy.write_text(json.dumps([
                {"report_id": "1" * 32, "task_description": "Keep me"},
                {"report_id": "2" * 32, "task_description": "Delete me"},
            ]), encoding="utf-8")
            backup = legacy.read_bytes()
            with patch("backend.agent.report_store.REPORTS_FILE", str(legacy)):
                self.assertTrue(delete_report("2" * 32))
                self.assertEqual([r["report_id"] for r in list_reports()], ["1" * 32])
            self.assertEqual(legacy.read_bytes(), backup)

    def test_delete_report_returns_false_without_writing_for_unknown_id(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("backend.agent.report_store.REPORTS_FILE", str(Path(directory) / "reports.json")),
            patch("backend.agent.report_store._atomic_write") as write,
        ):
            self.assertFalse(delete_report("f" * 32))
            write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
import unittest
from unittest.mock import patch

from backend.agent.report_store import delete_report


class ReportStoreTests(unittest.TestCase):
    @patch("backend.agent.report_store._save_reports")
    @patch("backend.agent.report_store._load_reports")
    def test_delete_report_removes_only_matching_report(self, load_reports, save_reports):
        load_reports.return_value = [
            {"report_id": "first", "task_description": "Keep me"},
            {"report_id": "second", "task_description": "Delete me"},
        ]

        deleted = delete_report("second")

        self.assertTrue(deleted)
        save_reports.assert_called_once_with([
            {"report_id": "first", "task_description": "Keep me"},
        ])

    @patch("backend.agent.report_store._save_reports")
    @patch("backend.agent.report_store._load_reports", return_value=[{"report_id": "first"}])
    def test_delete_report_returns_false_without_writing_for_unknown_id(
        self, _load_reports, save_reports
    ):
        self.assertFalse(delete_report("missing"))
        save_reports.assert_not_called()


if __name__ == "__main__":
    unittest.main()
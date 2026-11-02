import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.agent.report_store import (
    delete_report, get_report, get_report_image, list_reports, migrate_legacy_reports, save_report,
)
from backend.app import app


IMAGE = "data:image/png;base64,aGVsbG8="


class IndependentReportStorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.legacy = Path(self.directory.name) / "reports.json"
        self.root = self.legacy.with_suffix("")
        self.patch = patch("backend.agent.report_store.REPORTS_FILE", str(self.legacy))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def save(self, **kwargs):
        return save_report(**{
            "task_description": "Case", "team_id": "team", "success": False,
            "message": "Task cancelled", "total_steps": 0, "total_cost_usd": 0,
            "duration_seconds": 1, "mode": "gpt54", "status": "cancelled", **kwargs,
        })

    def test_images_are_separate_deduplicated_and_do_not_mutate_input(self):
        logs = [{"image_url": IMAGE, "message": "Image sent to AI"}, {"image_url": IMAGE}]
        report = self.save(logs=logs, replay_recording={"save_eligible": True})
        image_url = report["logs"][0]["image_url"]
        self.assertTrue(image_url.startswith(f"/api/reports/{report['report_id']}/images/"))
        self.assertEqual(logs[0]["image_url"], IMAGE)
        self.assertEqual(report["logs"][1]["image_url"], image_url)
        path, mime = get_report_image(report["report_id"], image_url.rsplit("/", 1)[1])
        self.assertEqual(path.read_bytes(), b"hello")
        self.assertEqual(mime, "image/png")
        self.assertEqual(len(list((self.root / report["report_id"] / "images").iterdir())), 1)
        self.assertEqual(get_report(report["report_id"]), report)
        self.assertNotIn("data:image", (self.root / report["report_id"] / "report.json").read_text(encoding="utf-8"))

    def test_new_reports_preserve_nested_observations_without_changing_source_or_history(self):
        raw_message = 'AI: OBSERVED_OUTCOME: page loaded; {"observed_outcome": "raw text"}'
        observations = {
            "observed_outcome": "Page loaded",
            "observation_source": "live_ai",
            "observation_response_id": "response-123",
        }
        fields = {
            "Expected": "Expected remains",
            "expected": "Expected remains lowercase",
            "original_expected": "Original remains",
            "response_id": "response-123",
            "step_id": "step-123",
        }
        logs = [{
            "message": raw_message, "image_url": IMAGE, **observations, **fields,
            "history": [{"details": {**observations, **fields}}, [{**observations, "keep": True}]],
        }]
        recording = {
            **observations, "save_eligible": True, "case_id": "case-123",
            "steps": [{**observations, **fields, "actions": [[{**observations, "action": "click"}]]}],
        }
        costs = {"tokens": 100, "metadata": {**observations, "currency": "USD"}}
        source = deepcopy((logs, recording, costs))
        expected_logs = deepcopy(logs)
        expected_recording = deepcopy(recording)

        report = self.save(
            logs=logs, replay_recording=recording, cost_details=costs,
            test_case_id="case-123", message=raw_message,
        )
        expected_logs[0]["image_url"] = report["logs"][0]["image_url"]
        self.assertEqual(report["logs"], expected_logs)
        self.assertEqual(report["replay_recording"], expected_recording)
        self.assertEqual(report["cost_details"], costs)
        self.assertEqual(report["message"], raw_message)
        self.assertEqual(report["test_case_id"], "case-123")
        self.assertEqual((logs, recording, costs), source)
        self.assertEqual(get_report(report["report_id"]), report)
        document = self.root / report["report_id"] / "report.json"
        self.assertEqual(json.loads(document.read_text(encoding="utf-8")), report)
        image_id = report["logs"][0]["image_url"].rsplit("/", 1)[1]
        self.assertEqual(get_report_image(report["report_id"], image_id)[0].read_bytes(), b"hello")

        report["replay_recording"]["steps"][0]["expected"] = "Changed returned report"
        report["logs"][0]["history"][0]["details"]["Expected"] = "Changed returned report"
        self.assertEqual((logs, recording, costs), source)
        self.assertEqual(get_report(report["report_id"])["replay_recording"], expected_recording)

    def test_migration_is_idempotent_and_preserves_backup_and_full_metadata(self):
        report_id = "1" * 32
        original = {"report_id": report_id, "logs": [{"image_url": IMAGE}, {
            "message": "FINAL_VERDICT: FAIL; OBSERVED_OUTCOME: Legacy observation",
            "type": "test_step", "step_index": 2, "original_step_indices": [1],
            "history": [{"observation_source": "legacy_ai", "Expected": "Keep expectation"}],
        }], "cost_details": {"tokens": 100}, "replay_recording": {
            "save_eligible": True, "steps": [{
                "observed_outcome": "Legacy observation",
                "observation_source": "legacy_ai",
                "observation_response_id": "legacy-response",
                "original_expected": "Keep original expectation",
            }],
        }}
        source = deepcopy(original)
        expected_log = deepcopy(original["logs"][1])
        expected_recording = deepcopy(original["replay_recording"])
        self.legacy.write_text(json.dumps([original]), encoding="utf-8")
        backup = self.legacy.read_bytes()
        with patch("backend.agent.report_store._load_legacy_reports", return_value=[original]):
            self.assertEqual(migrate_legacy_reports(), {"report_count": 1, "image_count": 1})
        self.assertEqual(original, source)
        with patch("backend.agent.report_store._load_legacy_reports", side_effect=AssertionError("No full-history reads")):
            self.assertEqual(migrate_legacy_reports()["report_count"], 1)
            self.assertEqual(list_reports()[0]["report_id"], report_id)
            migrated = get_report(report_id)
            self.assertEqual(migrated["logs"][1], expected_log)
            self.assertEqual(migrated["cost_details"], original["cost_details"])
            self.assertEqual(migrated["replay_recording"], expected_recording)
            added = self.save()
            self.assertEqual(list_reports()[0]["report_id"], added["report_id"])
            self.assertTrue(delete_report(report_id))
            self.assertIsNone(get_report(report_id))
        self.assertEqual(self.legacy.read_bytes(), backup)
        self.assertFalse((self.root / report_id).exists())
        self.assertEqual(migrate_legacy_reports()["report_count"], 1)

    def test_listing_and_detail_do_not_read_other_documents(self):
        first = self.save(logs=[{"message": "First"}])
        self.save(logs=[{"message": "Second"}])
        opened = []
        original_open = Path.open
        def track(path, *args, **kwargs):
            opened.append(path)
            return original_open(path, *args, **kwargs)
        with patch.object(Path, "open", track):
            self.assertEqual(len(list_reports()), 2)
            self.assertIsNotNone(get_report(first["report_id"]))
        self.assertEqual(opened, [self.root / first["report_id"] / "report.json"])

    def test_delete_removes_only_selected_report_and_its_images(self):
        first = self.save(logs=[{"image_url": IMAGE}])
        second = self.save(logs=[{"image_url": IMAGE}])
        image_id = second["logs"][0]["image_url"].rsplit("/", 1)[1]
        self.assertTrue(delete_report(second["report_id"]))
        self.assertEqual([r["report_id"] for r in list_reports()], [first["report_id"]])
        self.assertIsNone(get_report_image(second["report_id"], image_id))
        self.assertIsNotNone(get_report_image(first["report_id"], image_id))
        self.assertFalse((self.root / second["report_id"]).exists())
        self.assertFalse(delete_report(second["report_id"]))

    def test_concurrent_saves_do_not_lose_reports(self):
        with ThreadPoolExecutor(max_workers=4) as executor:
            reports = list(executor.map(lambda index: self.save(task_description=f"Case {index}"), range(8)))
        self.assertEqual({r["report_id"] for r in list_reports()}, {r["report_id"] for r in reports})
        self.assertEqual(len(list_reports()), 8)

    def test_invalid_paths_and_unknown_ids_are_not_accessible(self):
        self.assertIsNone(get_report("../reports"))
        self.assertFalse(delete_report("../reports"))
        self.assertIsNone(get_report_image("1" * 32, "../report.json"))
        self.assertIsNone(get_report_image("../reports", "f" * 64 + ".png"))
        self.assertFalse(delete_report("f" * 32))

    def test_failed_migration_does_not_publish_partial_history(self):
        self.legacy.write_text(json.dumps([{"report_id": "1" * 32, "logs": []}]), encoding="utf-8")
        backup = self.legacy.read_bytes()
        with patch("backend.agent.report_store._atomic_write", side_effect=OSError("Disk full")):
            with self.assertRaises(OSError):
                migrate_legacy_reports()
        with closing(sqlite3.connect(self.root / "index.sqlite3")) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM reports").fetchone()[0], 0)
            self.assertIsNone(connection.execute("SELECT value FROM metadata WHERE key='migration_complete'").fetchone())
        self.assertEqual(self.legacy.read_bytes(), backup)
        self.assertEqual(migrate_legacy_reports()["report_count"], 1)

    def test_changing_legacy_aborts_migration_and_can_be_retried(self):
        self.legacy.write_text(json.dumps([{"report_id": "1" * 32, "logs": []}]), encoding="utf-8")
        with patch("backend.agent.report_store._source_signature", side_effect=[(1, 1), (2, 2)]):
            with self.assertRaisesRegex(RuntimeError, "changed during migration"):
                migrate_legacy_reports()
        self.assertEqual(migrate_legacy_reports()["report_count"], 1)

    def test_image_endpoint_serves_only_images_from_an_existing_report(self):
        report = self.save(logs=[{"image_url": IMAGE}])
        other = self.save()
        url = report["logs"][0]["image_url"]
        image_id = url.rsplit("/", 1)[1]
        with TestClient(app) as client:
            response = client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"hello")
            self.assertEqual(response.headers["content-type"], "image/png")
            self.assertIn("private", response.headers["cache-control"])
            detail = client.get(f"/api/reports/{report['report_id']}").json()["report"]
            self.assertEqual(detail["logs"][0]["image_url"], url)
            self.assertEqual(client.get(f"/api/reports/{other['report_id']}/images/{image_id}").status_code, 404)
            self.assertEqual(client.get(f"/api/reports/{report['report_id']}/images/index.sqlite3").status_code, 404)
            self.assertEqual(client.delete(f"/api/reports/{report['report_id']}").status_code, 200)
            self.assertEqual(client.get(url).status_code, 404)


if __name__ == "__main__":
    unittest.main()

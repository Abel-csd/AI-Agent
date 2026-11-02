import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.agent import task_memory
from backend.api.routes import router


class TeamCaseIDEditingTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.memory_file = Path(directory) / "memory.json"
        self.enterContext(patch.object(task_memory, "MEMORY_FILE", str(self.memory_file)))
        self.enterContext(patch("backend.api.routes.team_exists", side_effect=lambda team: team in {"team-a", "team-b"}))
        app = FastAPI()
        app.include_router(router)
        self.client = self.enterContext(TestClient(app))
        self.record = task_memory.save_replay_task("Open settings", "1. Open settings", [{
            "action_raw": {"type": "click", "x": 10, "y": 20}, "purpose": "Open settings",
            "expected_outcome": "Settings visible", "source_call_id": "call-1",
        }], "team-a", "TC-OLD")
        self.url = f"/api/teams/team-a/tasks/{self.record['task_id']}"

    def edit(self, **fields):
        return self.client.patch(self.url, json={"task_description": self.record["task_description"], **fields})

    def test_edit_id_persists_without_changing_replay_record(self):
        original = copy.deepcopy(self.record)
        response = self.edit(test_case_id=" TC-NEW ")
        self.assertEqual(response.status_code, 200)
        edited = response.json()["task"]
        self.assertEqual(edited["test_case_id"], "TC-NEW")
        for field in ("task_id", "steps", "optimized_task", "team_id", "success_count", "created_at"):
            self.assertEqual(edited[field], original[field])
        self.assertEqual(task_memory._load_memory()[0], edited)
        self.assertEqual(self.client.get("/api/teams/team-a/tasks").json()["tasks"][0]["test_case_id"], "TC-NEW")
        self.assertEqual(task_memory.find_matching_task("unrelated description", "team-a", "TC-NEW")["task_id"], original["task_id"])
        self.assertIsNone(task_memory.find_matching_task("unrelated description", "team-a", "TC-OLD"))

    def test_clear_id_and_description_only_legacy_requests(self):
        response = self.edit(task_description="Renamed settings")
        self.assertEqual(response.json()["task"]["test_case_id"], "TC-OLD")
        response = self.edit(test_case_id="   ")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["task"]["test_case_id"], "")
        self.assertEqual(task_memory.list_all_tasks("team-a")[0]["test_case_id"], "")

    def test_legacy_case_can_gain_an_id(self):
        legacy = task_memory.create_manual_test_case("Legacy case", "team-a")
        self.url = f"/api/teams/team-a/tasks/{legacy['task_id']}"
        response = self.edit(task_description="Legacy case", test_case_id="TC-LEGACY")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["task"]["test_case_id"], "TC-LEGACY")
        self.assertEqual(response.json()["task"]["steps"], [])

    def test_duplicate_id_is_rejected_atomically_in_same_team(self):
        task_memory.save_replay_task("Another case", "", self.record["steps"], "team-a", "TC-TAKEN")
        before = self.memory_file.read_bytes()
        response = self.edit(task_description="Unsaved description", test_case_id=" TC-TAKEN ")
        self.assertEqual(response.status_code, 400)
        self.assertIn("same Test Case ID", response.json()["detail"])
        self.assertEqual(self.memory_file.read_bytes(), before)

    def test_same_id_in_another_team_and_case_sensitive_id_are_allowed(self):
        task_memory.save_replay_task("Another case", "", self.record["steps"], "team-b", "TC-TAKEN")
        self.assertEqual(self.edit(test_case_id="TC-TAKEN").status_code, 200)
        task_memory.save_replay_task("Different case", "", self.record["steps"], "team-a", "tc-taken")
        self.assertEqual(self.edit(test_case_id="TC-TAKEN").status_code, 200)

    def test_id_only_edit_of_cases_with_identical_descriptions_is_allowed(self):
        task_memory.save_replay_task(self.record["task_description"], "", self.record["steps"], "team-a", "TC-OTHER")
        self.assertEqual(self.edit(test_case_id="TC-NEW").status_code, 200)
        self.assertEqual(len(task_memory.list_all_tasks("team-a")), 2)

    def test_invalid_ids_and_missing_case_do_not_write(self):
        before = self.memory_file.read_bytes()
        for value in (123, ["TC-1"], "x" * 201):
            with self.subTest(value=value):
                self.assertEqual(self.edit(test_case_id=value).status_code, 422)
                self.assertEqual(self.memory_file.read_bytes(), before)
        self.assertEqual(self.client.patch("/api/teams/team-b/tasks/missing", json={
            "task_description": "Missing", "test_case_id": "TC-1",
        }).status_code, 404)
        self.assertEqual(self.memory_file.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()

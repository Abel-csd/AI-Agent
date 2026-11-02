import copy
import json
import threading
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.agent import task_memory
from backend.api.routes import router
from backend.models.schemas import ExecutionStepUpdateRequest


class ExecutionStepEditingFixture:
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.memory_file = Path(directory.name) / "memory.json"
        for name, value in (("MEMORY_FILE", str(self.memory_file)), ("DATA_DIR", directory.name)):
            patcher = patch.object(task_memory, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.record = {
            "task_id": "task-a", "team_id": "team-a", "task_description": "Open settings",
            "optimized_task": "1. Open settings", "success_count": 7, "metadata": {"keep": True},
            "created_at": "original", "updated_at": "original", "steps": [{
                "replay_index": 9, "step_index": 4, "action_type": "click",
                "action_raw": {"type": "click", "x": 10, "y": 20}, "action_detail": "Original click",
                "purpose": "Open", "reason": ["Open settings"], "expected_outcome": "Settings visible",
                "observed_outcome": "Settings opened", "test_step_description": "Open settings",
                "test_step_indices": [1], "source_call_id": "call-a", "source_response_id": "response-a",
                "observation_response_id": "response-b", "purpose_source": "model_explicit",
            }, {"action_raw": {"type": "wait", "ms": 100}, "action_type": "wait", "replay_index": 10}],
        }
        task_memory._save_memory([self.record])

    def payload(self, **changes):
        fields = ("purpose", "reason", "action_detail", "action_raw", "expected_outcome",
                  "observed_outcome", "test_step_description", "test_step_indices")
        return {"revision": task_memory.task_revision(self.record),
                **{name: copy.deepcopy(self.record["steps"][0][name]) for name in fields}, **changes}

    def edit(self, **changes):
        return task_memory.update_execution_step("task-a", "team-a", 0, ExecutionStepUpdateRequest(**self.payload(**changes)))


class ExecutionStepEditingTests(ExecutionStepEditingFixture, unittest.TestCase):
    def test_noop_does_not_write_or_change_timestamps(self):
        before = self.memory_file.read_bytes()
        with patch.object(task_memory, "_save_memory") as save:
            result = self.edit()
        save.assert_not_called()
        self.assertEqual(result, {"task": self.record, "revision": task_memory.task_revision(self.record)})
        self.assertEqual(self.memory_file.read_bytes(), before)

    def test_unchanged_legacy_wait_is_noop(self):
        for action in ({"type": "wait"}, {"type": "wait", "duration": 50}, {"type": "wait", "time": 0}):
            self.record["steps"][0]["action_raw"] = action
            task_memory._save_memory([self.record])
            with patch.object(task_memory, "_save_memory") as save:
                self.assertEqual(self.edit()["task"], self.record)
            save.assert_not_called()

    def test_edit_all_contents_preserves_identity_and_roundtrips_cache(self):
        result = self.edit(purpose="", reason=[], expected_outcome="", observed_outcome="",
                           test_step_description="", test_step_indices=[2, 5], action_detail="Custom detail",
                           action_raw={"type": "batch", "actions": [{"type": "type", "text": "new"}, {"type": "wait", "duration": 0}]})
        edited = result["task"]["steps"][0]
        self.assertEqual(edited["action_raw"]["actions"][1], {"type": "wait", "ms": 0})
        for source in ("purpose_source", "expected_outcome_source", "observation_source", "action_detail_source"):
            self.assertEqual(edited[source], "user")
        for name in ("replay_index", "step_index", "source_call_id", "source_response_id", "observation_response_id"):
            self.assertEqual(edited[name], self.record["steps"][0][name])
        for name in ("success_count", "created_at", "metadata"):
            self.assertEqual(result["task"][name], self.record[name])
        self.assertEqual(result["task"]["steps"][1], self.record["steps"][1])
        self.assertEqual(task_memory._load_memory()[0], result["task"])
        self.assertEqual(task_memory.list_all_tasks("team-a")[0]["revision"], result["revision"])
        cached = task_memory.find_matching_task("Open settings", "team-a")
        for name in ("purpose", "reason", "expected_outcome", "observed_outcome", "action_raw", "action_detail", "manual_edit_at", "action_detail_source", "expected_outcome_source", "test_step_indices"):
            self.assertEqual(cached["steps"][0][name], edited[name])
        self.assertEqual(task_memory.coalesce_replay_steps(cached["steps"], self.record["optimized_task"]), cached["steps"])

    def test_action_change_regenerates_detail(self):
        edited = self.edit(action_raw={"type": "move", "x": 30, "y": 40})["task"]["steps"][0]
        self.assertEqual(edited["action_detail"], "Move mouse to (30, 40)")
        self.assertEqual(edited["action_detail_source"], "generated")

    def test_custom_detail_persists_through_later_semantic_edit_and_save(self):
        task_memory.promote_observation_expectations(self.record["steps"])
        task_memory._save_memory([self.record])
        result = self.edit(action_detail="")
        self.record = result["task"]
        result = self.edit(expected_outcome="New criterion", observed_outcome="New history")
        cached = task_memory.find_matching_task("Open settings", "team-a")
        saved = task_memory.save_replay_task("Open settings", self.record["optimized_task"], cached["steps"], "team-a")
        step = saved["steps"][0]
        self.assertEqual(step["action_detail"], "")
        self.assertEqual(step["action_detail_source"], "user")
        for name in ("manual_edit_at", "expected_outcome", "expected_outcome_source", "observed_outcome", "observation_source"):
            self.assertEqual(step[name], result["task"]["steps"][0][name])

    def test_revision_hash_includes_unrelated_record_fields_and_is_order_independent(self):
        self.assertEqual(task_memory.task_revision(dict(reversed(list(self.record.items())))), task_memory.task_revision(self.record))
        changed = copy.deepcopy(self.record)
        changed["metadata"]["new"] = 1
        self.assertNotEqual(task_memory.task_revision(changed), task_memory.task_revision(self.record))

    def test_concurrent_updates_with_same_revision_have_one_winner(self):
        barrier = threading.Barrier(2)

        def edit(purpose):
            barrier.wait()
            try:
                self.edit(purpose=purpose)
                return "saved"
            except ValueError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertCountEqual(list(executor.map(edit, ["First", "Second"])), ["saved", "conflict"])

    def test_conflict_and_ownership(self):
        self.edit(purpose="Updated")
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.edit(purpose="Overwrite")
        payload = ExecutionStepUpdateRequest(**self.payload())
        for task_id, team_id, position in (("missing", "team-a", 0), ("task-a", "other", 0), ("task-a", "team-a", -1), ("task-a", "team-a", 2)):
            self.assertIsNone(task_memory.update_execution_step(task_id, team_id, position, payload))


class ExecutionStepEditingAPITests(ExecutionStepEditingFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.include_router(router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        patcher = patch("backend.api.routes.team_exists", side_effect=lambda team_id: team_id in {"team-a", "team-b"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.url = "/api/teams/team-a/tasks/task-a/steps/0"

    def test_api_edit_listing_conflict_and_noop(self):
        listed = self.client.get("/api/teams/team-a/tasks").json()["tasks"][0]
        self.assertEqual(listed["revision"], self.payload()["revision"])
        self.assertEqual(self.client.get("/api/tasks").json()["tasks"][0]["revision"], listed["revision"])
        response = self.client.patch(self.url, json=self.payload(purpose="Manual purpose"))
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(set(result), {"task", "revision"})
        self.assertEqual(result["revision"], task_memory.task_revision(result["task"]))
        self.assertEqual(self.client.patch(self.url, json=self.payload()).status_code, 409)
        self.record = result["task"]
        self.assertEqual(self.client.patch(self.url, json=self.payload()).json(), result)

    def test_api_missing_team_task_and_position(self):
        for url in (self.url.replace("team-a", "missing"), self.url.replace("team-a", "team-b"),
                    self.url.replace("task-a", "missing"), self.url[:-1] + "-1", self.url[:-1] + "2"):
            with self.subTest(url=url):
                self.assertEqual(self.client.patch(url, json=self.payload()).status_code, 404)

    def test_api_required_and_strict_payload_fields(self):
        for name in self.payload():
            payload = self.payload()
            del payload[name]
            with self.subTest(missing=name):
                self.assertEqual(self.client.patch(self.url, json=payload).status_code, 422)
        for changes in ({"revision": 123}, {"purpose": None}, {"reason": "reason"}, {"reason": [1]},
                        {"action_detail": 123}, {"expected_outcome": False}, {"observed_outcome": []},
                        {"test_step_description": 1}, {"test_step_indices": [True]},
                        {"test_step_indices": [1.0]}, {"test_step_indices": ["1"]},
                        {"test_step_indices": [0]}, {"test_step_indices": [-1]}, {"unknown": "field"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.client.patch(self.url, json=self.payload(**changes)).status_code, 422)
        self.assertEqual(self.client.patch(self.url, content="{").status_code, 422)

    def test_api_rejects_invalid_actions_without_writing(self):
        actions = [
            {}, {"type": "screenshot"}, {"type": "unsupported"}, {"type": []},
            {"type": "batch", "actions": []}, {"type": "batch", "actions": [{"type": "wait"}] * 101},
            {"type": "batch", "actions": [{"type": "batch", "actions": [{"type": "wait"}]}]},
            {"type": "batch", "actions": [{"type": "screenshot"}]}, {"type": "batch", "actions": [1]},
            {"type": "click", "x": 1}, {"type": "click", "x": True, "y": 2},
            {"type": "double_click", "x": "1", "y": 2}, {"type": "move", "x": 1.5, "y": 2},
            {"type": "click", "x": 1, "y": 2, "button": "extra"}, {"type": "type", "text": 42},
            {"type": "keypress", "keys": []}, {"type": "keypress", "keys": [" "]},
            {"type": "keypress", "keys": [1]}, {"type": "scroll", "x": 1, "y": 2, "scroll_y": "3"},
            {"type": "scroll", "scroll_y": 1}, {"type": "drag", "path": [{"x": 1, "y": 2}]},
            {"type": "drag", "path": [{"x": 1, "y": 2}, {"x": 1, "y": False}]},
            {"type": "drag", "start_x": 1}, {"type": "wait", "ms": -1},
            {"type": "wait", "time": True}, {"type": "wait", "duration": "100"},
            {"type": "wait", "ms": None}, {"type": "wait", "_manual": True},
        ]
        before = self.memory_file.read_bytes()
        for action in actions:
            with self.subTest(action=action):
                response = self.client.patch(self.url, json=self.payload(action_raw=action))
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.memory_file.read_bytes(), before)
        for value in (float("nan"), float("inf"), -float("inf")):
            with self.assertRaises(ValidationError):
                ExecutionStepUpdateRequest(**self.payload(action_raw={"type": "wait", "ms": value}))
            response = self.client.patch(self.url, content=json.dumps(self.payload(action_raw={"type": "wait", "ms": value})), headers={"content-type": "application/json"})
            self.assertEqual(response.status_code, 422, response.text)

    def test_api_legacy_null_action_fields_preserve_noop_and_allow_semantic_edit(self):
        for action_type in ("click", "double_click"):
            for batched in (False, True):
                with self.subTest(action_type=action_type, batched=batched):
                    action = {"type": action_type, "x": 1379, "y": 776, "keys": None}
                    raw = {"type": "batch", "actions": [action]} if batched else action
                    self.record["steps"][0]["action_raw"] = raw
                    task_memory._save_memory([self.record])
                    before = self.memory_file.read_bytes()
                    response = self.client.patch(self.url, json=self.payload())
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(self.memory_file.read_bytes(), before)
                    response = self.client.patch(self.url, json=self.payload(purpose="Edited purpose"))
                    self.assertEqual(response.status_code, 200, response.text)
                    self.record = response.json()["task"]
                    self.assertEqual(self.record["steps"][0]["action_raw"], raw)
                    self.assertEqual(self.record["steps"][0]["purpose"], "Edited purpose")
                    self.assertEqual(task_memory._load_memory()[0], self.record)

    def test_api_normalizes_only_known_inapplicable_null_action_fields(self):
        response = self.client.patch(self.url, json=self.payload(
            action_raw={"type": "click", "x": 30, "y": 40, "keys": None, "text": None}))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["task"]["steps"][0]["action_raw"],
                         {"type": "click", "x": 30, "y": 40})
        self.record = response.json()["task"]
        before = self.memory_file.read_bytes()
        for action in (
            {"type": "click", "x": 1, "y": 2, "keys": ["CTRL"]},
            {"type": "click", "x": 1, "y": 2, "unknown": None},
            {"type": "click", "x": None, "y": 2},
            {"type": "keypress", "keys": None},
        ):
            with self.subTest(action=action):
                self.assertEqual(self.client.patch(self.url, json=self.payload(action_raw=action)).status_code, 422)
        self.assertEqual(self.memory_file.read_bytes(), before)

    def test_api_supported_actions_and_legacy_wait_normalization(self):
        actions = [
            {"type": "click", "x": 1, "y": 2, "button": "right"},
            {"type": "double_click", "x": 1, "y": 2}, {"type": "move", "x": -1, "y": 2},
            {"type": "type", "text": ""}, {"type": "keypress", "keys": ["CTRL", "a"]},
            {"type": "scroll", "x": 1, "y": 2, "scroll_y": -120},
            {"type": "drag", "path": [{"x": 1, "y": 2}, {"x": 3, "y": 4}]},
            {"type": "drag", "start_x": 1, "start_y": 2, "end_x": 3, "end_y": 4},
            {"type": "wait"}, {"type": "wait", "duration": 0}, {"type": "wait", "time": 250.5},
            {"type": "wait", "ms": 0, "duration": 100},
            {"type": "batch", "actions": [{"type": "wait", "ms": 1}] * 100},
        ]
        for action in actions:
            with self.subTest(action=action):
                response = self.client.patch(self.url, json=self.payload(action_raw=action))
                self.assertEqual(response.status_code, 200, response.text)
                self.record = response.json()["task"]
                normalized = self.record["steps"][0]["action_raw"]
                if action["type"] == "wait":
                    self.assertEqual(normalized, {"type": "wait", "ms": action.get("ms", action.get("duration", action.get("time", 1000)))})
                else:
                    self.assertEqual(normalized, action)


if __name__ == "__main__":
    unittest.main()
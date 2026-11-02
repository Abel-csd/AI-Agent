import asyncio
import json
from copy import deepcopy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import app
from backend.agent.execution_context import ExecutionContext
from backend.agent.replay_progress import finalize_recovered_recording, recording_metadata
from backend.agent.report_store import get_report, list_reports
from backend.agent.task_memory import (
    create_manual_test_case,
    find_matching_task,
    list_all_tasks,
    save_replay_task,
)


class ControllerSaveCompletionTests(unittest.TestCase):
    def test_complete_recovery_can_be_confirmed_saved_and_loaded_for_replay(self):
        ctx = ExecutionContext(task="Create project", max_iterations=5, max_retries=1, mode="test")
        original_action = {"type": "click", "x": 10, "y": 20}
        recovery_action = {"type": "keypress", "keys": ["ESC"]}
        ctx.resume_failed_step = {
            "replay_index": 1, "action_type": "click", "action_raw": original_action,
            "test_step_indices": [1], "expected_outcome": "Editor ready",
        }
        ctx.replay_execution_log = [{
            "execution_status": "succeeded", "verification_status": "failed",
            "actions": [{"status": "succeeded", "action_raw": original_action}],
        }]
        ctx.successful_steps = [{
            "step_index": 1, "action_type": "keypress", "action_raw": recovery_action,
            "purpose": "Dismiss popup", "expected_outcome": "Editor ready",
        }]
        ctx.final_verdict = "PASS"
        finalize_recovered_recording(ctx)
        result = {
            "success": True, "message": "Recovered successfully",
            "from_cache": False, "steps": ctx.successful_steps,
            "replay_recording": recording_metadata(ctx.replay_execution_log),
        }
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("backend.agent.task_memory.MEMORY_FILE", str(Path(directory) / "memory.json")),
            patch("backend.api.websocket.ComputerUseAgent.run_task", return_value=result),
            patch("backend.api.websocket.save_report", return_value={}),
            TestClient(app) as client,
            client.websocket_connect("/ws") as websocket,
        ):
            websocket.send_json({"action": "run_task", "user_name": "Alice", "task": ctx.task, "target_worker_ids": ["local"]})
            messages = self.receive_finished(websocket)
            self.assertFalse(any(message["type"] == "memory_save_unavailable" for message in messages))
            prompt = next(message["data"] for message in messages if message["type"] == "save_prompt")
            self.assertEqual(prompt["step_count"], 1)
            self.assertEqual(list_all_tasks("shared"), [])
            websocket.send_json({"action": "save_completion", "completion_id": prompt["completion_id"]})
            message = websocket.receive_json()
            self.assertEqual(message["type"], "memory_saved")
            cached = find_matching_task(ctx.task)
            self.assertEqual(cached["steps"][0]["action_raw"]["actions"], [original_action, recovery_action])
            self.assertEqual(cached["steps"][0]["expected_outcome"], "Editor ready")
            self.assertEqual(len(cached["steps"][0]["recovery_steps"]), 2)

    def test_report_and_final_result_exclude_screenshots_and_verification(self):
        for success, from_cache in ((True, False), (False, False), (True, True)):
            with self.subTest(success=success, from_cache=from_cache):
                actions = [
                    {"step_index": 1, "action_type": "click",
                     "action_raw": {"type": "click", "x": 1, "y": 2}},
                    {"step_index": 1, "action_type": "batch", "action_raw": {
                        "type": "batch", "actions": [{"type": "keypress", "keys": ["ENTER"]},
                                                      {"type": "wait"}]}},
                ]
                steps = actions if from_cache else [
                    {"step_index": 1, "action_type": "screenshot",
                     "action_raw": {"type": "screenshot"}},
                    *actions,
                    {"step_index": 2, "action_type": "verify", "action_raw": {},
                     "action_detail": "Final verdict"},
                ]
                result = {
                    "success": success, "from_cache": from_cache, "message": "Finished",
                    "steps": steps,
                }
                original = deepcopy(result)
                with (
                    patch("backend.api.websocket.ComputerUseAgent.run_task", return_value=result),
                    patch("backend.api.websocket.save_report", return_value={}) as save,
                    TestClient(app) as client,
                    client.websocket_connect("/ws") as websocket,
                ):
                    websocket.send_json({"action": "run_task", "user_name": "Alice",
                                         "task": "Open settings", "target_worker_ids": ["local"]})
                    messages = self.receive_finished(websocket)
                final = next(message["data"] for message in messages if message["type"] == "final_result")
                self.assertEqual(final["total_steps"], 2)
                self.assertEqual(save.call_args.kwargs["total_steps"], 2)
                self.assertEqual(result, original)

    @staticmethod
    def receive_finished(websocket):
        messages = []
        while True:
            message = websocket.receive_json()
            messages.append(message)
            if message["type"] == "worker_occupancy" and not message["data"]["busy"]:
                return messages

    @staticmethod
    def unresolved_recording():
        return recording_metadata([{
            "replay_index": 7, "purpose": "Create the configured project",
            "execution_status": "succeeded", "verification_status": "failed",
            "actions": [{"action_raw": {"type": "click", "x": 1424, "y": 832},
                         "status": "succeeded", "action_index": 1}],
        }])

    def test_unsafe_or_unknown_recovery_cannot_overwrite_existing_cache(self):
        unsafe = self.unresolved_recording()
        misleading = {**deepcopy(unsafe), "save_eligible": True}
        for metadata in (unsafe, None, misleading, {"save_eligible": True}):
            with (
                self.subTest(metadata=metadata),
                tempfile.TemporaryDirectory() as directory,
                patch("backend.agent.task_memory.MEMORY_FILE", str(Path(directory) / "memory.json")),
                patch("backend.agent.report_store.REPORTS_FILE", str(Path(directory) / "reports.json")),
            ):
                # Seed a complete older cache, including Create, then simulate
                # recovery whose successful_steps omit the unverified Create.
                save_replay_task("Create project", "1. Create project", [{
                    "step_index": 1, "action_type": "click", "reason": "Create",
                    "action_raw": {"type": "click", "x": 1424, "y": 832},
                }], "shared")
                original = (Path(directory) / "memory.json").read_bytes()
                result = {
                    "success": True, "message": "Recovered successfully", "from_cache": False,
                    "steps": [{"step_index": 2, "action_type": "keypress", "reason": "Select code",
                               "action_raw": {"type": "keypress", "keys": ["CTRL", "A"]}}],
                }
                if metadata is not None:
                    result["replay_recording"] = metadata
                with (
                    patch("backend.api.websocket.ComputerUseAgent.run_task", return_value=result),
                    TestClient(app) as client,
                    client.websocket_connect("/ws") as websocket,
                ):
                    websocket.send_json({"action": "run_task", "user_name": "Alice", "task": "Create project", "target_worker_ids": ["local"]})
                    messages = self.receive_finished(websocket)
                    self.assertTrue(next(m for m in messages if m["type"] == "final_result")["data"]["success"])
                    self.assertFalse(any(m["type"] == "save_prompt" for m in messages))
                    notice = next(m for m in messages if m["type"] == "memory_save_unavailable")
                    self.assertIn("unchanged", notice["data"]["message"])
                    summary = next(m for m in messages if m["type"] == "report_created")["data"]["report"]
                    self.assertNotIn("replay_recording", summary)
                    report = get_report(summary["report_id"])
                    self.assertEqual(report["status"], "success")
                    self.assertEqual(report.get("replay_recording"), metadata)
                    self.assertNotIn("replay_recording", list_reports()[0])
                    # Client-provided steps/eligibility cannot create a candidate.
                    websocket.send_json({"action": "save_completion", "completion_id": "forged",
                                         "replay_recording": {"save_eligible": True, "execution_log": []},
                                         "steps": result["steps"]})
                    self.assertEqual(websocket.receive_json()["type"], "memory_save_error")
                self.assertEqual((Path(directory) / "memory.json").read_bytes(), original)

    def test_actual_save_rechecks_server_candidate_eligibility(self):
        result = {
            "success": True, "message": "Complete", "replay_recording": recording_metadata([]),
            "steps": [{"step_index": 1, "action_type": "wait", "action_raw": {"type": "wait"}}],
        }
        with (
            patch("backend.api.websocket.ComputerUseAgent.run_task", return_value=result),
            patch("backend.api.websocket.save_report", return_value={}),
            patch("backend.api.websocket.save_replay_task") as save,
            patch("backend.api.websocket.can_save_recording", side_effect=[True, False]) as check,
            TestClient(app) as client,
            client.websocket_connect("/ws") as websocket,
        ):
            websocket.send_json({"action": "run_task", "user_name": "Alice", "task": "Test save", "target_worker_ids": ["local"]})
            messages = self.receive_finished(websocket)
            prompt = next(m for m in messages if m["type"] == "save_prompt")["data"]
            self.assertNotIn("replay_recording", prompt)
            websocket.send_json({"action": "save_completion", "completion_id": prompt["completion_id"],
                                 "replay_recording": recording_metadata([])})
            self.assertEqual(websocket.receive_json()["type"], "memory_save_error")
            self.assertEqual(check.call_count, 2)
            save.assert_not_called()

    def test_forced_cancel_preserves_execution_receipts_in_report_details(self):
        async def wait_for_reply(*args, **kwargs):
            await asyncio.Event().wait()

        metadata = self.unresolved_recording()
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("backend.agent.report_store.REPORTS_FILE", str(Path(directory) / "reports.json")),
            patch("backend.api.websocket.ComputerUseAgent.run_task", side_effect=wait_for_reply),
            patch("backend.api.websocket.ComputerUseAgent.replay_recording_metadata", return_value=metadata),
            TestClient(app) as client,
            client.websocket_connect("/ws") as websocket,
        ):
            websocket.send_json({"action": "run_task", "user_name": "Alice", "task": "Wait", "target_worker_ids": ["local"]})
            while websocket.receive_json()["type"] != "parallel_task_started":
                pass
            websocket.send_json({"action": "stop_task", "target_worker_ids": ["local"]})
            messages = self.receive_finished(websocket)
            summary = next(m for m in messages if m["type"] == "report_created")["data"]["report"]
            self.assertNotIn("replay_recording", summary)
            report = get_report(summary["report_id"])
            self.assertEqual(report["status"], "cancelled")
            self.assertEqual(report["replay_recording"], metadata)
            self.assertFalse(any(m["type"] == "save_prompt" for m in messages))

    def test_cost_saving_prompt_save_and_lookup_preserve_execution_steps(self):
        execution_steps = [{
            "step_index": 1,
            "reason": "Launch settings.",
            "purpose": f"Open settings section {index}",
            "expected_outcome": f"Settings section {index} is visible",
            "source_call_id": f"call-{index}",
            "action_type": "wait",
            "action_detail": "Click then wait",
            "action_raw": {"type": "batch", "actions": [
                {"type": "click", "x": index, "y": 20}, {"type": "wait"},
            ]},
        } for index in range(14)]
        result = {
            "success": True,
            "message": "Complete",
            "replay_recording": {"save_eligible": True, "execution_log": [], "reason": ""},
            "optimized_task": "1. Launch settings.\n2. Check settings.",
            "steps": [*execution_steps, {
                "step_index": 2, "action_type": "verify", "action_detail": "Complete",
            }],
        }

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("backend.agent.task_memory.MEMORY_FILE", str(Path(directory) / "memory.json")),
            patch("backend.api.websocket.ComputerUseAgent.run_task", return_value=result),
            patch("backend.api.websocket.save_report", return_value={}),
        ):
            manual = create_manual_test_case("Open settings", "shared")
            with TestClient(app) as client, client.websocket_connect("/ws") as websocket:
                websocket.send_json({
                    "action": "run_task", "user_name": "Alice", "task": "Open settings", "team_id": "shared",
                    "test_case_id": " TC-001 ",
                    "target_worker_ids": ["local"],
                })
                while True:
                    message = websocket.receive_json()
                    if message["type"] == "save_prompt":
                        prompt = message["data"]
                        break
                    self.assertNotEqual(message["type"], "error", message)

                self.assertEqual(prompt["step_count"], 14)
                self.assertEqual(prompt["test_case_id"], "TC-001")
                # Offering Cost Saving must not change the manually created case.
                self.assertEqual(list_all_tasks("shared")[0]["step_count"], 0)
                websocket.send_json({
                    "action": "save_completion", "completion_id": prompt["completion_id"],
                })
                while True:
                    message = websocket.receive_json()
                    if message["type"] == "memory_saved":
                        saved = message["data"]["task"]
                        break
                    self.assertNotIn(message["type"], {"error", "memory_save_error"}, message)

                self.assertEqual(saved["task_id"], manual["task_id"])
                self.assertEqual(saved["test_case_id"], "TC-001")
                self.assertEqual(len(saved["steps"]), 14)
                self.assertEqual([step["replay_index"] for step in saved["steps"]], list(range(1, 15)))
                self.assertEqual([step["test_step_indices"] for step in saved["steps"]], [[1]] * 14)
                self.assertEqual([step["action_raw"] for step in saved["steps"]], [
                    step["action_raw"] for step in execution_steps
                ])
                for actual, original in zip(saved["steps"], execution_steps, strict=True):
                    for key in ("purpose", "expected_outcome", "source_call_id"):
                        self.assertEqual(actual[key], original[key])
                stored = json.loads((Path(directory) / "memory.json").read_text(encoding="utf-8"))
                self.assertEqual(len(stored), 1)
                self.assertEqual(stored[0]["steps"], saved["steps"])
                self.assertEqual(list_all_tasks("shared")[0]["step_count"], 14)
                self.assertEqual(list_all_tasks("shared")[0]["test_case_id"], "TC-001")
                self.assertEqual(find_matching_task("Open settings", "shared")["steps"], saved["steps"])


if __name__ == "__main__":
    unittest.main()
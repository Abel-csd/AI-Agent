import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from backend.agent.replay import ReplayEngine
from backend.agent.report_store import get_report, list_reports
from backend.agent.response_stream import create_response
from backend.api.websocket import _report_log_entries
from backend.app import app


IMAGE = "data:image/png;base64,aGVsbG8="


class AIImageLogTests(unittest.IsolatedAsyncioTestCase):
    async def test_logs_actual_request_images_for_both_protocols_before_submission(self):
        notify = AsyncMock()
        expected = object()

        async def submit(**request):
            self.assertEqual(notify.await_count, 2)
            return expected

        client = SimpleNamespace(responses=SimpleNamespace(create=AsyncMock(side_effect=submit)))
        request_input = [
            {"role": "user", "content": [
                {"type": "input_text", "text": "Screenshot"},
                {"type": "input_image", "image_url": IMAGE},
            ]},
            {"type": "computer_call_output", "output": {
                "type": "computer_screenshot", "image_url": IMAGE,
            }},
        ]
        with patch("backend.agent.response_stream.settings.STREAM_RESPONSES", False):
            actual = await create_response(client, notify, iteration=3, input=request_input)
        self.assertIs(actual, expected)
        self.assertEqual([call.args[1]["image_url"] for call in notify.await_args_list], [IMAGE, IMAGE])
        self.assertTrue(all(call.args[1]["iteration"] == 3 for call in notify.await_args_list))
        self.assertEqual(client.responses.create.await_args.kwargs["input"], request_input)

    async def test_streaming_requests_log_images_too(self):
        notify = AsyncMock()

        class Stream:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def __aiter__(self):
                return self

            async def __anext__(self):
                raise StopAsyncIteration

            async def get_final_response(self):
                return "complete"

        class Responses:
            def stream(self, **request):
                return Stream()

        with patch("backend.agent.response_stream.settings.STREAM_RESPONSES", True):
            result = await create_response(
                SimpleNamespace(responses=Responses()), notify, iteration=1,
                input=[{"type": "input_image", "image_url": IMAGE}],
            )
        self.assertEqual(result, "complete")
        notify.assert_awaited_once_with("ai_image", {
            "image_url": IMAGE, "phase": "execution", "iteration": 1,
        })

    async def test_no_image_log_for_text_only_requests(self):
        notify = AsyncMock()
        client = SimpleNamespace(responses=SimpleNamespace(create=AsyncMock()))
        with patch("backend.agent.response_stream.settings.STREAM_RESPONSES", False):
            await create_response(client, notify, iteration=2, input=[{
                "role": "user", "content": "Proceed without another screenshot",
            }])
        notify.assert_not_awaited()

    async def test_replay_verification_logs_each_submitted_image(self):
        notify = AsyncMock()
        replay = ReplayEngine(
            client=SimpleNamespace(responses=SimpleNamespace(create=AsyncMock(
                return_value=SimpleNamespace(output=[SimpleNamespace(type="text", text="YES")], usage=None),
            ))),
            model="test", cost_input_per_m=0, cost_output_per_m=0,
            executor=object(), notify_fn=notify, is_cancelled_fn=lambda: False,
        )
        for screenshot in ("aGVsbG8=", "d29ybGQ="):
            await replay.verify_step_with_ai(screenshot, "Click")
        self.assertEqual(notify.await_count, 2)
        for call in notify.await_args_list:
            self.assertEqual(call.args[0], "ai_image")
            self.assertEqual(call.args[1]["phase"], "replay_verification")

    def test_assistant_output_preserves_full_verdict_and_failure_details(self):
        text = (
            "FINAL_VERDICT: FAIL\n"
            "OBSERVED_OUTCOME: Visual Studio closed.\n\n"
            "| Steps | Result | Actual outcome |\n"
            "|---|---|---|\n"
            "| 22 | **FAIL** | Website remained unchanged. |\n\n"
            "**Failure detail:** " + "Startup middleware may require restarting. " * 30
        )
        entries = _report_log_entries({
            "type": "assistant_output", "data": {"text": text, "iteration": 38},
        })
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["level"], "ai")
        self.assertEqual(entries[0]["message"], f"📝 AI says: {text}")
        self.assertIn("timestamp", entries[0])

    def test_empty_assistant_output_and_streaming_deltas_are_not_report_logs(self):
        for payload in (
            {"type": "assistant_output", "data": {"text": ""}},
            {"type": "assistant_output", "data": {"text": "  \n"}},
            {"type": "assistant_output", "data": {}},
            {"type": "assistant_output_delta", "data": {"delta": "FINAL_VERDICT: FAIL"}},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(_report_log_entries(payload), [])

    def test_report_messages_match_conversation_labels(self):
        cases = [
            ({"type": "ai_message", "data": {"messages": ["━━━ AI Response (round 38) ━━━"]}},
             ["━━━ AI Response (round 38) ━━━"]),
            ({"type": "reasoning", "data": {"messages": ["Check the page"]}},
             ["💭 AI thinking: Check the page"]),
            ({"type": "status", "data": {"status": "replaying"}}, ["📡 Replaying cached actions..."]),
            ({"type": "step", "data": {"step_index": 25, "success": True, "action_type": "click", "reason": "Close VS"}},
             ["✅ Step 25: click - Close VS"]),
            ({"type": "step", "data": {"step_index": 2, "success": False, "is_replay": True, "reason": "Open VS"}},
             ["❌ Step 2: Open VS [Replay]"]),
            ({"type": "complete", "data": {"success": False, "message": "FAIL verdict"}}, ["💔 FAIL verdict"]),
            ({"type": "error", "data": {"message": "Disconnected"}}, ["❌ Error: Disconnected"]),
            ({"type": "cached_hit", "data": {"message": "Found case", "task_description": "Open VS", "step_count": 3}},
             ["📦 Found case", "   Original task: Open VS", "   Steps: 3"]),
        ]
        for payload, messages in cases:
            with self.subTest(type=payload["type"]):
                self.assertEqual([entry["message"] for entry in _report_log_entries(payload)], messages)

    def test_preview_screenshots_are_not_ai_image_logs(self):
        self.assertEqual(_report_log_entries({"type": "screenshot", "data": {"screenshot": "preview"}}), [])


class ControllerImageReportTests(unittest.TestCase):
    def test_image_and_optional_id_persist_in_report_after_completion(self):
        async def run(agent, **kwargs):
            await agent._notify("ai_image", {
                "image_url": IMAGE, "phase": "execution", "iteration": 1,
            })
            await agent._notify("test_step", {
                "step_index": 2, "step_description": "Verify website", "original_step_indices": [1],
            })
            await agent._notify("assistant_output_delta", {"delta": "FINAL_VERDICT: FAIL", "iteration": 1})
            await agent._notify("assistant_output", {
                "text": "FINAL_VERDICT: FAIL\n\n**Failure detail:** Website unchanged.", "iteration": 1,
            })
            return {"success": False, "steps": [], "message": "Test completion"}

        for case_id in ("", "TC-123"):
            with (
                self.subTest(case_id=case_id),
                tempfile.TemporaryDirectory() as directory,
                patch("backend.agent.report_store.REPORTS_FILE", str(Path(directory) / "reports.json")),
                patch("backend.api.websocket.ComputerUseAgent.run_task", autospec=True, side_effect=run) as run_task,
                TestClient(app) as client,
                client.websocket_connect("/ws") as websocket,
            ):
                websocket.send_json({
                    "action": "run_task", "user_name": "Alice", "task": "Report images",
                    "test_case_id": case_id, "target_worker_ids": ["local"],
                })
                events = []
                while True:
                    event = websocket.receive_json()
                    events.append(event)
                    if event["type"] == "worker_occupancy" and not event["data"]["busy"]:
                        break
                report_id = next(event for event in events if event["type"] == "report_created")["data"]["report"]["report_id"]
                self.assertTrue(any(event["type"] == "ai_image" for event in events))
                self.assertEqual(run_task.await_args.kwargs["test_case_id"], case_id)
                report = get_report(report_id)
                self.assertEqual(report["test_case_id"], case_id)
                image_url = report["logs"][0]["image_url"]
                self.assertTrue(image_url.startswith(f"/api/reports/{report_id}/images/"))
                self.assertEqual(client.get(image_url).content, b"hello")
                self.assertEqual(report["logs"][0]["iteration"], 1)
                self.assertIn("timestamp", report["logs"][0])
                progress_logs = [entry for entry in report["logs"] if entry.get("type") == "test_step"]
                self.assertEqual(len(progress_logs), 1)
                self.assertEqual(progress_logs[0]["step_index"], 2)
                self.assertEqual(progress_logs[0]["original_step_indices"], [1])
                assistant_logs = [entry for entry in report["logs"] if "📝 AI says:" in entry["message"]]
                self.assertEqual(len(assistant_logs), 1)
                self.assertEqual(assistant_logs[0]["message"],
                                 "📝 AI says: FINAL_VERDICT: FAIL\n\n**Failure detail:** Website unchanged.")
                self.assertNotIn("logs", list_reports()[0])

    def test_invalid_case_id_is_rejected_before_starting(self):
        with (
            patch("backend.api.websocket.ComputerUseAgent.run_task") as run,
            TestClient(app) as client,
            client.websocket_connect("/ws") as websocket,
        ):
            for value in (123, None, "x" * 201):
                websocket.send_json({"action": "run_task", "user_name": "Alice", "task": "Test", "test_case_id": value})
                reply = websocket.receive_json()
                self.assertEqual(reply["type"], "error")
                self.assertEqual(reply["data"]["code"], "RUN_REJECTED")
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()

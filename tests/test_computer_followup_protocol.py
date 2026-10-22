import asyncio
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from openai import BadRequestError

from backend.agent.cost_tracker import CostTracker
from backend.agent.execution_context import ExecutionContext
from backend.agent.phase_execution import run_execution_phase


def api_error(message="No tool call found for computer call with call_id call-1."):
    response = httpx.Response(
        400, request=httpx.Request("POST", "https://example.test/responses"),
        headers={"x-request-id": "diagnostic-request"},
    )
    return BadRequestError(message, response=response, body={
        "error": {"message": message, "type": "invalid_request_error", "param": "input"},
    })


class FakeStream:
    def __init__(self, create, request):
        self.create = create
        self.request = request

    async def __aenter__(self):
        self.response = await self.create(**self.request)
        return self

    async def __aexit__(self, *args):
        return False

    async def __aiter__(self):
        for item in []:
            yield item

    async def get_final_response(self):
        return self.response


class ComputerFollowupProtocolTests(unittest.TestCase):
    def setUp(self):
        self.call = SimpleNamespace(
            type="computer_call", call_id="call-1", action=SimpleNamespace(type="click", x=10, y=20),
            pending_safety_checks=[SimpleNamespace(id="check-1", code="test", message="test safety check")],
        )
        self.initial = SimpleNamespace(id="response-1", status="completed", usage=None, output=[
            SimpleNamespace(type="text", text="ACTION_PURPOSE: Open search\nEXPECTED_OUTCOME: Search dialog visible"),
            self.call,
        ])
        self.final = SimpleNamespace(id="response-2", status="completed", usage=None, output=[
            SimpleNamespace(type="text", text="FINAL_VERDICT: COMPLETE\nOBSERVED_OUTCOME: Search dialog visible"),
        ])
        self.ctx = ExecutionContext(task="Test search", max_iterations=2, max_retries=1, mode="test")
        self.executor = SimpleNamespace(execute=AsyncMock(return_value={
            "success": True, "action_type": "click", "detail": "Click search",
        }))
        self.capture = AsyncMock(return_value="same-post-action-screen")
        self.notify = AsyncMock()
        self.cancelled = lambda: False

        async def execute(call, executor, step_index, reason, retries, notify, cancelled, capture):
            result = await executor.execute(call.action)
            return result, await capture(1920, 1080), call.action, reason

        self.strategy = SimpleNamespace(
            model="test", system_instructions="Keep system instructions", tool_definitions=[{"type": "computer"}],
            reasoning_param={}, run_computer_call=execute, serialize_action=lambda action: vars(action),
            screenshot_output=lambda shot: {"type": "computer_screenshot", "image_url": shot},
        )

    def run_requests(self, outcomes, streaming):
        self.requests = []
        outcomes = iter(outcomes)

        async def create(**request):
            self.requests.append(copy.deepcopy(request))
            outcome = next(outcomes)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        client = SimpleNamespace(responses=SimpleNamespace(
            create=create, stream=lambda **request: FakeStream(create, request),
        ))
        with patch("backend.agent.response_stream.settings.STREAM_RESPONSES", streaming):
            return asyncio.run(run_execution_phase(
                self.ctx, self.notify, client, self.executor, self.strategy, CostTracker(),
                self.initial, self.cancelled, self.capture,
            ))

    def assert_no_repeated_action(self):
        self.assertEqual(self.executor.execute.await_count, 1)
        self.assertEqual(self.capture.await_count, 1)
        self.assertEqual(len(self.ctx.successful_steps), 1)

    def test_clean_tool_result_turn_in_streaming_and_nonstreaming(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                self.setUp()
                self.run_requests([self.final], streaming)
                request = self.requests[0]
                self.assertEqual(request["previous_response_id"], "response-1")
                self.assertEqual(request["instructions"], "Keep system instructions")
                self.assertEqual(request["input"], [{
                    "type": "computer_call_output", "call_id": "call-1",
                    "output": {"type": "computer_screenshot", "image_url": "same-post-action-screen"},
                    "acknowledged_safety_checks": [{"id": "check-1", "code": "test", "message": "test safety check"}],
                }])
                self.assertEqual(self.ctx.successful_steps[0]["observed_outcome"], "Search dialog visible")
                self.assert_no_repeated_action()

    def test_missing_tool_retries_identical_result_once_without_reexecution(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                self.setUp()
                self.run_requests([api_error(), self.final], streaming)
                self.assertEqual(len(self.requests), 2)
                self.assertEqual(self.requests[0], self.requests[1])
                self.assertEqual(self.ctx.final_verdict, "COMPLETE")
                self.assert_no_repeated_action()
                self.assertFalse(any(call.args[0] == "error" for call in self.notify.await_args_list))

    def test_repeated_missing_tool_is_terminal_after_one_retry(self):
        error = api_error()
        with self.assertRaises(BadRequestError) as caught:
            self.run_requests([error, error], streaming=True)
        self.assertIs(caught.exception, error)
        self.assertEqual(len(self.requests), 2)
        self.assert_no_repeated_action()
        # Only core.run_task emits a terminal error, not this nested phase.
        self.assertFalse(any(call.args[0] == "error" for call in self.notify.await_args_list))

    def test_other_errors_are_not_retried(self):
        for error in (api_error("Invalid image"), api_error("No tool call found for computer call with call_id call-other."), RuntimeError("stream failed")):
            with self.subTest(error=str(error)):
                self.setUp()
                with self.assertRaises(type(error)):
                    self.run_requests([error], streaming=False)
                self.assertEqual(len(self.requests), 1)
                self.assert_no_repeated_action()

    def test_cancel_before_retry_does_not_resend_or_repeat_action(self):
        checks = iter((False, False, True))
        self.cancelled = lambda: next(checks)
        cancelled = self.run_requests([api_error()], streaming=True)
        self.assertTrue(cancelled)
        self.assertEqual(len(self.requests), 1)
        self.assert_no_repeated_action()

    def test_multiple_calls_are_rejected_before_any_desktop_action(self):
        self.initial.output.append(SimpleNamespace(type="computer_call", call_id="call-2"))
        with self.assertRaisesRegex(ValueError, "exactly one computer call"):
            self.run_requests([], streaming=False)
        self.executor.execute.assert_not_awaited()
        self.assertEqual(self.requests, [])

    def test_missing_ids_are_rejected_before_any_desktop_action(self):
        self.call.call_id = None
        with self.assertRaisesRegex(ValueError, "missing"):
            self.run_requests([], streaming=False)
        self.executor.execute.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
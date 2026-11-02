"""Image-budget handoffs exercise real request/stream paths without Azure or UI actions."""

import asyncio
import copy
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from openai import BadRequestError

from backend.config import _load_response_chain_max_images
from backend.agent.context_window import (
    RecordingExecutor, build_rollover_input, is_image_limit_error, is_previous_response_not_found,
)
from backend.agent.cost_tracker import CostTracker
from backend.agent.execution_context import ExecutionContext
from backend.agent.phase_execution import run_execution_phase
from backend.agent.model_strategy import CUAStrategy, GPTComputerStrategy
from backend.agent.replay_progress import can_save_recording, recording_metadata


def api_error(message="Exceeded maximum number of images (50) allowed in the request."):
    return BadRequestError(message, response=httpx.Response(
        400, request=httpx.Request("POST", "https://example.test/responses"),
    ), body={"error": {"message": message, "param": "input"}})


def missing_response_error(response_id="response-1"):
    error = api_error(f"Previous response with id '{response_id}' not found.")
    error.body["error"].update(
        code="previous_response_not_found", param="previous_response_id",
    )
    return error


def count_images(value):
    if isinstance(value, list):
        return sum(count_images(item) for item in value)
    if isinstance(value, dict):
        if value.get("type") in {"input_image", "computer_screenshot"}:
            return 1
        return sum(count_images(item) for item in value.values())
    return 0


def snapshot(request):
    text = request["input"][0]["content"][0]["text"]
    return json.loads(text.split("Runtime snapshot (JSON):\n", 1)[1])


class ContextWindowUnitTests(unittest.TestCase):
    def test_image_budget_is_safe_and_configurable(self):
        for value, expected in (("40", 40), ("2", 2), ("0", 1), ("999", 45), ("bad", 40)):
            with self.subTest(value=value), patch.dict(os.environ, {"RESPONSE_CHAIN_MAX_IMAGES": value}):
                self.assertEqual(_load_response_chain_max_images(), expected)

    def test_only_specific_image_limit_error_is_recognized(self):
        self.assertTrue(is_image_limit_error(api_error()))
        self.assertTrue(is_image_limit_error(api_error("Exceeded maximum number of images (20) allowed in the request.")))
        for error in (api_error("Invalid image"), api_error("Context length exceeded"),
                      RuntimeError("Exceeded maximum number of images (50) allowed in the request.")):
            self.assertFalse(is_image_limit_error(error))

    def test_only_missing_parent_response_is_recoverable(self):
        self.assertTrue(is_previous_response_not_found(missing_response_error(), "response-1"))
        exact = api_error("Previous response with id 'response-1' not found.")
        exact.body["error"]["param"] = "previous_response_id"
        self.assertTrue(is_previous_response_not_found(exact, "response-1"))
        self.assertFalse(is_previous_response_not_found(exact, "response-2"))
        for error in (api_error(), api_error("Invalid previous_response_id"),
                      RuntimeError("previous_response_not_found")):
            self.assertFalse(is_previous_response_not_found(error, "response-1"))

    def test_snapshot_preserves_exact_requirements_and_unresolved_replay_evidence(self):
        ctx = ExecutionContext(
            task='Create OnlyThis at C:\\测试\\solution; type "αβγ"; search literal Cons[ole].',
            optimized_task="1. Create.\n2. Test search.", current_test_step=2,
            max_iterations=50, max_retries=1, mode="gpt6astra", iteration_offset=7,
        )
        ctx.resume_completed_steps = [{"replay_index": 1, "purpose": "Open existing project"}]
        ctx.replay_execution_log = [{"verification_status": "failed", "actions": [
            {"action_raw": {"type": "type", "text": "exact code " * 200}, "status": "uncertain"},
        ]}]
        before = copy.deepcopy(ctx)
        content = build_rollover_input(ctx, "latest-only", next_iteration=58, latest_response_text="Uncertain")
        data = snapshot({"input": content})
        self.assertEqual(data["original_user_task"], ctx.task)
        self.assertEqual(data["optimized_task"], ctx.optimized_task)
        self.assertEqual(data["replay_execution_receipts"], ctx.replay_execution_log)
        self.assertEqual(data["accepted_replay_checkpoints_not_whole_test_steps"], ctx.resume_completed_steps)
        self.assertEqual(data["remaining_action_rounds"], 0)
        self.assertEqual(count_images(content), 1)
        self.assertEqual(ctx, before)


class FakeStream:
    def __init__(self, create, request):
        self.create, self.request = create, request

    async def __aenter__(self):
        self.response = await self.create(**self.request)
        return self

    async def __aexit__(self, *args):
        return False

    async def __aiter__(self):
        text = self.response.output[0].text
        yield SimpleNamespace(type="response.output_text.delta", delta=text)

    async def get_final_response(self):
        return self.response


class ContextWindowExecutionTests(unittest.IsolatedAsyncioTestCase):
    def prepare(self, action_count=2, *, offset=0, output_type="computer_screenshot"):
        self.ctx = ExecutionContext(
            task='Test exact query "Hello World" without creating another project.',
            optimized_task="1. Test search.", max_iterations=action_count,
            max_retries=1, mode="gpt6astra", iteration_offset=offset,
        )
        self.tracker = CostTracker()
        self.notify = AsyncMock()
        self.requests = []
        self.request_images = []
        self.errors = {}
        self.cancelled = False
        self.failed_actions = set()
        self.executed = []
        self.response_index = 1
        self.responses_override = {}

        def response(index):
            text = f"OBSERVED_OUTCOME: Result after call {index - 1}\nCURRENT_STEP: 1\n"
            if index <= action_count:
                text += f"ACTION_PURPOSE: Action {index}\nEXPECTED_OUTCOME: Result {index} visible"
            else:
                text = "FINAL_VERDICT: COMPLETE\n" + text
            output = [SimpleNamespace(type="text", text=text)]
            if index <= action_count:
                output.append(SimpleNamespace(
                    type="computer_call", call_id=f"call-{index}",
                    action=SimpleNamespace(type="click", x=index, y=20),
                    pending_safety_checks=[SimpleNamespace(id="check", code="test", message="Restrict this operation")],
                ))
            return SimpleNamespace(id=f"response-{index}", status="completed", output=output,
                                   usage=SimpleNamespace(input_tokens=3, output_tokens=2))

        self.make_response = response
        self.initial = response(1)
        self.chains = {self.initial.id: 1}
        self.responses = {self.initial.id: self.initial}

        async def execute(action):
            self.executed.append(action.x)
            return {"success": action.x not in self.failed_actions, "action_type": "click", "detail": f"Click {action.x}"}

        self.executor = SimpleNamespace(execute=AsyncMock(side_effect=execute))
        self.capture = AsyncMock(side_effect=lambda *args: f"screen-{len(self.executed)}")

        async def run_call(call, executor, step_index, reason, retries, notify, cancelled, capture):
            result = await executor.execute(call.action)
            return result, await capture(1920, 1080), call.action, reason

        self.strategy = SimpleNamespace(
            model="gpt-6-astra", system_instructions="Original system instructions",
            tool_definitions=[{"type": "computer"}], reasoning_param={"effort": "medium"},
            cost_input_per_m=1, cost_output_per_m=2, cost_cached_input_per_m=1, cost_cache_write_per_m=1,
            run_computer_call=run_call, serialize_action=lambda action: vars(action),
            screenshot_output=lambda shot: {"type": output_type, "image_url": f"data:image/png;base64,{shot}"},
        )

        async def create(**request):
            attempt = len(self.requests)
            self.requests.append(copy.deepcopy(request))
            if attempt in self.errors:
                raise self.errors[attempt]
            previous = request.get("previous_response_id")
            image_count = self.chains[previous] if previous else 0
            for item in request["input"]:
                if item.get("type") == "computer_call_output":
                    self.assertIsNotNone(previous, "a new chain must not contain an orphan tool output")
                    self.assertTrue(any(getattr(call, "call_id", None) == item["call_id"]
                                        for call in self.responses[previous].output))
            image_count += count_images(request["input"])
            self.request_images.append(image_count)
            if image_count > 50:
                raise api_error()
            self.response_index += 1
            result = self.responses_override.get(self.response_index) or response(self.response_index)
            self.chains[result.id] = image_count
            self.responses[result.id] = result
            return result

        self.client = SimpleNamespace(responses=SimpleNamespace(
            create=create, stream=lambda **request: FakeStream(create, request),
        ))

    async def run_case(self, *, budget=40, streaming=False):
        with patch("backend.agent.phase_execution.settings.RESPONSE_CHAIN_MAX_IMAGES", budget), patch(
            "backend.agent.response_stream.settings.STREAM_RESPONSES", streaming,
        ):
            return await run_execution_phase(
                self.ctx, self.notify, self.client, self.executor, self.strategy, self.tracker,
                self.initial, lambda: self.cancelled, self.capture,
            )

    async def test_long_case_rotates_repeatedly_below_50_images(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                self.prepare(85, offset=7)
                self.assertFalse(await self.run_case(streaming=streaming))
                self.assertEqual(self.executed, list(range(1, 86)))
                self.assertEqual(len(self.requests), 85)
                self.assertLessEqual(max(self.request_images), 40)
                self.assertEqual(self.ctx.context_rollovers, 2)
                self.assertEqual(self.ctx.response_chain_images, 6)
                self.assertEqual(self.ctx.final_verdict, "COMPLETE")
                self.assertEqual(self.tracker.ai_total_input_tokens, 86 * 3)
                self.assertEqual(self.tracker.ai_total_output_tokens, 86 * 2)
                self.assertEqual(len(self.ctx.successful_steps), 85)
                self.assertEqual(self.ctx.successful_steps[39]["observed_outcome"], "Result after call 40")
                self.assertEqual(self.ctx.successful_steps[79]["observed_outcome"], "Result after call 80")
                self.assertEqual(self.ctx.successful_steps[39]["source_response_id"], "response-40")
                self.assertEqual(self.ctx.successful_steps[39]["observation_response_id"], "response-41")
                fresh = [request for request in self.requests if "previous_response_id" not in request]
                self.assertEqual([len(snapshot(request)["live_execution_receipts"]) for request in fresh], [40, 80])
                for request in fresh:
                    self.assertEqual(count_images(request["input"]), 1)
                    self.assertEqual(request["instructions"], self.strategy.system_instructions)
                    self.assertEqual(request["tools"], self.strategy.tool_definitions)
                    self.assertEqual(request["reasoning"], self.strategy.reasoning_param)
                final_events = [call.args[1]["iteration"] for call in self.notify.await_args_list
                                if call.args[0] == "assistant_output"]
                self.assertEqual(final_events, list(range(8, 94)))
                if streaming:
                    delta_events = [call.args[1]["iteration"] for call in self.notify.await_args_list
                                    if call.args[0] == "assistant_output_delta"]
                    self.assertEqual(delta_events, list(range(9, 94)))

    async def test_boundary_last_action_handoff_keeps_observation_and_readonly_budget(self):
        for output_type in ("computer_screenshot", "input_image"):
            with self.subTest(output_type=output_type):
                self.prepare(2, output_type=output_type)
                # New context tries to issue another action at exhausted budget.
                extra = self.make_response(2)
                extra.id = "response-3"
                extra.output[0].text = "OBSERVED_OUTCOME: Final result visible\nCURRENT_STEP: 1"
                self.responses_override[3] = extra
                await self.run_case(budget=2)
                self.assertIn("previous_response_id", self.requests[0])
                self.assertNotIn("previous_response_id", self.requests[1])
                self.assertEqual(snapshot(self.requests[1])["remaining_action_rounds"], 0)
                self.assertEqual(self.executed, [1, 2])
                self.assertEqual(self.ctx.final_verdict, "BLOCKED")
                self.assertEqual(self.ctx.successful_steps[-1]["observed_outcome"], "Final result visible")

    async def test_missing_response_recovers_without_reexecuting_action(self):
        for streaming in (False, True):
            for output_type in ("computer_screenshot", "input_image"):
                with self.subTest(streaming=streaming, output_type=output_type):
                    self.prepare(1, output_type=output_type)
                    self.errors[0] = missing_response_error()
                    await self.run_case(streaming=streaming)
                    self.assertEqual(len(self.requests), 2)
                    self.assertEqual(self.executed, [1])
                    self.capture.assert_awaited_once()
                    self.assertNotIn("previous_response_id", self.requests[1])
                    self.assertEqual(count_images(self.requests[1]["input"]), 1)
                    self.assertEqual(snapshot(self.requests[1])["original_user_task"], self.ctx.task)
                    self.assertEqual(snapshot(self.requests[1])["remaining_action_rounds"], 0)
                    self.assertEqual(self.ctx.context_rollovers, 1)
                    self.assertEqual(self.ctx.final_verdict, "COMPLETE")
                    self.assertEqual(self.ctx.successful_steps[0]["observed_outcome"], "Result after call 1")
                    self.assertEqual(self.tracker.ai_total_input_tokens, 6)

    async def test_missing_response_after_missing_call_retry_still_recovers(self):
        self.prepare(1)
        self.errors = {
            0: api_error("No tool call found for computer call with call_id call-1."),
            1: missing_response_error(),
        }
        await self.run_case()
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.executed, [1])
        self.assertNotIn("previous_response_id", self.requests[2])

    async def test_missing_response_fresh_chain_failure_is_not_retried(self):
        self.prepare(1)
        self.errors = {0: missing_response_error(), 1: missing_response_error()}
        with self.assertRaises(BadRequestError):
            await self.run_case()
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.executed, [1])
        self.assertEqual(self.ctx.context_rollovers, 0)

    async def test_missing_response_in_completion_check_recovers_with_current_screen(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                self.prepare(3)
                self.initial.output = [SimpleNamespace(type="text", text="Please check the result.")]
                self.responses_override[2] = SimpleNamespace(
                    id="response-2", status="completed",
                    output=[SimpleNamespace(type="text", text="FINAL_VERDICT: COMPLETE")],
                    usage=SimpleNamespace(input_tokens=3, output_tokens=2),
                )
                self.errors[0] = missing_response_error()
                await self.run_case(streaming=streaming)
                self.assertEqual(len(self.requests), 2)
                self.assertEqual(self.executed, [])
                self.capture.assert_awaited_once()
                self.assertNotIn("previous_response_id", self.requests[1])
                self.assertEqual(count_images(self.requests[1]["input"]), 1)
                self.assertIn("Do not repeat or modify", self.requests[1]["input"][1]["content"])
                self.assertEqual(self.ctx.context_rollovers, 1)
                self.assertTrue(self.ctx.just_auto_replied)
                self.assertEqual(self.ctx.final_verdict, "COMPLETE")

    async def test_image_limit_fallback_reuses_same_screenshot_without_reexecution(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                self.prepare(1)
                self.errors[0] = api_error()
                await self.run_case(streaming=streaming)
                self.assertEqual(len(self.requests), 2)
                self.assertEqual(self.executed, [1])
                self.capture.assert_awaited_once()
                old_image = self.requests[0]["input"][0]["output"]["image_url"]
                self.assertEqual(self.requests[1]["input"][0]["content"][1]["image_url"], old_image)
                self.assertNotIn("previous_response_id", self.requests[1])
                self.assertEqual(self.ctx.context_rollovers, 1)
                self.assertEqual(self.ctx.response_chain_images, 1)
                receipt = snapshot(self.requests[1])["live_execution_receipts"][-1]
                self.assertEqual(receipt["source_call_id"], "call-1")
                self.assertEqual(receipt["runner_acknowledged_safety_checks"][0]["id"], "check")

    async def test_failed_handoff_is_not_retried_or_committed(self):
        self.prepare(1)
        error = api_error()
        self.errors = {0: error, 1: error}
        with self.assertRaises(BadRequestError):
            await self.run_case()
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.ctx.context_rollovers, 0)
        self.assertEqual(self.ctx.response_chain_images, 1)
        self.assertEqual(self.executed, [1])

    async def test_missing_call_retry_and_image_fallback_have_separate_budgets(self):
        self.prepare(1)
        self.errors = {0: api_error("No tool call found for computer call with call_id call-1."), 1: api_error()}
        await self.run_case()
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.requests[0], self.requests[1])
        self.assertNotIn("previous_response_id", self.requests[2])
        self.assertEqual(self.executed, [1])

    async def test_failed_live_action_is_not_lost_at_later_handoff(self):
        self.prepare(2)
        self.failed_actions.add(1)
        await self.run_case(budget=2)
        history = snapshot(self.requests[-1])["live_execution_receipts"]
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["actions"][0]["status"], "failed")
        self.assertEqual(history[0]["observed_outcome"], "Result after call 1")
        self.assertEqual(len(self.ctx.successful_steps), 1)

    async def test_real_gpt_batch_handoff_retains_partial_failure_and_blocks_incomplete_save(self):
        self.prepare(1)
        self.initial.output[1] = SimpleNamespace(
            type="computer_call", call_id="call-1", pending_safety_checks=[],
            actions=[SimpleNamespace(type="screenshot"),
                     {"type": "click", "x": 1, "y": 20}, {"type": "click", "x": 2, "y": 20}],
        )
        strategy = object.__new__(GPTComputerStrategy)
        self.strategy.run_computer_call = strategy.run_computer_call
        self.strategy.serialize_action = strategy.serialize_action
        self.failed_actions.add(1)
        with patch("backend.agent.model_strategy.asyncio.sleep", new=AsyncMock()):
            await self.run_case(budget=1)
        self.assertEqual(self.executed, [1, 2])
        history = snapshot(self.requests[0])["live_execution_receipts"]
        self.assertEqual(len(history[0]["requested_actions"]), 3)
        self.assertEqual([action["status"] for action in history[0]["actions"]], ["failed", "succeeded"])
        self.assertTrue(history[0]["reported_call_result"]["success"])
        metadata = recording_metadata([], live_execution_log=self.ctx.live_execution_log,
                                      response_chain_images=1, context_rollovers=1)
        self.assertFalse(metadata["save_eligible"])
        # Recheck actual evidence even if a caller supplied a stale eligibility flag.
        metadata["save_eligible"] = True
        self.assertFalse(can_save_recording(metadata))

    async def test_real_cua_retries_are_recorded_but_local_captures_do_not_count_as_sent_images(self):
        self.prepare(1, output_type="input_image")
        strategy = object.__new__(CUAStrategy)
        self.strategy.run_computer_call = strategy.run_computer_call
        self.strategy.serialize_action = strategy.serialize_action
        self.ctx.max_retries = 2
        self.executor.execute.side_effect = [
            {"success": False, "action_type": "click", "detail": "First attempt failed"},
            {"success": True, "action_type": "click", "detail": "Retry succeeded"},
        ]
        with patch("backend.agent.model_strategy.asyncio.sleep", new=AsyncMock()):
            await self.run_case(budget=2)
        self.assertEqual(self.capture.await_count, 2)
        self.assertEqual(self.ctx.response_chain_images, 2)
        self.assertEqual(self.ctx.context_rollovers, 0)
        self.assertEqual([action["status"] for action in self.ctx.live_execution_log[0]["actions"]],
                         ["failed", "succeeded"])

    async def test_cancel_before_handoff_does_not_send_or_repeat(self):
        self.prepare(1)

        async def notify(kind, data):
            if kind == "ai_message" and any("Image context handoff" in msg for msg in data["messages"]):
                self.cancelled = True

        self.notify.side_effect = notify
        self.assertTrue(await self.run_case(budget=1))
        self.assertEqual(self.requests, [])
        self.assertEqual(self.executed, [1])
        self.assertEqual(self.ctx.context_rollovers, 0)

    async def test_text_only_completion_check_does_not_increment_image_count(self):
        self.prepare(3)
        self.ctx.max_iterations = 4
        ambiguous = self.make_response(2)
        ambiguous.output = [SimpleNamespace(type="text", text="OBSERVED_OUTCOME: Ready\nReviewing completion")]
        self.responses_override[2] = ambiguous
        await self.run_case(budget=2)
        self.assertEqual(count_images(self.requests[1]["input"]), 0)
        self.assertEqual(self.requests[1]["previous_response_id"], "response-2")
        self.assertNotIn("previous_response_id", self.requests[2])
        self.assertEqual(self.executed, [1, 3])
        self.assertEqual(self.ctx.context_rollovers, 1)
        self.assertEqual(self.ctx.response_chain_images, 1)


class RecordingExecutorTests(unittest.IsolatedAsyncioTestCase):
    async def test_partial_batch_and_retries_preserve_every_attempt(self):
        underlying = SimpleNamespace(execute=AsyncMock(side_effect=[
            {"success": False, "detail": "partial typing"},
            {"success": True, "detail": "typed"},
            {"success": True, "detail": "clicked"},
        ]))
        receipts = []
        recorder = RecordingExecutor(underlying, receipts)
        action = SimpleNamespace(type="type", text="exact full source " * 100)
        await recorder.execute(action)
        await recorder.execute(action)
        await recorder.execute(SimpleNamespace(type="click", x=1, y=2))
        self.assertEqual([receipt["status"] for receipt in receipts], ["failed", "succeeded", "succeeded"])
        self.assertEqual(receipts[0]["action_raw"]["text"], action.text)
        self.assertEqual(underlying.execute.await_count, 3)

    async def test_exception_and_cancellation_leave_uncertain_receipts(self):
        for error in (RuntimeError("transport failed"), asyncio.CancelledError()):
            receipts = []
            recorder = RecordingExecutor(SimpleNamespace(execute=AsyncMock(side_effect=error)), receipts)
            with self.assertRaises(type(error)):
                await recorder.execute(SimpleNamespace(type="click", x=1, y=2))
            self.assertEqual(receipts[0]["status"], "uncertain")


if __name__ == "__main__":
    unittest.main()
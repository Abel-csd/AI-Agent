"""Execution output must finalize the same UI stream after a replay offset."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from backend.agent.cost_tracker import CostTracker
from backend.agent.execution_context import ExecutionContext
from backend.agent.phase_execution import run_execution_phase
from backend.agent.response_stream import create_response


def make_response(index, text, *, computer_call=False):
    output = [
        SimpleNamespace(
            type="reasoning",
            summary=[SimpleNamespace(text=f"Reasoning for response {index}")],
        ),
        SimpleNamespace(
            type="message",
            content=[SimpleNamespace(type="output_text", text=text)],
        ),
    ]
    if computer_call:
        output.append(SimpleNamespace(
            type="computer_call",
            call_id=f"call-{index}",
            action=SimpleNamespace(type="click", x=10, y=20),
            pending_safety_checks=[],
        ))
    return SimpleNamespace(
        id=f"response-{index}", status="completed", usage=None, output=output,
    )


class FakeStream:
    """Exercise the real stream forwarding helper without an API connection."""

    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def __aiter__(self):
        for event_type, text in (
            ("response.reasoning_summary_text.delta", self.response.output[0].summary[0].text),
            ("response.output_text.delta", self.response.output[1].content[0].text),
        ):
            midpoint = len(text) // 2
            for delta in (text[:midpoint], text[midpoint:]):
                yield SimpleNamespace(type=event_type, delta=delta)

    async def get_final_response(self):
        return self.response


class ExecutionOutputIterationAlignmentTests(unittest.IsolatedAsyncioTestCase):
    async def assert_alignment(self, responses, *, streaming, verdict, action_iterations,
                               max_iterations=None):
        ctx = ExecutionContext(
            task="Test replay continuation",
            max_iterations=len(responses) if max_iterations is None else max_iterations,
            max_retries=1, mode="test", iteration_offset=7,
        )
        notify = AsyncMock()
        client = SimpleNamespace(responses=SimpleNamespace(
            create=AsyncMock(side_effect=responses),
            stream=Mock(side_effect=[FakeStream(response) for response in responses]),
        ))

        async def run_computer_call(call, executor, step_index, reason, *args):
            return (
                {"success": True, "action_type": "click", "detail": "Mock click"},
                "mock-screenshot", call.action, reason,
            )

        strategy = SimpleNamespace(
            model="test", system_instructions="Test instructions",
            cost_input_per_m=2, cost_output_per_m=3,
            cost_cached_input_per_m=1, cost_cache_write_per_m=2,
            tool_definitions=[{"type": "computer"}], reasoning_param={},
            run_computer_call=AsyncMock(side_effect=run_computer_call),
            serialize_action=lambda action: vars(action),
            screenshot_output=lambda shot: {"type": "computer_screenshot", "image_url": shot},
        )
        capture = AsyncMock(side_effect=AssertionError("No real screenshot expected"))
        tracker = CostTracker()
        with patch("backend.agent.response_stream.settings.STREAM_RESPONSES", streaming):
            # Match planning's initial stream index, then let execution request
            # subsequent responses through its real follow-up/check paths.
            initial = await create_response(
                client, notify, iteration=ctx.iteration_offset + 1, model=strategy.model,
            )
            cancelled = await run_execution_phase(
                ctx, notify, client, object(), strategy, tracker,
                initial, lambda: False, capture,
            )

        self.assertFalse(cancelled)
        self.assertEqual(ctx.final_verdict, verdict)
        capture.assert_not_awaited()
        self.assertEqual(
            [call.args[2] for call in strategy.run_computer_call.await_args_list],
            action_iterations,
        )
        used_api = client.responses.stream if streaming else client.responses.create
        self.assertEqual(used_api.call_count, len(responses))
        unused_api = client.responses.create if streaming else client.responses.stream
        unused_api.assert_not_called()

        events = [(call.args[0], call.args[1]) for call in notify.await_args_list]
        expected_iterations = list(range(8, 8 + len(responses)))
        for completed_type, delta_type, expected_texts in (
            ("reasoning", "reasoning_delta", [r.output[0].summary[0].text for r in responses]),
            ("assistant_output", "assistant_output_delta", [r.output[1].content[0].text for r in responses]),
        ):
            with self.subTest(output=completed_type):
                completed = [data for kind, data in events if kind == completed_type]
                self.assertEqual([data["iteration"] for data in completed], expected_iterations)
                self.assertEqual([
                    "\n\n".join(data["messages"]) if completed_type == "reasoning" else data["text"]
                    for data in completed
                ], expected_texts)
                # Model the frontend's per-kind map: deltas open an iteration
                # entry and its completed event must consume that same entry.
                pending = {}
                for kind, data in events:
                    if kind == delta_type:
                        key = data["iteration"]
                        pending[key] = pending.get(key, "") + data["delta"]
                    elif kind == completed_type and streaming:
                        key = data["iteration"]
                        self.assertIn(key, pending)
                        self.assertEqual(pending.pop(key), expected_texts[key - 8])
                self.assertEqual(pending, {})
                if not streaming:
                    self.assertFalse(any(kind == delta_type for kind, _ in events))
        return ctx, tracker

    async def test_last_action_followup_is_finalized_and_accounted(self):
        for streaming in (True, False):
            with self.subTest(streaming=streaming):
                final = make_response(2, "OBSERVED_OUTCOME: Result visible\nFINAL_VERDICT: COMPLETE")
                final.usage = SimpleNamespace(input_tokens=11, output_tokens=7)
                ctx, tracker = await self.assert_alignment([
                    make_response(1, "Open the result", computer_call=True), final,
                ], streaming=streaming, verdict="COMPLETE", action_iterations=[8], max_iterations=1)
                self.assertEqual(ctx.successful_steps[0]["observed_outcome"], "Result visible")
                self.assertEqual(tracker.ai_total_input_tokens, 11)
                self.assertEqual(tracker.ai_total_output_tokens, 7)

    async def test_last_action_followup_cannot_execute_beyond_budget(self):
        for streaming in (True, False):
            with self.subTest(streaming=streaming):
                await self.assert_alignment([
                    make_response(1, "Open the result", computer_call=True),
                    make_response(2, "Another action needed", computer_call=True),
                ], streaming=streaming, verdict="BLOCKED", action_iterations=[8], max_iterations=1)

    async def test_computer_followup_stream_and_completed_outputs_align(self):
        for streaming in (True, False):
            with self.subTest(streaming=streaming):
                await self.assert_alignment([
                    make_response(1, "Open the result", computer_call=True),
                    make_response(2, "FINAL_VERDICT: COMPLETE"),
                ], streaming=streaming, verdict="COMPLETE", action_iterations=[8])

    async def test_completion_check_stream_and_completed_outputs_align(self):
        for streaming in (True, False):
            with self.subTest(streaming=streaming):
                await self.assert_alignment([
                    make_response(1, "The screen appears ready"),
                    make_response(2, "FINAL_VERDICT: COMPLETE"),
                ], streaming=streaming, verdict="COMPLETE", action_iterations=[])

    async def test_ambiguous_completion_check_outputs_align_before_safe_stop(self):
        for streaming in (True, False):
            with self.subTest(streaming=streaming):
                await self.assert_alignment([
                    make_response(1, "The screen appears ready"),
                    make_response(2, "The result is uncertain"),
                ], streaming=streaming, verdict="BLOCKED", action_iterations=[])

    async def test_completion_check_can_resume_actions_with_aligned_outputs(self):
        for streaming in (True, False):
            with self.subTest(streaming=streaming):
                await self.assert_alignment([
                    make_response(1, "The screen appears ready"),
                    make_response(2, "Open the result", computer_call=True),
                    make_response(3, "FINAL_VERDICT: COMPLETE"),
                ], streaming=streaming, verdict="COMPLETE", action_iterations=[9])


if __name__ == "__main__":
    unittest.main()
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.agent.cost_tracker import CostTracker
from backend.agent.execution_context import ExecutionContext
from backend.agent.phase_execution import run_execution_phase
from backend.agent.prompt.cua import CUA_SYSTEM_INSTRUCTIONS
from backend.agent.prompt.gpt54 import GPT54_SYSTEM_INSTRUCTIONS
from backend.agent.step_semantics import attach_observation, extract_action_semantics
from backend.agent.task_memory import coalesce_replay_steps


class StepSemanticsTests(unittest.TestCase):
    def test_extracts_explicit_fields_not_parent_or_future_plan(self):
        metadata = extract_action_semantics(
            'CURRENT_STEP: 2\n[Reasoning] Test search, navigation, and no-match behavior.\n'
            'ACTION_PURPOSE: Run the positive search\n'
            'EXPECTED_OUTCOME: Find Results shows Hello World in Program.cs\n'
            '[Next Actions] Click Find All.\n'
        )
        self.assertEqual(metadata, {
            "purpose": "Run the positive search", "purpose_source": "model_explicit",
            "expected_outcome": "Find Results shows Hello World in Program.cs",
        })

    def test_legacy_next_actions_does_not_invent_success_criteria(self):
        metadata = extract_action_semantics(
            '[Reasoning] Run a query, inspect results, then navigate.\n'
            '[Next Actions] Press Ctrl+Shift+F.\n'
        )
        self.assertEqual(metadata, {
            "purpose": "Press Ctrl+Shift+F.", "purpose_source": "next_actions",
        })
        self.assertEqual(extract_action_semantics('[Reasoning] Test Find in Files.'), {})

    def test_empty_and_markdown_fields_are_parsed_without_crossing_lines(self):
        metadata = extract_action_semantics(
            '**ACTION_PURPOSE:** Open Start\nEXPECTED_OUTCOME:\nCURRENT_STEP: 1\n'
        )
        self.assertEqual(metadata["purpose"], "Open Start")
        self.assertNotIn("expected_outcome", metadata)

    def test_mismatched_call_cannot_attach_observation(self):
        step = {"source_call_id": "call-1"}
        attach_observation(step,
            'OBSERVED_CALL_ID: call-other\nOBSERVED_OUTCOME: Wrong result\n'
            '[Step Verification] Also wrong\n', 'response-2')
        self.assertNotIn("observed_outcome", step)

    def test_backend_associates_observation_without_model_echoing_call_id(self):
        step = {"source_call_id": "actual-api-call"}
        attach_observation(step, 'OBSERVED_OUTCOME: Search dialog is visible', 'response-2')
        self.assertEqual(step["source_call_id"], "actual-api-call")
        self.assertEqual(step["observed_outcome"], "Search dialog is visible")
        self.assertEqual(step["observation_source"], "model_explicit")

    def test_legacy_verification_is_labelled_as_observation_not_expectation(self):
        step = {"source_call_id": "call-1"}
        attach_observation(step,
            '[Screen Analysis] Search results.\n[Step Verification] Positive search PASS.\n'
            'CURRENT_STEP: 2\n[Next Actions] Double-click result.\n', 'response-2')
        self.assertEqual(step["observed_outcome"], "Positive search PASS.")
        self.assertEqual(step["observation_source"], "step_verification")
        self.assertNotIn("expected_outcome", step)

    def test_both_model_families_receive_metadata_contract(self):
        for instructions in (CUA_SYSTEM_INSTRUCTIONS, GPT54_SYSTEM_INSTRUCTIONS):
            for field in ("ACTION_PURPOSE:", "EXPECTED_OUTCOME:", "OBSERVED_CALL_ID:", "OBSERVED_OUTCOME:"):
                self.assertIn(field, instructions)

    def test_recording_distinguishes_navigation_from_selection_in_both_models(self):
        for instructions in (CUA_SYSTEM_INSTRUCTIONS, GPT54_SYSTEM_INSTRUCTIONS):
            self.assertIn("minimum observable condition", instructions)
            self.assertIn("caret at the match or the matching text selected", instructions)
            self.assertIn("unless\nselection is explicitly part of the task", instructions)
            self.assertIn("A blinking caret is not a text selection", instructions)
            self.assertIn("report the unmet condition", instructions)

    def test_observed_caret_does_not_silently_rewrite_a_selection_requirement(self):
        step = {
            "source_call_id": "call-navigation",
            "expected_outcome": "Hello World is selected in the source editor.",
        }
        attach_observation(step,
            "OBSERVED_OUTCOME: The editor has focus with a caret at line 1, column 20.",
            "response-observation")
        self.assertEqual(step["expected_outcome"], "Hello World is selected in the source editor.")
        self.assertEqual(step["observed_outcome"],
                         "The editor has focus with a caret at line 1, column 20.")


class StepSemanticsExecutionTests(unittest.TestCase):
    def run_responses(self, texts_and_types):
        responses = []
        for index, (text, action_type) in enumerate(texts_and_types, 1):
            output = [SimpleNamespace(type="text", text=text)]
            if action_type:
                output.append(SimpleNamespace(
                    type="computer_call", call_id=f"call-{index}",
                    action=SimpleNamespace(type=action_type), pending_safety_checks=[],
                ))
            responses.append(SimpleNamespace(id=f"response-{index}", status="completed", usage=None, output=output))

        async def execute(call, executor, step_index, reason, *args):
            action_type = call.action.type
            success = action_type != "failed"
            return ({"success": success, "action_type": action_type, "detail": action_type},
                    "screen", call.action, reason)

        strategy = SimpleNamespace(
            model="test", system_instructions="instructions", tool_definitions=[], reasoning_param={},
            run_computer_call=execute, serialize_action=lambda action: vars(action),
            screenshot_output=lambda shot: {"type": "computer_screenshot", "image_url": shot},
        )
        ctx = ExecutionContext(task="Test search", optimized_task="1. Test Find in Files.",
                               max_iterations=len(responses), max_retries=1, mode="test")
        with patch("backend.agent.phase_execution.create_response", new=AsyncMock(
            side_effect=responses[1:],
        )) as create:
            asyncio.run(run_execution_phase(
                ctx, AsyncMock(), None, None, strategy, CostTracker(), responses[0],
                lambda: False, AsyncMock(return_value="screen"),
            ))
        return ctx, create

    def test_current_purpose_and_next_observation_bind_to_the_correct_call(self):
        ctx, create = self.run_responses([
            ('CURRENT_STEP: 1\nACTION_PURPOSE: Open search\nEXPECTED_OUTCOME: Search dialog visible', "keypress"),
            ('OBSERVED_CALL_ID: call-1\nOBSERVED_OUTCOME: Search dialog opened\nCURRENT_STEP: 1\n'
             'ACTION_PURPOSE: Enter positive query\nEXPECTED_OUTCOME: Hello World in query box', "type"),
            ('FINAL_VERDICT: COMPLETE\nOBSERVED_CALL_ID: call-2\n'
             'OBSERVED_OUTCOME: Hello World is visible in query box', None),
        ])
        steps = ctx.successful_steps
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0]["purpose"], "Open search")
        self.assertEqual(steps[0]["reason"], "Open search")
        self.assertEqual(steps[0]["observed_outcome"], "Search dialog opened")
        self.assertEqual(steps[0]["observation_response_id"], "response-2")
        self.assertEqual(steps[1]["purpose"], "Enter positive query")
        self.assertEqual(steps[1]["observed_outcome"], "Hello World is visible in query box")
        self.assertEqual(steps[1]["source_call_id"], "call-2")
        self.assertEqual(steps[1]["observation_response_id"], "response-3")
        self.assertEqual(steps[1]["test_step_description"], "Test Find in Files.")
        self.assertEqual(ctx.final_verdict, "COMPLETE")
        for index, call in enumerate(create.await_args_list, 1):
            self.assertEqual(len(call.kwargs["input"]), 1)
            self.assertEqual(call.kwargs["input"][0]["type"], "computer_call_output")
            self.assertEqual(call.kwargs["input"][0]["call_id"], f"call-{index}")

    def test_screenshot_and_failed_calls_cannot_steal_previous_observations(self):
        ctx, _ = self.run_responses([
            ('ACTION_PURPOSE: Open search\nEXPECTED_OUTCOME: Search dialog visible', "keypress"),
            ('OBSERVED_CALL_ID: call-1\nOBSERVED_OUTCOME: Search dialog visible', "screenshot"),
            ('OBSERVED_CALL_ID: call-2\nOBSERVED_OUTCOME: Screenshot only', "failed"),
            ('FINAL_VERDICT: COMPLETE\nOBSERVED_CALL_ID: call-3\nOBSERVED_OUTCOME: Failed action', None),
        ])
        stored = coalesce_replay_steps(ctx.successful_steps, ctx.optimized_task)
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["observed_outcome"], "Search dialog visible")
        self.assertEqual(stored[0]["source_call_id"], "call-1")

    def test_ambiguous_reply_consumes_pending_observation_only_once(self):
        ctx, _ = self.run_responses([
            ('ACTION_PURPOSE: Open search\nEXPECTED_OUTCOME: Search dialog visible', "keypress"),
            ('Reviewing the screen', None),
            ('FINAL_VERDICT: COMPLETE\nOBSERVED_CALL_ID: call-1\nOBSERVED_OUTCOME: Late summary', None),
        ])
        self.assertNotIn("observed_outcome", ctx.successful_steps[0])


if __name__ == "__main__":
    unittest.main()
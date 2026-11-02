import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.agent.execution_context import ExecutionContext
from backend.agent.phase_planning import build_task_context
from backend.agent.prompt.verify import step_verify_prompt
from backend.agent.replay import ReplayEngine
from backend.agent.task_memory import find_matching_task, save_replay_task


class ReplayStepSemanticsTests(unittest.TestCase):
    def make_replay(self, response=None, action_type="click"):
        self.create = AsyncMock(return_value=response)
        self.executor = SimpleNamespace(execute=AsyncMock(return_value={
            "success": True, "action_type": action_type, "detail": "Action performed",
        }))
        self.capture = AsyncMock(return_value="current-screen")
        return ReplayEngine(
            client=SimpleNamespace(responses=SimpleNamespace(create=self.create)),
            model="test", cost_input_per_m=1, cost_output_per_m=1,
            executor=self.executor, notify_fn=AsyncMock(), is_cancelled_fn=lambda: False,
            capture_screenshot=self.capture, verification_attempts=2, verification_delay_seconds=0,
        )

    def test_replay_uses_specific_purpose_and_condition_not_historical_success(self):
        replay = self.make_replay(SimpleNamespace(usage=None, output=[
            SimpleNamespace(type="message", content=[SimpleNamespace(text="YES: Program.cs contains Hello World.")]),
        ]))
        steps = [{
            "action_type": "click", "action_raw": {"type": "click", "x": 10, "y": 20},
            "reason": ['Test "Find in Files" tool.'],
            "purpose": "Run the positive query",
            "expected_outcome": "Find Results contains Hello World in Program.cs",
            "observed_outcome": "HISTORICAL RESULT: one match in the previous run",
        }]
        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
            result = asyncio.run(replay.replay_steps(steps))

        self.assertTrue(result["ok"])
        content = self.create.await_args.kwargs["input"][0]["content"]
        prompt = content[0]["text"]
        self.assertIn("Run the positive query", prompt)
        self.assertIn("Required observable outcome: Find Results contains Hello World in Program.cs", prompt)
        self.assertNotIn('Test "Find in Files" tool.', prompt)
        self.assertNotIn("HISTORICAL RESULT", prompt)
        self.assertIn("current-screen", content[1]["image_url"])

    def test_readiness_wait_retries_until_condition_visible_without_reexecuting(self):
        replay = self.make_replay(action_type="wait")
        replay.verify_step_with_ai = AsyncMock(side_effect=[
            {"success": False, "input_tokens": 1, "output_tokens": 1, "cost_usd": 0.1, "reply": "NO loading"},
            {"success": True, "input_tokens": 1, "output_tokens": 1, "cost_usd": 0.1, "reply": "YES editor ready"},
        ])
        step = {
            "action_type": "batch", "action_raw": {"type": "batch", "actions": [{"type": "wait"}]},
            "purpose": "Wait for solution loading", "expected_outcome": "Program.cs source is visible",
        }
        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
            result = asyncio.run(replay.replay_steps([step]))

        self.assertTrue(result["ok"])
        self.assertEqual(replay.verify_step_with_ai.await_count, 2)
        self.assertEqual(self.executor.execute.await_count, 1)
        self.assertEqual(self.capture.await_count, 2)
        self.assertAlmostEqual(result["total_cost_usd"], 0.2)
        self.assertEqual(replay.verify_step_with_ai.await_args.kwargs["expected_outcome"], "Program.cs source is visible")

    def test_legacy_wait_without_criterion_remains_compatible(self):
        replay = self.make_replay(action_type="wait")
        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
            result = asyncio.run(replay.replay_steps([{
                "action_type": "wait", "action_raw": {"type": "wait"}, "reason": "Wait",
            }]))
        self.assertTrue(result["ok"])
        self.create.assert_not_awaited()

    def test_empty_reply_retries_then_fails_instead_of_passing(self):
        replay = self.make_replay(SimpleNamespace(usage=None, output=[]))
        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
            result = asyncio.run(replay.replay_steps([{
                "action_type": "click", "action_raw": {"type": "click", "x": 10, "y": 20},
                "expected_outcome": "Search finished with zero matches",
            }]))
        self.assertFalse(result["ok"])
        self.assertEqual(result["failed_at"], 0)
        self.assertEqual(result["completed_steps"], [])
        self.assertEqual(self.create.await_count, 2)

    def test_nonaffirmative_or_malformed_reply_cannot_pass(self):
        for text in ("NO still loading", "UNKNOWN", "Yesterday it worked", "", "Cannot determine"):
            with self.subTest(text=text):
                replay = self.make_replay(SimpleNamespace(usage=None, output=[SimpleNamespace(type="text", text=text)]))
                result = asyncio.run(replay.verify_step_with_ai("screen", "Click", expected_outcome="Result visible"))
                self.assertFalse(result["success"])

    def test_prompt_covers_batches_waits_and_uncertainty(self):
        prompt = step_verify_prompt("Click then wait", "Run search", "Zero matches after search completes")
        self.assertIn("batch", prompt)
        self.assertIn("readiness condition", prompt)
        self.assertIn("still loading, unreadable, ambiguous", prompt)
        self.assertIn("CURRENT screenshot", prompt)

    def test_navigation_prompt_requires_match_location_not_just_any_caret(self):
        prompt = step_verify_prompt(
            "Double-click (253, 929)", "Navigate from the search result to its source.",
            "Program.cs receives focus at the Hello World match on line 1, "
            "with the caret at the match or the matching text selected.",
            'Please open Visual Studio and test "Find in Files" tool.',
        )
        self.assertIn("A caret at that match is sufficient", prompt)
        self.assertIn("do not add an extra text-selection condition", prompt)
        self.assertIn("a caret elsewhere", prompt)
        self.assertIn("Find Results pane is NOT sufficient", prompt)
        self.assertIn("CURRENT screenshot", prompt)

    def test_saved_navigation_sends_current_and_original_expected(self):
        task = 'Please open Visual Studio and test "Find in Files" tool.'
        expected = (
            "Program.cs receives focus at the Hello World match on line 1, "
            "with the caret at the match or the matching text selected."
        )
        step = {
            "step_index": 2,
            "action_type": "double_click",
            "action_raw": {"type": "double_click", "x": 253, "y": 929},
            "purpose": "Navigate from the search result to its source.",
            "expected_outcome": expected,
            "observed_outcome": "Program.cs has focus with the caret at the Hello World match on line 1.",
            "source_call_id": "call-navigation",
            "observation_response_id": "response-observation",
        }
        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "backend.agent.task_memory.MEMORY_FILE", str(Path(temp_dir) / "memory.json")
        ):
            save_replay_task(task, '1. Open Visual Studio.\n2. Test "Find in Files" tool.', [step], "shared")
            cached = find_matching_task(task, "shared")
        self.assertIsNotNone(cached)
        saved_step = cached["steps"][0]
        self.assertEqual(saved_step["expected_outcome"], step["observed_outcome"])
        self.assertEqual(saved_step["original_expected_outcome"], expected)
        self.assertEqual(saved_step["observed_outcome"], step["observed_outcome"])
        self.assertEqual(saved_step["action_raw"]["actions"], [step["action_raw"]])

        replay = self.make_replay(SimpleNamespace(usage=None, output=[SimpleNamespace(
            type="text", text="YES: Program.cs has focus with the caret at the Hello World match on line 1.",
        )]))
        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
            result = asyncio.run(replay.replay_steps(cached["steps"], task_description=task))
        self.assertTrue(result["ok"])
        prompt = self.create.await_args.kwargs["input"][0]["content"][0]["text"]
        self.assertIn(f"Required observable outcome: {step['observed_outcome']}", prompt)
        self.assertIn(task, prompt)
        self.assertIn(f"Original Expected (historical): {expected}", prompt)
        self.executor.execute.assert_awaited_once()

    def test_both_expectations_are_sent_on_every_verification_retry(self):
        replay = self.make_replay(SimpleNamespace(usage=None, output=[
            SimpleNamespace(type="text", text="NO: still loading"),
        ]))
        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
            result = asyncio.run(replay.replay_steps([{
                "action_type": "click", "action_raw": {"type": "click", "x": 10, "y": 20},
                "expected_outcome": "Updated result is visible",
                "original_expected_outcome": "Original result is visible",
                "observed_outcome": "UNRELATED OLD OBSERVATION",
            }]))
        self.assertFalse(result["ok"])
        self.assertEqual(self.create.await_count, 2)
        for call in self.create.await_args_list:
            prompt = call.kwargs["input"][0]["content"][0]["text"]
            self.assertIn("Required observable outcome: Updated result is visible", prompt)
            self.assertIn("Original Expected (historical): Original result is visible", prompt)
            self.assertNotIn("UNRELATED OLD OBSERVATION", prompt)

    def test_prompt_uses_history_as_reference_without_overriding_current_expected(self):
        prompt = step_verify_prompt(
            "Click", expected_outcome="Updated requirement",
            original_expected_outcome="Historical requirement",
        )
        self.assertIn("Required observable outcome: Updated requirement", prompt)
        self.assertIn("Original Expected (historical): Historical requirement", prompt)
        self.assertIn("current Expected takes precedence", prompt)
        self.assertIn("Use Original Expected to clarify", prompt)
        self.assertIn("Never assume success from a previous run", prompt)

    def test_empty_original_expected_omits_historical_section(self):
        for original in ("", "   "):
            with self.subTest(original=original):
                prompt = step_verify_prompt("Click", original_expected_outcome=original)
                self.assertNotIn("- Original Expected (historical):", prompt)

    def test_wait_with_only_original_expected_is_verified(self):
        replay = self.make_replay(SimpleNamespace(usage=None, output=[
            SimpleNamespace(type="text", text="YES: source editor is ready"),
        ]), action_type="wait")
        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
            result = asyncio.run(replay.replay_steps([{
                "action_type": "wait", "action_raw": {"type": "wait"},
                "original_expected_outcome": "Source editor is ready",
            }]))
        self.assertTrue(result["ok"])
        self.create.assert_awaited_once()
        prompt = self.create.await_args.kwargs["input"][0]["content"][0]["text"]
        self.assertIn("Original Expected (historical): Source editor is ready", prompt)

    def test_explicit_selection_requirement_stays_strict_despite_caret_observation(self):
        replay = self.make_replay(SimpleNamespace(usage=None, output=[SimpleNamespace(
            type="text", text="NO: only a caret is visible; the required source text is not selected.",
        )]))
        expected = "Hello World is selected in the source editor."
        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
            result = asyncio.run(replay.replay_steps([{
                "action_type": "double_click",
                "action_raw": {"type": "double_click", "x": 253, "y": 929},
                "purpose": "Select Hello World to replace it.",
                "expected_outcome": expected,
                "observed_outcome": "The editor has a caret at Hello World.",
            }], task_description="Select Hello World in the source editor."))
        self.assertFalse(result["ok"])
        self.assertEqual(result["completed_steps"], [])
        prompt = self.create.await_args.kwargs["input"][0]["content"][0]["text"]
        self.assertIn(f"Required observable outcome: {expected}", prompt)
        self.assertIn("a blinking caret alone is NOT selection", prompt)
        self.assertIn("specified range to be visibly selected in the correct editor", prompt)

    def test_resume_context_uses_local_purpose_and_expected_result(self):
        ctx = ExecutionContext(
            task="Test search", max_iterations=10, max_retries=1, mode="test",
            optimized_task="1. Launch.\n2. Test search.", iteration_offset=1,
            resume_from_failed_at=1,
            resume_failed_step={
                "test_step_indices": [2], "reason": ["Test search"],
                "purpose": "Run the negative query", "expected_outcome": "Zero matches shown",
            },
        )
        context, _ = build_task_context(ctx)
        self.assertIn("Run the negative query", context)
        self.assertIn("required observable outcome: Zero matches shown", context)


if __name__ == "__main__":
    unittest.main()
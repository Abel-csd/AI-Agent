import asyncio
import unittest
from types import SimpleNamespace

from backend.agent.cost_tracker import CostTracker
from backend.agent.execution_context import ExecutionContext
from backend.agent.phase_execution import (
    _parse_optimized_steps,
    _parse_response_output,
    _resolve_test_step,
    run_execution_phase,
)


OPTIMIZED_CASE = """1. Launch Visual Studio.
2. Enable "Show Horizontal scrollbar".
3. Check that Default is "Adjust according to available space".
15. Change the horizontal scroll bar location kind to "always show above the editor tray".
24. Change the horizontal scroll bar location kind to "always show in the editor tray".
"""


class StepReasonMappingTests(unittest.TestCase):
    def setUp(self):
        self.steps = _parse_optimized_steps(OPTIMIZED_CASE)

    def test_maps_declared_step_to_exact_optimized_text(self):
        self.assertEqual(
            _resolve_test_step(self.steps, "CURRENT_STEP: 3", 1),
            (3, 'Check that Default is "Adjust according to available space".'),
        )

    def test_repeated_actions_keep_the_same_test_step(self):
        first = _resolve_test_step(self.steps, "CURRENT_STEP: 1", 1)
        second = _resolve_test_step(self.steps, "CURRENT_STEP: 1\nContinue opening it", 2)
        self.assertEqual(first, second)

    def test_unknown_declared_step_uses_valid_fallback(self):
        self.assertEqual(
            _resolve_test_step(self.steps, "CURRENT_STEP: 999", 3),
            (3, 'Check that Default is "Adjust according to available space".'),
        )

    def test_response_status_includes_ai_call_sequence(self):
        response = SimpleNamespace(status="completed", usage=None, output=[])

        lines = _parse_response_output(
            response,
            CostTracker(),
            SimpleNamespace(),
            action_index=3,
        )

        self.assertEqual(lines[0], "Status: Action 3 completed")

    def test_execution_stores_test_step_instead_of_action_description(self):
        class FakeStrategy:
            async def run_computer_call(self, *args):
                action = SimpleNamespace(type="click", x=555, y=349)
                return (
                    {"success": True, "action_type": "click", "detail": "Click (555, 349)"},
                    "screenshot",
                    action,
                    args[3],
                )

            def serialize_action(self, action):
                return {"type": action.type, "x": action.x, "y": action.y}

            def screenshot_output(self, screenshot_b64):
                return {"type": "input_image", "image_url": screenshot_b64}

        response = SimpleNamespace(
            id="response-1",
            status="completed",
            usage=None,
            output=[
                SimpleNamespace(type="text", text="CURRENT_STEP: 3"),
                SimpleNamespace(
                    type="computer_call",
                    call_id="call-1",
                    action=SimpleNamespace(type="click", x=555, y=349),
                    pending_safety_checks=[],
                ),
            ],
        )
        ctx = ExecutionContext(
            task=OPTIMIZED_CASE,
            optimized_task=OPTIMIZED_CASE,
            max_iterations=1,
            max_retries=1,
            mode="test",
        )

        async def notify(_message_type, _data):
            return None

        async def capture(_width, _height):
            return "screenshot"

        cancellation_checks = iter((False, True))

        asyncio.run(run_execution_phase(
            ctx,
            notify,
            client=None,
            executor=None,
            strategy=FakeStrategy(),
            cost_tracker=CostTracker(),
            initial_response=response,
            is_cancelled_fn=lambda: next(cancellation_checks),
            capture_screenshot=capture,
        ))

        self.assertEqual(ctx.successful_steps[0]["step_index"], 3)
        self.assertEqual(
            ctx.successful_steps[0]["reason"],
            'Check that Default is "Adjust according to available space".',
        )


if __name__ == "__main__":
    unittest.main()
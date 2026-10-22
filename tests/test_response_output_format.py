import asyncio
import re
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from backend.agent.cost_tracker import CostTracker
from backend.agent.phase_execution import _parse_response_output


class ResponseOutputFormatTests(unittest.TestCase):
    def test_running_total_matches_current_cost_including_analysis_and_replay(self):
        for replay_cost in (0, 0.0004):
            with self.subTest(replay_cost=replay_cost):
                tracker = CostTracker()
                tracker.add_replay({"total_cost_usd": replay_cost})
                tracker.add_analysis({"cost_usd": 0.000123})
                response = SimpleNamespace(
                    status="completed",
                    usage=SimpleNamespace(
                        input_tokens=100, output_tokens=10,
                        input_tokens_details=SimpleNamespace(cached_tokens=60, cache_creation_tokens=30),
                    ),
                    output=[],
                )
                strategy = SimpleNamespace(
                    model="test-model",
                    cost_input_per_m=10, cost_output_per_m=50,
                    cost_cached_input_per_m=1, cost_cache_write_per_m=12.5,
                )
                for action_index in (1, 2):
                    lines = _parse_response_output(response, tracker, strategy, action_index)
                    notify = AsyncMock()
                    asyncio.run(tracker.emit_current_cost(notify))
                    current_cost = notify.await_args.args[1]["current_cost_usd"]
                    self.assertAlmostEqual(current_cost, replay_cost + 0.000123 + action_index * 0.001035)
                    self.assertIn(f"[running total: ${current_cost:.6f}]", lines[0])
                    self.assertIn("total=110 ($0.001035)", lines[0])

    def test_response_items_do_not_include_internal_indices(self):
        response = SimpleNamespace(
            status="completed",
            usage=None,
            output=[
                SimpleNamespace(type="text", text="Done"),
                SimpleNamespace(
                    type="reasoning",
                    summary=[SimpleNamespace(text="Check the result")],
                ),
                SimpleNamespace(type="computer_call", action=None),
                SimpleNamespace(
                    type="message",
                    content=[SimpleNamespace(type="output_text", text="Nested text")],
                ),
            ],
        )

        lines = _parse_response_output(response, Mock(), Mock(), action_index=1)

        self.assertFalse(any(re.match(r"^\[\d+\]", line) for line in lines))
        self.assertIn("📝 AI says: Done", lines)
        self.assertIn("💭 AI thinking:", lines)
        self.assertIn("🖥️ computer_call: (no action)", lines)
        self.assertIn("📝 AI says: Nested text", lines)

    def test_reasoning_can_be_excluded_from_activity_output(self):
        response = SimpleNamespace(
            status="completed",
            usage=None,
            output=[
                SimpleNamespace(type="text", text="Done"),
                SimpleNamespace(
                    type="reasoning",
                    summary=[SimpleNamespace(text="Check the result")],
                ),
            ],
        )

        lines = _parse_response_output(
            response,
            Mock(),
            Mock(),
            action_index=1,
            include_reasoning=False,
        )

        self.assertIn("📝 AI says: Done", lines)
        self.assertFalse(any("AI thinking" in line for line in lines))
        self.assertFalse(any("Check the result" in line for line in lines))

    def test_assistant_text_can_be_excluded_from_activity_output(self):
        response = SimpleNamespace(
            status="completed",
            usage=None,
            output=[
                SimpleNamespace(type="text", text="Top-level text"),
                SimpleNamespace(
                    type="message",
                    content=[SimpleNamespace(type="output_text", text="Nested text")],
                ),
            ],
        )

        lines = _parse_response_output(
            response,
            Mock(),
            Mock(),
            action_index=1,
            include_assistant_text=False,
        )

        self.assertFalse(any("AI says" in line for line in lines))
        self.assertFalse(any("Top-level text" in line for line in lines))
        self.assertFalse(any("Nested text" in line for line in lines))


if __name__ == "__main__":
    unittest.main()
import re
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from backend.agent.phase_execution import _parse_response_output


class ResponseOutputFormatTests(unittest.TestCase):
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
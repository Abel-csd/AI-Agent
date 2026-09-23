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


if __name__ == "__main__":
    unittest.main()
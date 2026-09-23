import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.agent.model_strategy import GPTComputerStrategy


class ModelAction:
    def __init__(self, **values):
        self.values = values

    def model_dump(self, exclude_none=False):
        if exclude_none:
            return {key: value for key, value in self.values.items() if value is not None}
        return self.values.copy()


class GPTComputerStrategyActionTests(unittest.TestCase):
    def test_pydantic_style_actions_are_normalized_before_filtering(self):
        strategy = object.__new__(GPTComputerStrategy)
        computer_call = SimpleNamespace(actions=[
            ModelAction(type="screenshot"),
            ModelAction(type="click", x=12, y=34, button="left"),
        ])

        class Executor:
            def __init__(self):
                self.actions = []

            async def execute(self, action):
                self.actions.append(action)
                return {"success": True, "action_type": action.type, "detail": "clicked"}

        executor = Executor()

        async def notify(_message_type, _data):
            return None

        async def capture(_width, _height):
            return "screenshot-data"

        with patch("backend.agent.model_strategy.asyncio.sleep", new=AsyncMock()):
            result = asyncio.run(strategy.run_computer_call(
                computer_call,
                executor,
                1,
                "",
                1,
                notify,
                lambda: False,
                capture,
            ))

        action_result, screenshot, stored_action, reason = result
        self.assertEqual(action_result["action_type"], "click")
        self.assertEqual(screenshot, "screenshot-data")
        self.assertEqual([action.type for action in executor.actions], ["click"])
        self.assertEqual(stored_action.type, "batch")
        self.assertEqual(stored_action.actions, [
            {"type": "click", "x": 12, "y": 34, "button": "left"},
        ])
        self.assertIn("Click (12, 34)", reason)


if __name__ == "__main__":
    unittest.main()
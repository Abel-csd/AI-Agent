import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend.agent.action_library import ActionExecutor
from backend.api.websocket import _normalise_manual_action


class ManualPointerSafetyTests(unittest.TestCase):
    def test_all_manual_pointer_actions_are_tagged(self):
        actions = [
            {"type": "click", "x": 0, "y": 0},
            {"type": "double_click", "x": 0, "y": 0},
            {"type": "move", "x": 0, "y": 0},
            {"type": "drag", "start_x": 0, "start_y": 0, "end_x": 100, "end_y": 100},
            {"type": "scroll", "x": 0, "y": 0, "scroll_x": 0, "scroll_y": 120},
        ]

        for action in actions:
            with self.subTest(action=action["type"]):
                self.assertTrue(_normalise_manual_action(action)["_manual"])

    def test_manual_click_stays_out_of_physical_screen_corners(self):
        executor = ActionExecutor(
            display_width=1920,
            display_height=1080,
            monitor_width=1366,
            monitor_height=768,
        )

        with (
            patch("backend.agent.action_library.pyautogui.click") as click,
            patch("backend.agent.action_library.time.sleep"),
        ):
            executor._handle_click(SimpleNamespace(x=0, y=0, type="click", _manual=True))
            executor._handle_click(SimpleNamespace(x=1919, y=1079, type="click", _manual=True))

        self.assertEqual(click.call_args_list[0].args[:2], (1, 1))
        self.assertEqual(click.call_args_list[1].args[:2], (1364, 766))


if __name__ == "__main__":
    unittest.main()
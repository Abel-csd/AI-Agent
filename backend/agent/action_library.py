"""
Action Library module
Implements native OS-level UI operations using pyautogui + mss,
without requiring Playwright or any browser automation tools.
"""

import asyncio
import time
from enum import Enum
from typing import Optional

import pyautogui

# Disable pyautogui safety pause to improve speed (adjust as needed)
pyautogui.PAUSE = 0.3
# Enable failsafe: moving the mouse to the top-left corner (0,0) triggers an exception
pyautogui.FAILSAFE = True


# ────────────────────────────── Key Mapping ──────────────────────────────
# Model-returned key names from computer-use-preview → pyautogui accepted key names
KEY_MAPPING = {
    "/": "slash", "\\": "backslash",
    "alt": "alt", "arrowdown": "down", "arrowleft": "left",
    "arrowright": "right", "arrowup": "up", "backspace": "backspace",
    "ctrl": "ctrl", "control": "ctrl", "delete": "delete",
    "enter": "enter", "return": "enter",
    "esc": "escape", "escape": "escape",
    "shift": "shift", "space": "space", "tab": "tab",
    "win": "win", "cmd": "win", "super": "win", "meta": "win",
    "option": "alt",
    "capslock": "capslock",
    "f1": "f1", "f2": "f2", "f3": "f3", "f4": "f4",
    "f5": "f5", "f6": "f6", "f7": "f7", "f8": "f8",
    "f9": "f9", "f10": "f10", "f11": "f11", "f12": "f12",
    "home": "home", "end": "end",
    "pageup": "pageup", "pagedown": "pagedown",
    "insert": "insert",
}


# ────────────────────────────── Action Type Enum ──────────────────────────────
class ActionType(str, Enum):
    CLICK = "click"
    DOUBLE_CLICK = "double_click"
    DRAG = "drag"
    KEYPRESS = "keypress"
    MOVE = "move"
    SCROLL = "scroll"
    TYPE = "type"
    WAIT = "wait"


# ────────────────────────────── Action Descriptions (for AI understanding) ──────────────────────────────
ACTION_DESCRIPTIONS = {
    ActionType.CLICK: {
        "name": "click",
        "description": "Click at the specified screen coordinates",
        "parameters": {
            "x": "int - X coordinate to click",
            "y": "int - Y coordinate to click",
            "button": "str - mouse button: left / right / middle",
        },
    },
    ActionType.DOUBLE_CLICK: {
        "name": "double_click",
        "description": "Double-click at the specified screen coordinates",
        "parameters": {
            "x": "int - X coordinate",
            "y": "int - Y coordinate",
        },
    },
    ActionType.DRAG: {
        "name": "drag",
        "description": "Drag from start point to end point",
        "parameters": {
            "start_x": "int - Start X",
            "start_y": "int - Start Y",
            "end_x": "int - End X",
            "end_y": "int - End Y",
        },
    },
    ActionType.KEYPRESS: {
        "name": "keypress",
        "description": "Press one or more keys (supports combinations like Ctrl+C)",
        "parameters": {
            "keys": "list[str] - list of keys, e.g. ['ctrl', 'c']",
        },
    },
    ActionType.MOVE: {
        "name": "move",
        "description": "Move the mouse to the specified coordinates",
        "parameters": {
            "x": "int - Target X",
            "y": "int - Target Y",
        },
    },
    ActionType.SCROLL: {
        "name": "scroll",
        "description": "Scroll at the specified position",
        "parameters": {
            "x": "int - Scroll position X",
            "y": "int - Scroll position Y",
            "scroll_x": "int - Horizontal scroll amount (positive=right, negative=left)",
            "scroll_y": "int - Vertical scroll amount (positive=down, negative=up, unit: pixels)",
        },
    },
    ActionType.TYPE: {
        "name": "type",
        "description": "Type text at the current focus position",
        "parameters": {
            "text": "str - Text to type",
        },
    },
    ActionType.WAIT: {
        "name": "wait",
        "description": "Wait for the specified number of milliseconds",
        "parameters": {
            "ms": "int - Wait duration (milliseconds)",
        },
    },
}


# ────────────────────────────── Coordinate Validation ──────────────────────────────
def validate_coordinates(x: int, y: int, width: int, height: int) -> tuple[int, int]:
    """Ensure coordinates are within the display bounds"""
    return max(0, min(x, width)), max(0, min(y, height))


# ────────────────────────────── Action Executor ──────────────────────────────
class ActionExecutor:
    """
    Converts action objects returned by the computer-use-preview model
    into native OS-level mouse/keyboard operations and executes them.
    Uses pyautogui to control the mouse and keyboard.

    Supports multi-monitor setups: scales model coordinates to the primary
    monitor's actual resolution and adds the primary monitor's offset within
    the virtual screen, ensuring all operations target only the primary screen.
    """

    def __init__(
        self,
        display_width: int = 1920,
        display_height: int = 1080,
        monitor_left: int = 0,
        monitor_top: int = 0,
        monitor_width: int = 0,
        monitor_height: int = 0,
    ):
        self.display_width = display_width
        self.display_height = display_height
        # Primary monitor offset within the virtual screen and actual resolution
        self.monitor_left = monitor_left
        self.monitor_top = monitor_top
        self.monitor_width = monitor_width or display_width
        self.monitor_height = monitor_height or display_height

    def _to_screen_coords(self, x: int, y: int, safe_margin: int = 0) -> tuple[int, int]:
        """
        Convert model-returned coordinates (display_width x display_height space)
        to actual screen coordinates (primary monitor offset + scaling).
        """
        # Scale: model coords → actual monitor pixels
        actual_x = int(x * self.monitor_width / self.display_width)
        actual_y = int(y * self.monitor_height / self.display_height)
        # Add primary monitor offset
        screen_x = self.monitor_left + actual_x
        screen_y = self.monitor_top + actual_y
        # Manual control stays one physical pixel away from PyAutoGUI's fail-safe corners.
        margin_x = min(max(0, safe_margin), max(0, (self.monitor_width - 1) // 2))
        margin_y = min(max(0, safe_margin), max(0, (self.monitor_height - 1) // 2))
        screen_x = max(
            self.monitor_left + margin_x,
            min(screen_x, self.monitor_left + self.monitor_width - 1 - margin_x),
        )
        screen_y = max(
            self.monitor_top + margin_y,
            min(screen_y, self.monitor_top + self.monitor_height - 1 - margin_y),
        )
        return screen_x, screen_y

    async def execute(self, action) -> dict:
        """
        Execute a single action and return the result.

        Parameters
        ----------
        action : action object returned by computer-use-preview (or SimpleNamespace)

        Returns
        -------
        dict  {"success": bool, "action_type": str, "detail": str}
        """
        action_type = action.type
        handler = getattr(self, f"_handle_{action_type}", None)

        if handler is None:
            return {
                "success": False,
                "action_type": action_type,
                "detail": f"Unsupported action type: {action_type}",
            }

        try:
            # pyautogui is a synchronous library; run it in a thread pool to avoid blocking the event loop
            detail = await asyncio.get_event_loop().run_in_executor(
                None, handler, action
            )
            return {"success": True, "action_type": action_type, "detail": detail}
        except Exception as e:
            return {"success": False, "action_type": action_type, "detail": str(e)}

    # ──────────── Concrete action handlers (synchronous methods, run in thread pool) ────────────

    def _handle_click(self, action) -> str:
        button = getattr(action, "button", "left")
        margin = 1 if getattr(action, "_manual", False) else 0
        x, y = self._to_screen_coords(action.x, action.y, safe_margin=margin)
        btn = {"left": "left", "right": "right", "middle": "middle"}.get(button, "left")
        pyautogui.click(x, y, button=btn)
        time.sleep(0.3)
        return f"Click ({action.x}, {action.y})→screen({x}, {y}), button={btn}"

    def _handle_double_click(self, action) -> str:
        margin = 1 if getattr(action, "_manual", False) else 0
        x, y = self._to_screen_coords(action.x, action.y, safe_margin=margin)
        pyautogui.doubleClick(x, y)
        time.sleep(0.3)
        return f"Double-click ({action.x}, {action.y})→screen({x}, {y})"

    def _handle_drag(self, action) -> str:
        # computer-use-preview returns drag as a `path` array of {x, y} points.
        # Fall back to start_x/y + end_x/y for legacy / replayed steps.
        path = getattr(action, "path", None)
        if path and len(path) >= 2:
            def _pt(p):
                return (p["x"], p["y"]) if isinstance(p, dict) else (p.x, p.y)
            points = [_pt(p) for p in path]
        else:
            sx = getattr(action, "start_x", None)
            sy = getattr(action, "start_y", None)
            ex = getattr(action, "end_x", None)
            ey = getattr(action, "end_y", None)
            if any(v is None for v in (sx, sy, ex, ey)):
                raise ValueError(
                    f"Drag action missing coordinates: path={path}, "
                    f"start=({sx},{sy}), end=({ex},{ey})"
                )
            points = [(sx, sy), (ex, ey)]

        # Convert all points to screen coordinates
        margin = 1 if getattr(action, "_manual", False) else 0
        screen_points = [self._to_screen_coords(x, y, safe_margin=margin) for x, y in points]

        # Execute drag along the path
        pyautogui.moveTo(*screen_points[0], duration=0.2)
        pyautogui.mouseDown()
        for pt in screen_points[1:]:
            pyautogui.moveTo(*pt, duration=0.3)
        pyautogui.mouseUp()

        sx_m, sy_m = points[0]
        ex_m, ey_m = points[-1]
        sx_s, sy_s = screen_points[0]
        ex_s, ey_s = screen_points[-1]
        return f"Drag ({sx_m},{sy_m})→({ex_m},{ey_m}) screen({sx_s},{sy_s})→({ex_s},{ey_s})"

    def _handle_keypress(self, action) -> str:
        keys = getattr(action, "keys", [])
        mapped = [KEY_MAPPING.get(k.lower(), k.lower()) for k in keys]

        if len(mapped) > 1:
            # Combination keys (e.g. Ctrl+C)
            pyautogui.hotkey(*mapped)
        else:
            for k in mapped:
                pyautogui.press(k)
        return f"Keypress {keys}"

    def _handle_move(self, action) -> str:
        manual = getattr(action, "_manual", False)
        x, y = self._to_screen_coords(action.x, action.y, safe_margin=1 if manual else 0)
        if manual:
            pyautogui.moveTo(x, y, duration=0, _pause=False)
        else:
            pyautogui.moveTo(x, y, duration=0.2)
        return f"Move mouse to ({action.x}, {action.y})→screen({x}, {y})"

    def _handle_scroll(self, action) -> str:
        scroll_x = getattr(action, "scroll_x", 0)
        scroll_y = getattr(action, "scroll_y", 0)
        manual = getattr(action, "_manual", False)
        x, y = self._to_screen_coords(action.x, action.y, safe_margin=1 if manual else 0)

        # Move mouse to the specified position first
        pyautogui.moveTo(x, y, duration=0 if manual else 0.1, _pause=not manual)

        # pyautogui.scroll: positive=scroll up, negative=scroll down
        # computer-use model: scroll_y positive=down, negative=up → invert, and convert pixels to "clicks" (~120px each)
        if scroll_y != 0:
            clicks = -int(scroll_y / 120) if abs(scroll_y) >= 120 else (-1 if scroll_y > 0 else 1)
            pyautogui.scroll(clicks, _pause=not manual)
        if scroll_x != 0:
            hclicks = int(scroll_x / 120) if abs(scroll_x) >= 120 else (1 if scroll_x > 0 else -1)
            pyautogui.hscroll(hclicks, _pause=not manual)

        return f"Scroll ({scroll_x}, {scroll_y}) @ ({x}, {y})"

    def _handle_type(self, action) -> str:
        text = getattr(action, "text", "")
        try:
            if text.isascii():
                pyautogui.write(text, interval=0.02)
            else:
                # Use clipboard paste for non-ASCII text (e.g. Chinese characters)
                import pyperclip
                pyperclip.copy(text)
                pyautogui.hotkey("ctrl", "v")
                time.sleep(0.2)
        except Exception:
            import pyperclip
            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.2)
        return f"Type text: {text[:50]}{'...' if len(text) > 50 else ''}"

    def _handle_wait(self, action) -> str:
        ms = getattr(action, "ms", 1000)
        time.sleep(ms / 1000)
        return f"Wait {ms}ms"


def get_action_library_summary() -> str:
    """Return a text summary of the action library, usable as part of the system prompt sent to the AI."""
    lines = ["Available actions:"]
    for act_type, info in ACTION_DESCRIPTIONS.items():
        params_desc = ", ".join(
            f"{k}: {v}" for k, v in info["parameters"].items()
        )
        lines.append(f"  - {info['name']}: {info['description']}  Parameters: {params_desc or 'none'}")
    return "\n".join(lines)

"""
Action serialization and human-readable description helpers.
These are pure-function utilities shared by the agent execution loop
and the replay/verification pipeline.
"""


def action_to_dict(action) -> dict:
    """Serialize a model-returned action object to a plain dict (for storage and replay)."""
    result = {"type": action.type}
    for attr in (
        "x", "y", "button", "keys", "text", "ms",
        "scroll_x", "scroll_y", "start_x", "start_y", "end_x", "end_y",
    ):
        val = getattr(action, attr, None)
        if val is not None:
            result[attr] = val
    return result


def describe_action(action) -> str:
    """Translate an action object into a human-readable English description."""
    t = action.type
    if t == "click":
        btn = getattr(action, "button", "left")
        return f"Click ({getattr(action, 'x', '?')}, {getattr(action, 'y', '?')}) [{btn} button]"
    elif t == "double_click":
        return f"Double-click ({getattr(action, 'x', '?')}, {getattr(action, 'y', '?')})"
    elif t == "type":
        text = getattr(action, "text", "")
        preview = text[:30] + "..." if len(text) > 30 else text
        return f'Type text: "{preview}"'
    elif t == "keypress":
        keys = getattr(action, "keys", [])
        return f"Keypress: {' + '.join(keys)}"
    elif t == "scroll":
        sx = getattr(action, "scroll_x", 0)
        sy = getattr(action, "scroll_y", 0)
        return f"Scroll ({getattr(action, 'x', '?')}, {getattr(action, 'y', '?')}) dx={sx} dy={sy}"
    elif t == "drag":
        return (
            f"Drag ({getattr(action, 'start_x', '?')}, {getattr(action, 'start_y', '?')}) → "
            f"({getattr(action, 'end_x', '?')}, {getattr(action, 'end_y', '?')})"
        )
    elif t == "move":
        return f"Move mouse to ({getattr(action, 'x', '?')}, {getattr(action, 'y', '?')})"
    elif t == "wait":
        ms = (
            getattr(action, "ms", None)
            or getattr(action, "duration", None)
            or getattr(action, "time", None)
        )
        return f"Wait {ms}ms" if ms else "Wait"
    elif t == "screenshot":
        return "Request screenshot"
    else:
        return f"{t} (unknown action type)"

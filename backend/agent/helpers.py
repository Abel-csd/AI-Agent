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
    # path array used by drag actions (computer-use-preview native format)
    path = getattr(action, "path", None)
    if path is not None:
        result["path"] = [
            {"x": p["x"], "y": p["y"]} if isinstance(p, dict) else {"x": p.x, "y": p.y}
            for p in path
        ]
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
        path = getattr(action, "path", None)
        if path and len(path) >= 2:
            def _pt(p):
                return (p["x"], p["y"]) if isinstance(p, dict) else (p.x, p.y)
            sx, sy = _pt(path[0])
            ex, ey = _pt(path[-1])
            mid = f" → … ({len(path)-2} mid-points)" if len(path) > 2 else ""
            return f"Drag ({sx}, {sy}) → ({ex}, {ey}){mid}"
        # Legacy fallback for start_x/y + end_x/y
        sx = getattr(action, "start_x", None)
        sy = getattr(action, "start_y", None)
        ex = getattr(action, "end_x", None)
        ey = getattr(action, "end_y", None)
        return (
            f"Drag ({sx}, {sy}) → ({ex}, {ey})"
            if all(v is not None for v in (sx, sy, ex, ey))
            else "Drag (coordinates unavailable)"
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

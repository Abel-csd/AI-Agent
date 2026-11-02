"""
Pydantic data models
"""

import math

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from typing import Annotated


class TeamCreateRequest(BaseModel):
    """A new collaboration team."""
    name: str = Field(..., min_length=1, max_length=100, description="Team display name")


class TestCaseCreateRequest(BaseModel):
    """A test case manually added to a team."""
    task_description: str = Field(..., min_length=1, max_length=10000, description="Test case instructions")


class TestCaseUpdateRequest(BaseModel):
    """Updated instructions and an optional external case ID."""
    task_description: str = Field(..., min_length=1, max_length=10000, description="Test case instructions")
    test_case_id: str | None = Field(default=None, max_length=200, description="Omit to preserve the ID; empty to clear it")


def validate_execution_action(action: dict) -> dict:
    """Validate replay inputs, ignoring inapplicable legacy null fields and normalizing waits."""
    if not isinstance(action, dict):
        raise ValueError("Action must be an object")
    action = dict(action)
    action_type = action.get("type")
    if action_type == "batch":
        actions = action.get("actions")
        if set(action) != {"type", "actions"} or not isinstance(actions, list) or not 1 <= len(actions) <= 100:
            raise ValueError("Batch must contain 1 to 100 actions")
        if any(not isinstance(item, dict) or item.get("type") == "batch" for item in actions):
            raise ValueError("Nested batches are not supported")
        return {"type": "batch", "actions": [validate_execution_action(item) for item in actions]}
    fields = {
        "click": {"x", "y", "button"}, "double_click": {"x", "y"},
        "move": {"x", "y"}, "type": {"text"}, "keypress": {"keys"},
        "scroll": {"x", "y", "scroll_x", "scroll_y"},
        "drag": {"path", "start_x", "start_y", "end_x", "end_y"},
        "wait": {"ms", "duration", "time"},
    }
    if not isinstance(action_type, str) or action_type not in fields:
        raise ValueError("Unsupported action or parameters")
    legacy_fields = set().union(*fields.values()) - fields[action_type]
    action = {name: value for name, value in action.items()
              if name not in legacy_fields or value is not None}
    if set(action) - fields[action_type] - {"type"}:
        raise ValueError("Unsupported action or parameters")
    required = {
        "click": {"x", "y"}, "double_click": {"x", "y"}, "move": {"x", "y"},
        "type": {"text"}, "keypress": {"keys"}, "scroll": {"x", "y"},
    }.get(action_type, set())
    if not required <= set(action):
        raise ValueError("Missing action parameters")
    for name in fields[action_type] & {"x", "y", "scroll_x", "scroll_y", "start_x", "start_y", "end_x", "end_y"}:
        if name in action and type(action[name]) is not int:
            raise ValueError("Coordinates and scroll amounts must be integers")
    if "button" in action and action["button"] not in ("left", "right", "middle"):
        raise ValueError("Invalid mouse button")
    if action_type == "type" and not isinstance(action["text"], str):
        raise ValueError("Text must be a string")
    if action_type == "keypress":
        keys = action["keys"]
        if not isinstance(keys, list) or not 1 <= len(keys) <= 32 or any(not isinstance(key, str) or not key.strip() for key in keys):
            raise ValueError("Keys must be nonempty strings")
    if action_type == "drag":
        if "path" in action:
            path = action["path"]
            if not isinstance(path, list) or not 2 <= len(path) <= 1000:
                raise ValueError("Drag path must contain 2 to 1000 points")
            if any(not isinstance(point, dict) or set(point) != {"x", "y"} or any(type(value) is not int for value in point.values()) for point in path):
                raise ValueError("Invalid drag path coordinates")
        elif not {"start_x", "start_y", "end_x", "end_y"} <= set(action):
            raise ValueError("Missing drag coordinates")
    if action_type == "wait":
        for name in ("ms", "duration", "time"):
            if name in action and (type(action[name]) not in (int, float) or (type(action[name]) is float and not math.isfinite(action[name])) or action[name] < 0):
                raise ValueError("Wait duration must be a finite nonnegative number")
        duration = next((action[name] for name in ("ms", "duration", "time") if name in action), 1000)
        action = {"type": "wait", "ms": duration}
    return action


class ExecutionStepUpdateRequest(BaseModel):
    """Complete editable step contents with optimistic concurrency control."""
    model_config = ConfigDict(strict=True, extra="forbid")

    revision: str
    purpose: str
    reason: list[str]
    action_detail: str
    action_raw: dict
    expected_outcome: str
    observed_outcome: str
    test_step_description: str
    test_step_indices: list[Annotated[StrictInt, Field(gt=0)]]

    @field_validator("action_raw")
    @classmethod
    def validate_action(cls, value: dict) -> dict:
        return validate_execution_action(value)

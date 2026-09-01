"""
Pydantic data models
"""

from pydantic import BaseModel, Field
from typing import Any, Optional
from enum import Enum


class TaskRequest(BaseModel):
    """Task request submitted by the user"""
    task: str = Field(..., description="Task description the user wants to execute")
    max_iterations: int = Field(default=30, ge=1, le=100, description="Maximum number of iterations")
    max_retries: int = Field(default=3, ge=1, le=10, description="Maximum retries per step")


class TeamCreateRequest(BaseModel):
    """A new collaboration team."""
    name: str = Field(..., min_length=1, max_length=100, description="Team display name")


class TestCaseCreateRequest(BaseModel):
    """A test case manually added to a team."""
    task_description: str = Field(..., min_length=1, max_length=10000, description="Test case instructions")


class TestCaseUpdateRequest(BaseModel):
    """An updated test case description."""
    task_description: str = Field(..., min_length=1, max_length=10000, description="Test case instructions")


class TaskStatus(str, Enum):
    PENDING = "pending"
    PLANNING = "planning"
    EXECUTING = "executing"
    STEP_SUCCESS = "step_success"
    STEP_FAILED = "step_failed"
    RETRYING = "retrying"
    REPLAYING = "replaying"
    COMPLETED = "completed"
    FAILED = "failed"
    CACHED_HIT = "cached_hit"


class StepResult(BaseModel):
    """Single step execution result"""
    step_index: int
    action_type: str
    action_detail: str
    success: bool
    screenshot_base64: Optional[str] = None


class WSMessage(BaseModel):
    """WebSocket message format"""
    type: str  # status / step / screenshot / error / complete / cached_steps
    data: dict = {}


class AgentRegistration(BaseModel):
    """Action Agent registration payload."""
    agent_id: str = Field(..., min_length=1)
    host: str = Field(..., min_length=1)
    port: int = Field(..., ge=1, le=65535)
    meta: dict[str, Any] = Field(default_factory=dict)
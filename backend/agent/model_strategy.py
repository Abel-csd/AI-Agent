"""
Model strategy pattern: encapsulates all model-mode-specific behavior.

Adding a new model only requires:
  1. Subclassing ModelStrategy and implementing its abstract members.
  2. Registering the subclass in create_model_strategy().

No changes needed in core.py, phase_execution.py, or phase_planning.py.
"""

import asyncio
import logging
from abc import ABC, abstractmethod
from types import SimpleNamespace
from typing import Callable

from backend.config import settings
from backend.agent.client import create_openai_client
from backend.agent.screenshot import take_screenshot
from backend.agent.action_serializer import action_to_dict, describe_action
from backend.agent.prompt import CUA_SYSTEM_INSTRUCTIONS, GPT54_SYSTEM_INSTRUCTIONS

logger = logging.getLogger(__name__)


# ──────────────────────── Abstract base ──────────────────────────────

class ModelStrategy(ABC):
    """
    Encapsulates everything that differs between model modes:
      - Client / model / pricing configuration.
      - Tool definitions and reasoning parameters.
      - Action extraction and execution pipeline.
      - Screenshot output format for follow-up requests.
    """

    # ── Configuration ──────────────────────────────────────

    @property
    @abstractmethod
    def client(self):
        """Authenticated AsyncAzureOpenAI client."""

    @property
    @abstractmethod
    def model(self) -> str:
        """Model deployment name."""

    @property
    @abstractmethod
    def mode_label(self) -> str:
        """Human-readable label for logging (e.g. 'CUA (o3)')."""

    @property
    @abstractmethod
    def tool_definitions(self) -> list:
        """Tool schema list passed to the API."""

    @property
    @abstractmethod
    def reasoning_param(self) -> dict:
        """Reasoning configuration dict passed to the API."""

    @property
    @abstractmethod
    def cost_input_per_m(self) -> float:
        """USD cost per 1 million input tokens."""

    @property
    @abstractmethod
    def cost_output_per_m(self) -> float:
        """USD cost per 1 million output tokens."""

    # ── Action pipeline ────────────────────────────────────

    @abstractmethod
    async def run_computer_call(
        self,
        computer_call,
        executor,
        step_index: int,
        action_reason: str,
        max_retries: int,
        notify_fn: Callable,
        is_cancelled_fn: Callable,
    ) -> tuple:
        """
        Full action extraction → execution → screenshot pipeline.

        Parameters
        ----------
        computer_call   : computer_call item from the model response
        executor        : ActionExecutor instance
        step_index      : 1-based step number for notifications
        action_reason   : reasoning text; strategy falls back to action_desc if empty
        max_retries     : max retry attempts (used by CUA)
        notify_fn       : async (msg_type, data) status callback
        is_cancelled_fn : zero-argument cancellation poll

        Returns
        -------
        (action_result, screenshot_b64, action_for_storage, effective_reason)
          action_result is None when cancelled.
        """

    # ── API request helpers ────────────────────────────────

    @abstractmethod
    def screenshot_output(self, screenshot_b64: str) -> dict:
        """Build the screenshot item for the next computer_call_output request."""

    @property
    @abstractmethod
    def system_instructions(self) -> str:
        """System instructions string passed to the API for this model."""

    @abstractmethod
    def serialize_action(self, action) -> dict:
        """Serialize an action object to a plain dict for step storage."""


# ──────────────────────── CUA strategy ───────────────────────────────

class CUAStrategy(ModelStrategy):
    """Strategy for the computer-use-preview (CUA) model."""

    def __init__(self):
        self._client = create_openai_client()

    @property
    def client(self):
        return self._client

    @property
    def model(self) -> str:
        return settings.CUA_MODEL

    @property
    def mode_label(self) -> str:
        return f"CUA ({settings.CUA_MODEL})"

    @property
    def tool_definitions(self) -> list:
        return [{
            "type": "computer_use_preview",
            "display_width": settings.DISPLAY_WIDTH,
            "display_height": settings.DISPLAY_HEIGHT,
            "environment": settings.ENVIRONMENT,
        }]

    @property
    def reasoning_param(self) -> dict:
        return {"generate_summary": "concise"}

    @property
    def cost_input_per_m(self) -> float:
        return settings.CUA_COST_INPUT_PER_M

    @property
    def cost_output_per_m(self) -> float:
        return settings.CUA_COST_OUTPUT_PER_M

    async def run_computer_call(
        self, computer_call, executor, step_index, action_reason,
        max_retries, notify_fn, is_cancelled_fn,
    ):
        action = computer_call.action
        action_desc = describe_action(action)
        effective_reason = action_reason or action_desc
        await notify_fn("ai_message", {"messages": [f"🎯 AI decided action: {action_desc}"]})

        action_result = None
        screenshot_b64 = ""
        for retry in range(max_retries):
            if is_cancelled_fn():
                return None, "", action, effective_reason

            action_result = await executor.execute(action)
            if action.type != "wait":
                await asyncio.sleep(1.0)
            screenshot_b64 = await take_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)

            await notify_fn("step", {
                "step_index": step_index,
                "action_type": action_result["action_type"],
                "action_detail": action_result["detail"],
                "success": action_result["success"],
                "retry": retry,
                "screenshot": screenshot_b64,
                "is_replay": False,
                "reason": effective_reason,
            })
            verify_icon = "✅" if action_result["success"] else "❌"
            await notify_fn("ai_message", {"messages": [
                f"{verify_icon} Action verified: {action_result['action_type']} - "
                f"{'success' if action_result['success'] else 'failed'}",
                "📸 Post-execution screenshot captured, sending to AI for next step analysis",
            ]})
            if action_result["success"]:
                break
            await notify_fn("status", {
                "status": "retrying",
                "step_index": step_index,
                "retry": retry + 1,
            })

        return action_result, screenshot_b64, action, effective_reason

    def screenshot_output(self, screenshot_b64: str) -> dict:
        return {"type": "input_image", "image_url": f"data:image/png;base64,{screenshot_b64}"}

    @property
    def system_instructions(self) -> str:
        return CUA_SYSTEM_INSTRUCTIONS

    def serialize_action(self, action) -> dict:
        return action_to_dict(action)


# ──────────────────────── GPT-5.4 strategy ───────────────────────────

class GPT54Strategy(ModelStrategy):
    """Strategy for the GPT-5.4 (gpt54) model."""

    def __init__(self):
        self._client = create_openai_client(api_version=settings.GPT54_API_VERSION)

    @property
    def client(self):
        return self._client

    @property
    def model(self) -> str:
        return settings.GPT54_MODEL

    @property
    def mode_label(self) -> str:
        return f"GPT-5.4 ({settings.GPT54_MODEL})"

    @property
    def tool_definitions(self) -> list:
        return [{"type": "computer"}]

    @property
    def reasoning_param(self) -> dict:
        return {"effort": settings.GPT54_REASONING_EFFORT, "summary": "concise"}

    @property
    def cost_input_per_m(self) -> float:
        return settings.GPT54_COST_INPUT_PER_M

    @property
    def cost_output_per_m(self) -> float:
        return settings.GPT54_COST_OUTPUT_PER_M

    async def run_computer_call(
        self, computer_call, executor, step_index, action_reason,
        max_retries, notify_fn, is_cancelled_fn,
    ):
        if is_cancelled_fn():
            return None, "", SimpleNamespace(type="screenshot"), action_reason

        actions_batch = getattr(computer_call, "actions", []) or []
        # Newer OpenAI SDK versions return typed objects such as Screenshot,
        # Click and Type instead of dictionaries.  Keep compatibility with
        # both response shapes and never call dict.get() on an SDK object.
        normalized_actions = [
            SimpleNamespace(**action) if isinstance(action, dict) else action
            for action in actions_batch
        ]
        real_actions = [
            action for action in normalized_actions
            if getattr(action, "type", None) != "screenshot"
        ]
        if real_actions:
            action_desc = " → ".join(describe_action(action) for action in real_actions)
        else:
            action_desc = "screenshot"

        effective_reason = action_reason or action_desc
        await notify_fn("ai_message", {"messages": [f"🎯 AI decided action: {action_desc}"]})

        action_result = None
        last_action = SimpleNamespace(type="screenshot")
        for _a in real_actions:
            _res = await executor.execute(_a)
            if _a.type != "wait":
                await asyncio.sleep(0.5)
            action_result = _res
            last_action = _a

        if action_result is None:
            action_result = {"success": True, "action_type": "screenshot", "detail": "screenshot"}

        await asyncio.sleep(1.0)
        screenshot_b64 = await take_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)

        await notify_fn("step", {
            "step_index": step_index,
            "action_type": action_result["action_type"],
            "action_detail": action_result["detail"],
            "success": action_result["success"],
            "retry": 0,
            "screenshot": screenshot_b64,
            "is_replay": False,
            "reason": effective_reason,
        })
        verify_icon = "✅" if action_result["success"] else "❌"
        await notify_fn("ai_message", {"messages": [
            f"{verify_icon} Action batch: {action_result['action_type']} - "
            f"{'success' if action_result['success'] else 'failed'}",
            "📸 Post-execution screenshot captured, sending to AI for next step analysis",
        ]})

        return action_result, screenshot_b64, last_action, effective_reason

    def screenshot_output(self, screenshot_b64: str) -> dict:
        return {
            "type": "computer_screenshot",
            "image_url": f"data:image/png;base64,{screenshot_b64}",
            "detail": "original",
        }

    @property
    def system_instructions(self) -> str:
        return GPT54_SYSTEM_INSTRUCTIONS

    def serialize_action(self, action) -> dict:
        return vars(action)


# ──────────────────────── Factory ────────────────────────────────────

def create_model_strategy(mode: str) -> ModelStrategy:
    """
    Return the ModelStrategy for the given mode string.

    Parameters
    ----------
    mode : "cua" or "gpt54"
    """
    if mode == "gpt54":
        return GPT54Strategy()
    return CUAStrategy()

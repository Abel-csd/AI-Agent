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
from typing import Awaitable, Callable

from backend.config import settings
from backend.agent.client import create_custom_client, create_openai_client
from backend.agent.model_store import resolve_model
from backend.agent.screenshot import take_screenshot
from backend.agent.action_serializer import action_to_dict, describe_action
from backend.agent.prompt import CUA_SYSTEM_INSTRUCTIONS, GPT54_SYSTEM_INSTRUCTIONS

logger = logging.getLogger(__name__)


def _action_as_dict(action) -> dict:
    if isinstance(action, dict):
        return action.copy()
    model_dump = getattr(action, "model_dump", None)
    if callable(model_dump):
        return model_dump(exclude_none=True)
    return action_to_dict(action)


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

    @property
    def cost_cached_input_per_m(self) -> float:
        """USD cost per 1 million cached input tokens."""
        return self.cost_input_per_m

    @property
    def cost_cache_write_per_m(self) -> float:
        """USD cost per 1 million cache-write tokens."""
        return self.cost_input_per_m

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
        capture_screenshot: Callable[[int, int], Awaitable[str]],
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

    def __init__(self, config: dict | None = None):
        self._config = config or {}
        self._client = create_custom_client(config) if config else create_openai_client()

    @property
    def client(self):
        return self._client

    @property
    def model(self) -> str:
        return self._config.get("model", settings.CUA_MODEL)

    @property
    def mode_label(self) -> str:
        return f"{self._config.get('name', 'CUA')} ({self.model})"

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
        return self._config.get("cost_input_per_m", settings.CUA_COST_INPUT_PER_M)

    @property
    def cost_output_per_m(self) -> float:
        return self._config.get("cost_output_per_m", settings.CUA_COST_OUTPUT_PER_M)

    @property
    def cost_cached_input_per_m(self) -> float:
        return self._config.get("cost_cached_input_per_m", self.cost_input_per_m)

    @property
    def cost_cache_write_per_m(self) -> float:
        return self._config.get("cost_cache_write_per_m", self.cost_input_per_m)

    async def run_computer_call(
        self, computer_call, executor, step_index, action_reason,
        max_retries, notify_fn, is_cancelled_fn, capture_screenshot,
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
            screenshot_b64 = await capture_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)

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


# ──────────────────────── GPT computer strategies ───────────────────

class GPTComputerStrategy(ModelStrategy):
    """Shared strategy for GPT deployments that expose the computer tool."""

    def __init__(
        self,
        *,
        model: str,
        label: str,
        api_version: str,
        reasoning_effort: str,
        cost_input_per_m: float,
        cost_cached_input_per_m: float = 0.0,
        cost_cache_write_per_m: float = 0.0,
        cost_output_per_m: float,
        client=None,
    ):
        self._model = model
        self._label = label
        self._reasoning_effort = reasoning_effort
        self._cost_input_per_m = cost_input_per_m
        self._cost_cached_input_per_m = cost_cached_input_per_m
        self._cost_cache_write_per_m = cost_cache_write_per_m
        self._cost_output_per_m = cost_output_per_m
        self._client = client if client is not None else create_openai_client(api_version=api_version)

    @property
    def client(self):
        return self._client

    @property
    def model(self) -> str:
        return self._model

    @property
    def mode_label(self) -> str:
        return f"{self._label} ({self._model})"

    @property
    def tool_definitions(self) -> list:
        return [{"type": "computer"}]

    @property
    def reasoning_param(self) -> dict:
        return {"effort": self._reasoning_effort, "summary": "concise"}

    @property
    def cost_input_per_m(self) -> float:
        return self._cost_input_per_m

    @property
    def cost_output_per_m(self) -> float:
        return self._cost_output_per_m

    @property
    def cost_cached_input_per_m(self) -> float:
        return self._cost_cached_input_per_m

    @property
    def cost_cache_write_per_m(self) -> float:
        return self._cost_cache_write_per_m

    async def run_computer_call(
        self, computer_call, executor, step_index, action_reason,
        max_retries, notify_fn, is_cancelled_fn, capture_screenshot,
    ):
        if is_cancelled_fn():
            return None, "", SimpleNamespace(type="screenshot"), action_reason

        actions_batch = [
            _action_as_dict(action)
            for action in (getattr(computer_call, "actions", []) or [])
        ]
        real_actions = [a for a in actions_batch if a.get("type") != "screenshot"]
        if real_actions:
            _ns_actions = [SimpleNamespace(**a) for a in real_actions]
            action_desc = " → ".join(describe_action(a) for a in _ns_actions)
        else:
            action_desc = "screenshot"

        effective_reason = action_reason or action_desc
        await notify_fn("ai_message", {"messages": [f"🎯 AI decided action: {action_desc}"]})

        action_result = None
        last_action = SimpleNamespace(type="screenshot")
        for _a in (SimpleNamespace(**a) for a in actions_batch if a.get("type") != "screenshot"):
            _res = await executor.execute(_a)
            if _a.type != "wait":
                await asyncio.sleep(0.5)
            action_result = _res
            last_action = _a

        if action_result is None:
            action_result = {"success": True, "action_type": "screenshot", "detail": "screenshot"}

        await asyncio.sleep(1.0)
        screenshot_b64 = await capture_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)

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

        action_for_storage = (
            SimpleNamespace(type="batch", actions=real_actions)
            if real_actions
            else last_action
        )
        return action_result, screenshot_b64, action_for_storage, effective_reason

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


class GPT54Strategy(GPTComputerStrategy):
    """Strategy for the GPT-5.4 (gpt54) model."""

    def __init__(self):
        super().__init__(
            model=settings.GPT54_MODEL,
            label="GPT-5.4",
            api_version=settings.GPT54_API_VERSION,
            reasoning_effort=settings.GPT54_REASONING_EFFORT,
            cost_input_per_m=settings.GPT54_COST_INPUT_PER_M,
            cost_cached_input_per_m=settings.GPT54_COST_INPUT_PER_M,
            cost_cache_write_per_m=settings.GPT54_COST_INPUT_PER_M,
            cost_output_per_m=settings.GPT54_COST_OUTPUT_PER_M,
        )


# ──────────────────────── Factory ────────────────────────────────────

def create_model_strategy(mode: str) -> ModelStrategy:
    """
    Return the ModelStrategy for the given mode string.

    Parameters
    ----------
    mode : registered model mode from the Agent model selector
    """
    normalized_mode = mode.strip().lower()
    custom = resolve_model(normalized_mode)
    if custom is not None:
        if custom["protocol"] == "cua":
            return CUAStrategy(config=custom)
        return GPTComputerStrategy(
            model=custom["model"], label=custom["name"],
            api_version=custom["api_version"], reasoning_effort=custom["reasoning_effort"],
            cost_input_per_m=custom["cost_input_per_m"],
            cost_cached_input_per_m=custom["cost_cached_input_per_m"],
            cost_cache_write_per_m=custom["cost_cache_write_per_m"],
            cost_output_per_m=custom["cost_output_per_m"],
            client=create_custom_client(custom),
        )
    if normalized_mode == "cua":
        return CUAStrategy()
    if normalized_mode == "gpt54":
        return GPT54Strategy()

    model_configs = {
        "gpt5.6luna": (
            settings.GPT56_LUNA_MODEL, "GPT-5.6 Luna", settings.GPT56_LUNA_API_VERSION,
            settings.GPT56_LUNA_REASONING_EFFORT, settings.GPT56_LUNA_CONTEXT_TIER,
            "GPT56_LUNA",
        ),
        "gpt5.6terra": (
            settings.GPT56_TERRA_MODEL, "GPT-5.6 Terra", settings.GPT56_TERRA_API_VERSION,
            settings.GPT56_TERRA_REASONING_EFFORT, settings.GPT56_TERRA_CONTEXT_TIER,
            "GPT56_TERRA",
        ),
        "gpt5.6sol": (
            settings.GPT56_SOL_MODEL, "GPT-5.6 Sol", settings.GPT56_SOL_API_VERSION,
            settings.GPT56_SOL_REASONING_EFFORT, settings.GPT56_SOL_CONTEXT_TIER,
            "GPT56_SOL",
        ),
        "gpt6astra": (
            settings.GPT6_ASTRA_MODEL, "GPT-6 Astra", settings.GPT6_ASTRA_API_VERSION,
            settings.GPT6_ASTRA_REASONING_EFFORT, settings.GPT6_ASTRA_CONTEXT_TIER,
            "GPT6_ASTRA",
        ),
    }
    config = model_configs.get(normalized_mode)
    if config is None:
        supported = ", ".join(("cua", "gpt54", *model_configs))
        raise ValueError(f"Unsupported model mode '{mode}'. Supported modes: {supported}")

    model, label, api_version, effort, context_tier, setting_prefix = config
    if context_tier not in {"short", "long"}:
        raise ValueError(f"Invalid context tier '{context_tier}' for {mode}; use 'short' or 'long'")
    price_prefix = f"{setting_prefix}_{context_tier.upper()}_COST"
    return GPTComputerStrategy(
        model=model,
        label=f"{label} {context_tier} context",
        api_version=api_version,
        reasoning_effort=effort,
        cost_input_per_m=getattr(settings, f"{price_prefix}_INPUT_PER_M"),
        cost_cached_input_per_m=getattr(settings, f"{price_prefix}_CACHED_INPUT_PER_M"),
        cost_cache_write_per_m=getattr(settings, f"{price_prefix}_CACHE_WRITE_PER_M"),
        cost_output_per_m=getattr(settings, f"{price_prefix}_OUTPUT_PER_M"),
    )

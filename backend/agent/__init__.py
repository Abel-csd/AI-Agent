# AI Agent package — public surface
from backend.agent.core import ComputerUseAgent
from backend.agent.client import create_openai_client
from backend.agent.screenshot import take_screenshot, get_primary_monitor_info
from backend.agent.action_serializer import action_to_dict, describe_action
from backend.agent.prompt import CUA_SYSTEM_INSTRUCTIONS, GPT54_SYSTEM_INSTRUCTIONS
from backend.agent.replay import ReplayEngine

__all__ = [
    "ComputerUseAgent",
    "create_openai_client",
    "take_screenshot",
    "get_primary_monitor_info",
    "action_to_dict",
    "describe_action",
    "CUA_SYSTEM_INSTRUCTIONS",
    "GPT54_SYSTEM_INSTRUCTIONS",
    "ReplayEngine",
]

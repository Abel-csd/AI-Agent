"""
Configuration module
"""

import json
import os
import logging
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)


def _load_response_chain_max_images() -> int:
    """Leave headroom below Azure's 50-image request limit; never disable rotation."""
    try:
        return max(1, min(45, int(os.getenv("RESPONSE_CHAIN_MAX_IMAGES", "40"))))
    except ValueError:
        logger.warning("Invalid RESPONSE_CHAIN_MAX_IMAGES; using 40")
        return 40


def _load_ice_servers() -> list[dict]:
    """Parse browser/worker RTCIceServer entries from a JSON environment variable."""
    raw = os.getenv(
        "WEBRTC_ICE_SERVERS",
        '[{"urls":"stun:stun.cloudflare.com:3478"}]',
    )
    try:
        value = json.loads(raw)
        if not isinstance(value, list):
            raise ValueError("expected a JSON array")
        return [
            {
                "urls": item["urls"],
                **({"username": str(item["username"])} if item.get("username") is not None else {}),
                **({"credential": str(item["credential"])} if item.get("credential") is not None else {}),
            }
            for item in value
            if isinstance(item, dict) and item.get("urls")
        ]
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        logger.warning("Ignoring invalid WEBRTC_ICE_SERVERS: %s", exc)
        return []


class Settings:
    # ────────── Azure OpenAI ──────────
    AZURE_OPENAI_ENDPOINT: str = os.getenv("AZURE_OPENAI_ENDPOINT", "")
    AZURE_OPENAI_API_KEY: str = os.getenv("AZURE_OPENAI_API_KEY", "")
    STREAM_RESPONSES: bool = os.getenv("STREAM_RESPONSES", "true").lower() not in {"0", "false", "no", "off"}
    RESPONSE_STREAM_IDLE_TIMEOUT_SECONDS: float = float(
        os.getenv("RESPONSE_STREAM_IDLE_TIMEOUT_SECONDS", "120")
    )
    RESPONSE_CHAIN_MAX_IMAGES: int = _load_response_chain_max_images()
    CUA_MODEL: str = os.getenv("CUA_MODEL", "computer-use-preview")
    CUA_API_VERSION: str = os.getenv("CUA_API_VERSION", "2024-12-01-preview")
    # Pricing for the CUA model (USD per 1 million tokens)
    CUA_COST_INPUT_PER_M: float = float(os.getenv("CUA_COST_INPUT_PER_M", "3.0"))
    CUA_COST_OUTPUT_PER_M: float = float(os.getenv("CUA_COST_OUTPUT_PER_M", "12.0"))

    # ────────── Main model selection ──────────
    MODEL_MODE: str = os.getenv("MODEL_MODE", "cua")

    # GPT-5.4 settings (used when MODEL_MODE="gpt54")
    GPT54_MODEL: str = os.getenv("GPT54_MODEL", "gpt-5.4")
    GPT54_API_VERSION: str = os.getenv("GPT54_API_VERSION", "2025-04-01-preview")
    # Reasoning effort for gpt-5.4: "low" / "medium" / "high"
    GPT54_REASONING_EFFORT: str = os.getenv("GPT54_REASONING_EFFORT", "medium")
    # Pricing for gpt-5.4 (USD per 1 million tokens)
    GPT54_COST_INPUT_PER_M: float = float(os.getenv("GPT54_COST_INPUT_PER_M", "2.5"))
    GPT54_COST_OUTPUT_PER_M: float = float(os.getenv("GPT54_COST_OUTPUT_PER_M", "15.0"))

    # GPT-5.6 Luna settings (Azure deployment name defaults to the user-created name)
    GPT56_LUNA_MODEL: str = os.getenv("GPT56_LUNA_MODEL", "gpt-5.6-luna")
    GPT56_LUNA_API_VERSION: str = os.getenv("GPT56_LUNA_API_VERSION", GPT54_API_VERSION)
    GPT56_LUNA_REASONING_EFFORT: str = os.getenv("GPT56_LUNA_REASONING_EFFORT", "medium")
    GPT56_LUNA_CONTEXT_TIER: str = os.getenv("GPT56_LUNA_CONTEXT_TIER", "short").lower()
    GPT56_LUNA_SHORT_COST_INPUT_PER_M: float = 0.20
    GPT56_LUNA_SHORT_COST_CACHED_INPUT_PER_M: float = 0.02
    GPT56_LUNA_SHORT_COST_CACHE_WRITE_PER_M: float = 0.25
    GPT56_LUNA_SHORT_COST_OUTPUT_PER_M: float = 1.20
    GPT56_LUNA_LONG_COST_INPUT_PER_M: float = 0.40
    GPT56_LUNA_LONG_COST_CACHED_INPUT_PER_M: float = 0.04
    GPT56_LUNA_LONG_COST_CACHE_WRITE_PER_M: float = 0.50
    GPT56_LUNA_LONG_COST_OUTPUT_PER_M: float = 1.80

    # GPT-5.6 Terra settings
    GPT56_TERRA_MODEL: str = os.getenv("GPT56_TERRA_MODEL", "gpt-5.6-terra")
    GPT56_TERRA_API_VERSION: str = os.getenv("GPT56_TERRA_API_VERSION", GPT54_API_VERSION)
    GPT56_TERRA_REASONING_EFFORT: str = os.getenv("GPT56_TERRA_REASONING_EFFORT", "medium")
    GPT56_TERRA_CONTEXT_TIER: str = os.getenv("GPT56_TERRA_CONTEXT_TIER", "short").lower()
    GPT56_TERRA_SHORT_COST_INPUT_PER_M: float = 2.00
    GPT56_TERRA_SHORT_COST_CACHED_INPUT_PER_M: float = 0.20
    GPT56_TERRA_SHORT_COST_CACHE_WRITE_PER_M: float = 2.50
    GPT56_TERRA_SHORT_COST_OUTPUT_PER_M: float = 12.00
    GPT56_TERRA_LONG_COST_INPUT_PER_M: float = 4.00
    GPT56_TERRA_LONG_COST_CACHED_INPUT_PER_M: float = 0.40
    GPT56_TERRA_LONG_COST_CACHE_WRITE_PER_M: float = 5.00
    GPT56_TERRA_LONG_COST_OUTPUT_PER_M: float = 18.00

    # GPT-5.6 Sol settings
    GPT56_SOL_MODEL: str = os.getenv("GPT56_SOL_MODEL", "gpt-5.6-sol")
    GPT56_SOL_API_VERSION: str = os.getenv("GPT56_SOL_API_VERSION", GPT54_API_VERSION)
    GPT56_SOL_REASONING_EFFORT: str = os.getenv("GPT56_SOL_REASONING_EFFORT", "medium")
    GPT56_SOL_CONTEXT_TIER: str = os.getenv("GPT56_SOL_CONTEXT_TIER", "short").lower()
    GPT56_SOL_SHORT_COST_INPUT_PER_M: float = 5.00
    GPT56_SOL_SHORT_COST_CACHED_INPUT_PER_M: float = 0.50
    GPT56_SOL_SHORT_COST_CACHE_WRITE_PER_M: float = 6.25
    GPT56_SOL_SHORT_COST_OUTPUT_PER_M: float = 30.00
    GPT56_SOL_LONG_COST_INPUT_PER_M: float = 10.00
    GPT56_SOL_LONG_COST_CACHED_INPUT_PER_M: float = 1.00
    GPT56_SOL_LONG_COST_CACHE_WRITE_PER_M: float = 12.50
    GPT56_SOL_LONG_COST_OUTPUT_PER_M: float = 45.00

    # GPT-6 Astra settings
    GPT6_ASTRA_MODEL: str = os.getenv("GPT6_ASTRA_MODEL", "gpt-6-astra")
    GPT6_ASTRA_API_VERSION: str = os.getenv("GPT6_ASTRA_API_VERSION", GPT54_API_VERSION)
    GPT6_ASTRA_REASONING_EFFORT: str = os.getenv("GPT6_ASTRA_REASONING_EFFORT", "medium")
    GPT6_ASTRA_CONTEXT_TIER: str = os.getenv("GPT6_ASTRA_CONTEXT_TIER", "short").lower()
    GPT6_ASTRA_SHORT_COST_INPUT_PER_M: float = 10.00
    GPT6_ASTRA_SHORT_COST_CACHED_INPUT_PER_M: float = 1.00
    GPT6_ASTRA_SHORT_COST_CACHE_WRITE_PER_M: float = 12.50
    GPT6_ASTRA_SHORT_COST_OUTPUT_PER_M: float = 50.00
    GPT6_ASTRA_LONG_COST_INPUT_PER_M: float = 20.00
    GPT6_ASTRA_LONG_COST_CACHED_INPUT_PER_M: float = 2.00
    GPT6_ASTRA_LONG_COST_CACHE_WRITE_PER_M: float = 25.00
    GPT6_ASTRA_LONG_COST_OUTPUT_PER_M: float = 75.00

    # ────────── Auth method: "key" or "aad" (Azure AD / DefaultAzureCredential) ──────────
    AUTH_METHOD: str = os.getenv("AUTH_METHOD", "key")

    # ────────── Screen & Environment ──────────
    # Screenshot size sent to the model (actual screen will be scaled to this size)
    DISPLAY_WIDTH: int = int(os.getenv("DISPLAY_WIDTH", "1920"))
    DISPLAY_HEIGHT: int = int(os.getenv("DISPLAY_HEIGHT", "1080"))
    # computer-use environment type: windows / mac / ubuntu / browser
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "windows")

    # Primary monitor index for mss (1-based, default 1)
    PRIMARY_MONITOR_INDEX: int = int(os.getenv("PRIMARY_MONITOR_INDEX", "1"))

    # ────────── Agent ──────────
    MAX_ITERATIONS: int = int(os.getenv("MAX_ITERATIONS", "30"))  # Max iterations per task
    MAX_RETRIES_PER_STEP: int = int(os.getenv("MAX_RETRIES_PER_STEP", "3"))  # Max retries per step

    # ────────── Server ──────────
    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = int(os.getenv("PORT", "8000"))

    # ────────── Remote desktop workers ──────────
    # Configure a long, random shared secret before exposing the controller.
    WORKER_TOKEN: str = os.getenv("WORKER_TOKEN", "")
    # JSON array of standard RTCIceServer objects. Defaults to STUN for VM/NAT peers.
    WEBRTC_ICE_SERVERS: list[dict] = _load_ice_servers()


settings = Settings()

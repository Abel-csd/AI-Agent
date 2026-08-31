"""
Configuration module
"""

import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    # ────────── Azure OpenAI ──────────
    AZURE_OPENAI_ENDPOINT: str = os.getenv("AZURE_OPENAI_ENDPOINT", "")
    AZURE_OPENAI_API_KEY: str = os.getenv("AZURE_OPENAI_API_KEY", "")
    CUA_MODEL: str = os.getenv("CUA_MODEL", "computer-use-preview")
    CUA_API_VERSION: str = os.getenv("CUA_API_VERSION", "2024-12-01-preview")
    # Pricing for the CUA model (USD per 1 million tokens)
    CUA_COST_INPUT_PER_M: float = float(os.getenv("CUA_COST_INPUT_PER_M", "3.0"))
    CUA_COST_OUTPUT_PER_M: float = float(os.getenv("CUA_COST_OUTPUT_PER_M", "12.0"))

    # ────────── Model mode: "cua" (computer-use-preview) or "gpt54" (gpt-5.4) ──────────
    MODEL_MODE: str = os.getenv("MODEL_MODE", "cua")

    # GPT-5.4 settings (used when MODEL_MODE="gpt54")
    GPT54_MODEL: str = os.getenv("GPT54_MODEL", "gpt-5.4")
    GPT54_API_VERSION: str = os.getenv("GPT54_API_VERSION", "2025-04-01-preview")
    # Reasoning effort for gpt-5.4: "low" / "medium" / "high"
    GPT54_REASONING_EFFORT: str = os.getenv("GPT54_REASONING_EFFORT", "medium")
    # Pricing for gpt-5.4 (USD per 1 million tokens)
    GPT54_COST_INPUT_PER_M: float = float(os.getenv("GPT54_COST_INPUT_PER_M", "2.5"))
    GPT54_COST_OUTPUT_PER_M: float = float(os.getenv("GPT54_COST_OUTPUT_PER_M", "15.0"))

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


settings = Settings()

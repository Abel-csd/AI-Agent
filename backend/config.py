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
    AZURE_OPENAI_MODEL: str = os.getenv("AZURE_OPENAI_MODEL", "computer-use-preview")
    AZURE_OPENAI_API_VERSION: str = os.getenv("AZURE_OPENAI_API_VERSION", "2024-12-01-preview")
    # Pricing for the main agent model (USD per 1 million tokens)
    AGENT_COST_INPUT_PER_M: float = float(os.getenv("AGENT_COST_INPUT_PER_M", "3.0"))
    AGENT_COST_OUTPUT_PER_M: float = float(os.getenv("AGENT_COST_OUTPUT_PER_M", "12.0"))

    # Vision model used for lightweight step-verification (must support image inputs, e.g. gpt-4o)
    VISION_MODEL: str = os.getenv("VISION_MODEL", "gpt-4o")
    # Pricing for the vision model (USD per 1 million tokens)
    VISION_COST_INPUT_PER_M: float = float(os.getenv("VISION_COST_INPUT_PER_M", "2.5"))
    VISION_COST_OUTPUT_PER_M: float = float(os.getenv("VISION_COST_OUTPUT_PER_M", "10.0"))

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
    # Comma-separated list of allowed CORS origins.
    # Use "*" to allow all (default, suitable for local / trusted networks).
    # For production, set to the frontend origin, e.g.:
    #   CORS_ORIGINS=http://frontend-host:3000,https://app.example.com
    CORS_ORIGINS: list = [
        o.strip()
        for o in os.getenv("CORS_ORIGINS", "*").split(",")
        if o.strip()
    ]


settings = Settings()

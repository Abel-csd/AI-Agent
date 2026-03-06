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

    # ────────── Auth method: "key" or "aad" (Azure AD / DefaultAzureCredential) ──────────
    AUTH_METHOD: str = os.getenv("AUTH_METHOD", "key")

    # ────────── Screen & Environment ──────────
    # Screenshot size sent to the model (actual screen will be scaled to this size)
    DISPLAY_WIDTH: int = int(os.getenv("DISPLAY_WIDTH", "1920"))
    DISPLAY_HEIGHT: int = int(os.getenv("DISPLAY_HEIGHT", "1080"))
    # computer-use environment type: windows / mac / ubuntu / browser
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "windows")

    # ────────── Agent ──────────
    MAX_ITERATIONS: int = int(os.getenv("MAX_ITERATIONS", "30"))  # Max iterations per task
    MAX_RETRIES_PER_STEP: int = int(os.getenv("MAX_RETRIES_PER_STEP", "3"))  # Max retries per step

    # ────────── Server ──────────
    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = int(os.getenv("PORT", "8000"))


settings = Settings()

"""
Configuration module
"""

import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    # ────────── Server ──────────
    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = int(os.getenv("PORT", "8000"))

   # ────────── Screen & Environment ──────────
    # Screenshot size sent to the model (actual screen will be scaled to this size)
    DISPLAY_WIDTH: int = int(os.getenv("DISPLAY_WIDTH", "1920"))
    DISPLAY_HEIGHT: int = int(os.getenv("DISPLAY_HEIGHT", "1080"))

settings = Settings()

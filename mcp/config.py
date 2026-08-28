"""
Configuration module
"""

import os
import socket
from dotenv import load_dotenv

load_dotenv()


class Settings:
    # ────────── Server ──────────
    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = int(os.getenv("PORT", "8080"))

   # ────────── Screen & Environment ──────────
    # Screenshot size sent to the model (actual screen will be scaled to this size)
    DISPLAY_WIDTH: int = int(os.getenv("DISPLAY_WIDTH", "1920"))
    DISPLAY_HEIGHT: int = int(os.getenv("DISPLAY_HEIGHT", "1080"))


    # ===== 环境变量配置 =====
    AGENT_ID = os.getenv("AGENT_ID", socket.gethostname())
    AGENT_PORT = int(os.getenv("AGENT_PORT", "8080"))
    CONTROL_URL = os.getenv("CONTROL_URL", "http://10.18.0.121:8000")

settings = Settings()

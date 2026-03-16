"""
Screen capture utilities.
Provides both a synchronous implementation (mss + PIL) and an async
wrapper that runs it off the event loop to avoid blocking.
"""

import asyncio
import base64
import io
import logging
from typing import Optional

import mss
from PIL import Image
from backend.config import settings

logger = logging.getLogger(__name__)


def get_primary_monitor_info() -> dict:
    """Return the position and actual resolution of the selected monitor (default: PRIMARY_MONITOR_INDEX)."""
    with mss.mss() as sct:
        # Print all monitor info at startup for debugging
        idx = getattr(settings, "PRIMARY_MONITOR_INDEX", 1)
        monitor = sct.monitors[idx]
        return {
            "left": monitor["left"],
            "top": monitor["top"],
            "width": monitor["width"],
            "height": monitor["height"],
        }


def take_screenshot_sync(display_width: int, display_height: int) -> Optional[str]:
    """
    Capture the primary monitor with mss, scale to *display_width* × *display_height*,
    and return a base64-encoded PNG string, or ``None`` on error.
    """
    try:
        with mss.mss() as sct:
            idx = getattr(settings, "PRIMARY_MONITOR_INDEX", 1)
            monitor = sct.monitors[idx]  # 1-based index for primary monitor
            raw = sct.grab(monitor)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            img = img.resize((display_width, display_height), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
            return base64.b64encode(buf.getvalue()).decode("utf-8")
    except Exception as e:
        logger.error(f"Screenshot failed: {e}")
        return None


async def take_screenshot(display_width: int, display_height: int) -> Optional[str]:
    """Async wrapper — runs the synchronous capture in a thread-pool executor."""
    return await asyncio.get_event_loop().run_in_executor(
        None, take_screenshot_sync, display_width, display_height
    )

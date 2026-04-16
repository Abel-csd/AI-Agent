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
import pyautogui
from PIL import Image, ImageDraw
from backend.config import settings

logger = logging.getLogger(__name__)


def _resolve_monitor(sct) -> dict:
    """Return a valid monitor dict; fallback to monitor 1 if configured index is invalid."""
    idx = getattr(settings, "PRIMARY_MONITOR_INDEX", 1)
    max_idx = len(sct.monitors) - 1
    if max_idx <= 0:
        raise RuntimeError("No monitor detected by mss")

    if idx < 1 or idx > max_idx:
        logger.warning(
            "PRIMARY_MONITOR_INDEX=%s is invalid (available: 1..%s). Fallback to 1.",
            idx,
            max_idx,
        )
        idx = 1

    return sct.monitors[idx]


def get_primary_monitor_info() -> dict:
    """Return the position and actual resolution of the selected monitor (default: PRIMARY_MONITOR_INDEX)."""
    with mss.mss() as sct:
        monitor = _resolve_monitor(sct)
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
            monitor = _resolve_monitor(sct)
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


def _draw_cursor(img: Image.Image, mon_left: int, mon_top: int,
                  mon_w: int, mon_h: int,
                  disp_w: int, disp_h: int) -> None:
    """
    Overlay a mouse-pointer arrow on *img* (in-place).
    Coordinates are mapped from physical monitor pixels to display-scaled pixels.
    """
    try:
        mx, my = pyautogui.position()
    except Exception:
        return

    # Translate absolute screen coords → position within the captured monitor
    rx = mx - mon_left
    ry = my - mon_top

    # Skip if cursor is outside the captured monitor
    if rx < 0 or ry < 0 or rx >= mon_w or ry >= mon_h:
        return

    # Scale to the display (stream) resolution
    sx = int(rx * disp_w / mon_w)
    sy = int(ry * disp_h / mon_h)

    # Arrow cursor polygon (classic top-left pointer)
    size = max(16, min(disp_w, disp_h) // 60)
    pts = [
        (sx,          sy),
        (sx,          sy + size),
        (sx + size // 3, sy + size * 2 // 3),
        (sx + size // 2, sy + size),
        (sx + size * 5 // 8, sy + size * 7 // 8),
        (sx + size * 3 // 8, sy + size * 5 // 8),
        (sx + size // 2, sy + size // 3),
        (sx + size,       sy + size // 3),
    ]

    draw = ImageDraw.Draw(img)
    draw.polygon(pts, fill=(0, 220, 80), outline=(0, 80, 20))
    del draw


def capture_jpeg_sync(quality: int = 50) -> Optional[bytes]:
    """
    Capture the primary monitor and return raw JPEG bytes.
    Used for the MJPEG real-time stream endpoint.
    The image is scaled to DISPLAY_WIDTH × DISPLAY_HEIGHT (same as agent screenshots).
    """
    try:
        with mss.mss() as sct:
            monitor = _resolve_monitor(sct)
            raw = sct.grab(monitor)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            mon_w, mon_h = raw.size
            img = img.resize(
                (settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT), Image.LANCZOS
            )
            _draw_cursor(
                img,
                mon_left=monitor["left"],
                mon_top=monitor["top"],
                mon_w=mon_w,
                mon_h=mon_h,
                disp_w=settings.DISPLAY_WIDTH,
                disp_h=settings.DISPLAY_HEIGHT,
            )
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality)
            return buf.getvalue()
    except Exception as e:
        logger.error(f"Stream capture failed: {e}")
        return None
        return None

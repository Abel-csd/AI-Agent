"""
Startup script
"""

from copy import deepcopy
import logging

import uvicorn
from uvicorn.config import LOGGING_CONFIG

from backend.config import settings


class FrameRequestAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) < 3:
            return True
        path = str(args[2]).partition("?")[0]
        is_worker_poll = path == "/api/workers"
        is_frame_poll = path.startswith("/api/workers/") and path.endswith("/frame")
        return not (is_worker_poll or is_frame_poll)


def create_log_config() -> dict:
    config = deepcopy(LOGGING_CONFIG)
    config.setdefault("filters", {})["hide_frame_requests"] = {
        "()": FrameRequestAccessFilter,
    }
    config["handlers"]["access"].setdefault("filters", []).append("hide_frame_requests")
    return config


if __name__ == "__main__":
    uvicorn.run(
        "backend.app:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=True,
        log_level="info",
        log_config=create_log_config(),
        ws_per_message_deflate=False,
    )

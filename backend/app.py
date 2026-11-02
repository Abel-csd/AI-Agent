"""
FastAPI application factory.
Route definitions live in backend/api/ — this file is responsible only
for creating the app, registering middleware, mounting static files and
registering routers.
"""

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from backend.config import settings
from backend.api.routes import router as rest_router
from backend.api.websocket import router as ws_router, shutdown_agent_tasks

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)
if os.getenv("CONTROLLER_WS_DEBUG", "").lower() in {"1", "true", "yes"}:
    logging.getLogger("backend.api.event_hub").setLevel(logging.DEBUG)


# ────────────────────────────── App Lifespan ──────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("🚀 AI Agent service starting")
    logger.info(f"   Azure Endpoint : {settings.AZURE_OPENAI_ENDPOINT}")
    logger.info(f"   Model          : {settings.CUA_MODEL}")
    logger.info(f"   Display        : {settings.DISPLAY_WIDTH}x{settings.DISPLAY_HEIGHT}")
    logger.info(f"   Auth Method    : {settings.AUTH_METHOD}")
    try:
        yield
    finally:
        await shutdown_agent_tasks()
        logger.info("🛑 AI Agent service stopped")


app = FastAPI(
    title="AI Computer Use Agent",
    description="AI automation agent based on Azure computer-use-preview",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Static files ──────────────────────────────────────────────────────────────
FRONTEND_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")
if os.path.exists(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


@app.get("/")
async def index():
    """Return the frontend page."""
    index_path = os.path.join(FRONTEND_DIR, "index.html")
    return FileResponse(index_path)


# ── Routers ───────────────────────────────────────────────────────────────────
app.include_router(rest_router)
app.include_router(ws_router)

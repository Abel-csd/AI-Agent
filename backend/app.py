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
from starlette.responses import Response

from backend.config import settings
from backend.api.routes import router as rest_router
from backend.api.websocket import router as ws_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


# ────────────────────────────── App Lifespan ──────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("🚀 AI Agent service starting")
    logger.info(f"   Azure Endpoint : {settings.AZURE_OPENAI_ENDPOINT}")
    logger.info(f"   Model          : {settings.AZURE_OPENAI_MODEL}")
    logger.info(f"   Display        : {settings.DISPLAY_WIDTH}x{settings.DISPLAY_HEIGHT}")
    logger.info(f"   Auth Method    : {settings.AUTH_METHOD}")
    yield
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
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Static files ──────────────────────────────────────────────────────────────
FRONTEND_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")
if os.path.exists(FRONTEND_DIR):
    # Support both legacy /static/* and relative /css/*, /js/* asset paths.
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")
    app.mount("/css", StaticFiles(directory=os.path.join(FRONTEND_DIR, "css")), name="css")
    app.mount("/js", StaticFiles(directory=os.path.join(FRONTEND_DIR, "js")), name="js")


@app.get("/config.js")
async def frontend_config():
    """Return frontend runtime config if present."""
    config_path = os.path.join(FRONTEND_DIR, "config.js")
    if os.path.exists(config_path):
        return FileResponse(config_path, media_type="application/javascript")
    return Response("window.__APP_CONFIG__ = window.__APP_CONFIG__ || {};", media_type="application/javascript")


@app.get("/")
async def index():
    """Return the frontend page."""
    index_path = os.path.join(FRONTEND_DIR, "index.html")
    return FileResponse(index_path)


# ── Routers ───────────────────────────────────────────────────────────────────
app.include_router(rest_router)
app.include_router(ws_router)

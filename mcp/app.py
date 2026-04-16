"""
FastAPI application factory.
Route definitions live in backend/api/ — this file is responsible only
for creating the app, registering middleware, mounting static files and
registering routers.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
import httpx
from socket import socket
from app_core import register_once, get_local_ipv4_address, execute_action
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from screenshot import take_screenshot
from config import settings


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# ────────────────────────────── App Lifespan ──────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("🚀 Action Agent service starting")
    yield
    logger.info("🛑 Action Agent service stopped")


app = FastAPI(
    title="Action Agent service",
    description="A service that receives command requests and executes corresponding actions within the system",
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


# 状态锁
action_lock = asyncio.Lock()

@app.get("/ping")
async def ping():
    return {"ok": True, "message": "received your ping"}

@app.get("/status")
async def status():
    return {"ok": True, "busy": action_lock.locked(), "hostname": socket.gethostname(), "ip": get_local_ipv4_address()}

# 此请求是获取运行的测试用例机器的截图信息
@app.get("/screenshot")
async def screenshot():
    if action_lock.locked():
        raise HTTPException(status_code=423, detail="机器繁忙，请稍后再试")
    async with action_lock:
        screenshot_data = await take_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)
        return {"screenshot": screenshot_data}

# 此请求是接收前端发送的 action 执行请求的接口，后续会根据请求内容执行对应的 action，并返回执行结果和截图等信息
# 接收的task是AI 请求后的output值，包含了一个或多个步骤，每个步骤里有reasoning（可选）和computer_call（必有，且每个步骤只有一个）。computer_call里有action字段，描述了要执行的动作细节。
@app.post("/run_action")
async def run_action(task: dict[str, any], step_index: int = None, max_retries: int = None):
    if action_lock.locked():
        raise HTTPException(status_code=423, detail="机器繁忙，请稍后再试")
    async with action_lock:
        return await execute_action(task, step_index, max_retries)


@app.on_event("startup")
async def startup():
    asyncio.create_task(register_once())
    pass
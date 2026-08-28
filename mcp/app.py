"""
FastAPI application factory.
Route definitions live in backend/api/ — this file is responsible only
for creating the app, registering middleware, mounting static files and
registering routers.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from contextlib import suppress
import socket
from typing import Any
from app_core import is_owner, occupy_machine, register_once, get_local_ipv4_address, execute_action, release_machine, update_active_time
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from screenshot import take_screenshot
from config import settings


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def registration_heartbeat():
    while True:
        await register_once()
        await asyncio.sleep(300)

# ────────────────────────────── App Lifespan ──────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("🚀 Action Agent service starting")
    heartbeat_task = asyncio.create_task(registration_heartbeat())
    try:
        yield
    finally:
        heartbeat_task.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat_task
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
async def status(user_id: str):
    if not is_owner(user_id):
        raise HTTPException(status_code=423, detail="机器已被占用")
    return {"ok": True, "busy": action_lock.locked(), "hostname": socket.gethostname(), "ip": get_local_ipv4_address()}

# 此请求是获取运行的测试用例机器的截图信息
@app.get("/screenshot")
async def screenshot(user_id: str):
    if not is_owner(user_id):
        raise HTTPException(status_code=423, detail="机器已被占用")
    update_active_time()
    if action_lock.locked():
        raise HTTPException(status_code=423, detail="机器繁忙，请稍后再试")
    async with action_lock:
        screenshot_data = await take_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)
        return {"screenshot": screenshot_data}

# 此请求是接收前端发送的 action 执行请求的接口，后续会根据请求内容执行对应的 action，并返回执行结果和截图等信息
# 接收的task是AI 请求后的output值，包含了一个或多个步骤，每个步骤里有reasoning（可选）和computer_call（必有，且每个步骤只有一个）。computer_call里有action字段，描述了要执行的动作细节。
@app.post("/run_action")
async def run_action(task: list[Any], user_id: str, step_index: int = None, max_retries: int = None):
    if not is_owner(user_id):
        raise HTTPException(status_code=423, detail="机器已被占用")
    update_active_time()
    if action_lock.locked():
        raise HTTPException(status_code=423, detail="机器繁忙，请稍后再试")
    async with action_lock:
        return await execute_action(task, step_index, max_retries)

# 占用机器的接口，确保同一时间只有一个客户端在操作机器，并且有超时自动释放功能
@app.post("/occupy")
async def occupy(user_id: str):
    if occupy_machine(user_id):
        return {"success": True, "message": "占用成功"}
    else:
        raise HTTPException(status_code=423, detail="机器已被占用")

# 释放机器的接口，确保只有当前占用者可以释放机器，并且释放后其他客户端可以占用
@app.post("/release")
async def release(user_id: str):
    if release_machine(user_id):
        return {"success": True, "message": "释放成功"}
    else:
        raise HTTPException(status_code=403, detail="你不是当前占用者,无法释放机器")

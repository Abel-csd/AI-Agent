"""
FastAPI application factory.
Route definitions live in backend/api/ — this file is responsible only
for creating the app, registering middleware, mounting static files and
registering routers.
"""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from mcp.action_library import ActionExecutor
from mcp.helpers import action_to_dict
from mcp.screenshot import get_primary_monitor_info, take_screenshot
from mcp.config import settings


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



#── API Endpoints ─────────────────────────────────────────────────────────────
@app.get("/ping")
async def ping():
    return {"ok": True, "message": "received your ping"}

# 此请求是获取运行的测试用例机器的截图信息
@app.get("/screenshot")
async def screenshot():
    screenshot_data = await take_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)
    return {"screenshot": screenshot_data}

# 此请求是接收前端发送的 action 执行请求的接口，后续会根据请求内容执行对应的 action，并返回执行结果和截图等信息
# 接收的task是AI 请求后的output值，包含了一个或多个步骤，每个步骤里有reasoning（可选）和computer_call（必有，且每个步骤只有一个）。computer_call里有action字段，描述了要执行的动作细节。
@app.post("/run_action")
async def run_action(task: list[dict[str, any]], max_iterations: int = None, max_retries: int = None):
    # 定义一些全局变量来记录执行状态和结果
    successful_steps: list[dict] = []
    iteration_offset: int = 0          # number of steps already done via replay

    # 获取当前测试机的主显示器信息，并初始化 ActionExecutor 实例
    monitor_info = get_primary_monitor_info()
    executor = ActionExecutor(
        display_width=settings.DISPLAY_WIDTH,
        display_height=settings.DISPLAY_HEIGHT,
        monitor_left=monitor_info["left"],
        monitor_top=monitor_info["top"],
        monitor_width=monitor_info["width"],
        monitor_height=monitor_info["height"],
    )

    for iteration in range(max_iterations):
        # Offset step numbers so they continue from where replay left off
        step_index = iteration_offset + iteration + 1

        # Extract reasoning summary for separate highlighting
        reasoning_messages = []
        for item in task:
            if hasattr(item, "type") and item.type == "reasoning":
                if hasattr(item, "summary") and item.summary:
                    for s in item.summary:
                        text = s if isinstance(s, str) else getattr(s, "text", "")
                        if text.strip():
                            reasoning_messages.append(text)

        # Extract reason (from reasoning summary) for storing alongside each saved action step.
        action_reason = " | ".join(reasoning_messages) if reasoning_messages else ""

        # Extract computer_call
        computer_calls = [
            it for it in task
            if hasattr(it, "type") and it.type == "computer_call"
        ]

        # Execute action 
        computer_call = computer_calls[0]
        action = computer_call.action
        action_result = None
        for retry in range(max_retries):
            action_result = await executor.execute(action)

            # Wait for UI response then take screenshot
            if action.type != "wait":
                await asyncio.sleep(1.0)

            if action_result["success"]:
                # 这个里直接调用截图函数，获取当前屏幕状态的base64字符串，后续会发送给模型进行分析
                screenshot_b64 = await take_screenshot(settings.DISPLAY_WIDTH, settings.DISPLAY_HEIGHT)
                break

        # Record successful steps
        if action_result and action_result["success"]:
            successful_steps.append({
                "step_index": step_index,
                "action_type": action_result["action_type"],
                "action_detail": action_result["detail"],
                "action_raw": action_to_dict(action),
                "screenshot": screenshot_b64,
                "reason": action_reason,
            })

    return {"success": True, "steps": successful_steps, "message": "Action complete", "call_id": computer_call.call_id} 
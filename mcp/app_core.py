
import logging
import time
from typing import Dict, Any
import asyncio
from websockets import asyncio
import httpx
import platform
import re
import socket
import subprocess
from config import settings
from screenshot import get_primary_monitor_info, take_screenshot
from action_library import ActionExecutor
from helpers import action_to_dict

logger = logging.getLogger(__name__)

current_owner = None
last_active_time = None
OCCUPY_TIMEOUT = 300  # 秒

# ===== 动态注册=====
async def register_once():
    payload = {
        "agent_id": settings.AGENT_ID,
        "host": get_local_ipv4_address(),        # 关键：中控会用这个地址访问 Agent
        "port": settings.AGENT_PORT,
        "meta": build_meta(),
    }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.post(
                f"{settings.CONTROL_URL}/api/agents/register",
                json=payload,
            )
            r.raise_for_status()
            logger.info("已注册到中控服务器: %s", r.text)
    except Exception as e:
        logger.warning("注册中控服务器失败：%s", e)


def get_local_ipv4_address() -> str:
    result = subprocess.run(['ipconfig'], capture_output=True, text=True)
    output = result.stdout
    
    # 使用正则表达式匹配IPv4地址（格式如192.168.1.100）
    ipv4_pattern = r'IPv4 Address[^\d]*(\d+\.\d+\.\d+\.\d+)'
    match = re.search(ipv4_pattern, output)
    
    if match:
        ip = match.group(1)
        # 排除本地回环地址
        if ip != '127.0.0.1':
            return ip
    return None

def build_meta() -> dict:
    return {
        "hostname": socket.gethostname(),
        "os": platform.platform(),
        "tags": ["win11"],
        "capabilities": ["execute_actions"]
    }

async def execute_action( task: dict[str, any], step_index: int = None, max_retries: int = None) -> Dict[str, Any]:
        try:
            # 定义一些全局变量来记录执行状态和结果
            successful_step: dict = {}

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

            # Record successful step
            if action_result and action_result["success"]:
                successful_step = {
                    "step_index": step_index,
                    "action_type": action_result["action_type"],
                    "action_detail": action_result["detail"],
                    "action_raw": action_to_dict(action),
                    "screenshot": screenshot_b64,
                    "reason": action_reason,
                }

            return {"success": True, "step": successful_step, "message": "Action complete", "call_id": computer_call.call_id}
        except Exception as e:
            logger.error("执行动作失败: %s", e)
            return {"success": False, "message": str(e)}
        
def is_owner(user_id):
    global current_owner, last_active_time
    if current_owner and (time.time() - last_active_time > OCCUPY_TIMEOUT):
        current_owner = None
        last_active_time = None
    return current_owner == user_id

# 占用和释放机制，确保同一时间只有一个客户端在操作机器，并且有超时自动释放功能
def occupy_machine(user_id):
    global current_owner, last_active_time
    if current_owner is None or (time.time() - last_active_time > OCCUPY_TIMEOUT):
        current_owner = user_id
        last_active_time = time.time()
        return True
    elif current_owner == user_id:
        last_active_time = time.time()
        return True
    else:
        return False

# 释放占用的客户端标识
def release_machine(user_id):
    global current_owner, last_active_time
    if current_owner == user_id:
        current_owner = None
        last_active_time = None
        return True
    return False

def update_active_time():
    global last_active_time
    last_active_time = time.time()
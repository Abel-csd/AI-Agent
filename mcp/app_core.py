
import logging
import time
from types import SimpleNamespace
from typing import Dict, Any
import asyncio
import httpx
import platform
import re
import socket
import subprocess
from config import settings
from screenshot import get_primary_monitor_info
from action_library import ActionExecutor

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
                f"{settings.CONTROL_URL}/api/register",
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

async def execute_action(action: Dict[str, Any]) -> Dict[str, Any]:
    try:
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
        action_object = SimpleNamespace(**action)
        action_result = await executor.execute(action_object)

        # Wait for UI response then take screenshot
        if action_object.type != "wait":
            await asyncio.sleep(1.0)

        return {"success": True, "data": action_result}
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
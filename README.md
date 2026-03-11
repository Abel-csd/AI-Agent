# AI Computer Use Agent

基于 Azure OpenAI `computer-use-preview` 模型的智能自动化代理。
通过原生屏幕截图 (mss) + 鼠标键盘控制 (pyautogui) 直接操作操作系统 UI，无需依赖 Playwright 或任何浏览器自动化工具。

## 📋 架构概览

```
用户 (前端) ──WebSocket──> FastAPI 后端 (app.py)
                              │
                              ├─ api/
                              │    ├─ routes.py      REST 端点 (health / tasks CRUD)
                              │    └─ websocket.py   WebSocket 任务调度
                              │
                              └─ agent/
                                   ├─ core.py            ComputerUseAgent 主循环
                                   ├─ replay.py          缓存回放引擎 (ReplayEngine)
                                   ├─ client.py          Azure OpenAI 客户端工厂
                                   ├─ prompt.py          系统提示词
                                   ├─ screenshot.py      屏幕截图工具 (mss)
                                   ├─ helpers.py         动作序列化 / 描述辅助
                                   ├─ action_library.py  pyautogui 动作执行器
                                   └─ task_memory.py     任务记忆存储
```

## 🏗️ 项目结构

```
AI Agent V2/
├── run.py                      # 启动入口
├── requirements.txt            # Python 依赖
├── backend/
│   ├── app.py                  # FastAPI 应用工厂 (中间件 + 路由注册)
│   ├── config.py               # 统一配置 (从 .env 读取)
│   ├── api/
│   │   ├── __init__.py
│   │   ├── routes.py           # REST 端点: /api/health, /api/tasks
│   │   └── websocket.py        # WebSocket 端点: /ws
│   ├── agent/
│   │   ├── __init__.py         # 包公开 API
│   │   ├── core.py             # ComputerUseAgent — AI 执行主循环
│   │   ├── replay.py           # ReplayEngine — 缓存步骤回放 & AI 验证
│   │   ├── client.py           # Azure OpenAI 客户端工厂 (key / AAD)
│   │   ├── prompt.py           # 系统提示词 (独立版本管理)
│   │   ├── screenshot.py       # 屏幕截图工具 (mss + PIL)
│   │   ├── helpers.py          # 动作序列化 / 人类可读描述
│   │   ├── action_library.py   # 动作枚举 + pyautogui 执行器
│   │   └── task_memory.py      # 任务记忆 (保存 / 查询 / 删除)
│   └── models/
│       └── schemas.py          # Pydantic 数据模型
├── frontend/
│   ├── index.html              # 主页面
│   ├── css/style.css           # 样式
│   └── js/app.js               # 前端交互逻辑
└── data/
    └── task_memory.json        # 持久化任务记忆
```

## 📦 模块职责说明

| 模块 | 职责 | 扩展场景 |
|------|------|----------|
| `config.py` | 所有环境变量的唯一入口 | 新增配置项直接加字段 |
| `agent/client.py` | OpenAI 客户端创建（API Key / Azure AD） | 切换认证方式只改这里 |
| `agent/prompt.py` | 系统提示词 | A/B 测试提示词、多语言提示 |
| `agent/screenshot.py` | 屏幕截图（同步 + async 封装） | 替换截图后端或多显示器支持 |
| `agent/helpers.py` | Action 序列化 & 描述 | 新增 action 类型描述 |
| `agent/action_library.py` | pyautogui 动作执行器 | 新增动作类型（如 `right_click_menu`） |
| `agent/replay.py` | `ReplayEngine`：缓存查询 → 步骤重放 → AI 验证 | 替换相似度算法、调整验证策略 |
| `agent/core.py` | `ComputerUseAgent`：AI 执行主循环 | 调整重试逻辑、替换模型 |
| `agent/task_memory.py` | JSON 文件存储任务记忆 | 换成数据库只改此模块 |
| `api/routes.py` | REST 端点 | 新增 REST 接口直接加路由 |
| `api/websocket.py` | WebSocket 端点 | 修改通信协议只改此文件 |
| `app.py` | 创建 app、注册中间件和路由 | 新增中间件（日志、鉴权）加这里 |

## 🚀 快速开始

### 1. 环境准备

**系统要求**
- Python 3.12
- Windows 10/11（`pyautogui` 在 macOS/Linux 上也可运行，但本项目主要针对 Windows 测试）

```bash
# 创建并激活虚拟环境
python -m venv venv
venv\Scripts\activate          # Windows PowerShell / CMD
# source venv/bin/activate     # macOS / Linux

# 安装全部依赖
pip install -r requirements.txt
```

主要依赖说明：

| 包 | 用途 |
|----|------|
| `openai` | Azure OpenAI SDK（`computer-use-preview` 接口） |
| `fastapi` + `uvicorn` | Web 框架 + ASGI 服务器 |
| `mss` | 跨平台屏幕截图 |
| `Pillow` | 截图缩放 / 编码 |
| `pyautogui` | 鼠标 / 键盘控制 |
| `pyperclip` | 非 ASCII 文本（中文等）通过剪贴板输入 |
| `azure-identity` | Azure AD 认证（`AUTH_METHOD=aad` 时使用） |
| `python-dotenv` | 从 `.env` 加载配置 |

### 2. 配置

在项目根目录创建 `.env` 文件，并填写以下内容：

```dotenv
# ── Azure OpenAI ──────────────────────────────────────────
AZURE_OPENAI_ENDPOINT=https://<your-resource>.openai.azure.com
AZURE_OPENAI_API_KEY=<your-api-key>
AZURE_OPENAI_MODEL=computer-use-preview
AZURE_OPENAI_API_VERSION=2025-04-01-preview

# 认证方式: key（API Key）或 aad（Azure AD / DefaultAzureCredential）
AUTH_METHOD=key

# 主模型费率（USD / 百万 tokens，用于费用统计）
AGENT_COST_INPUT_PER_M=3.0
AGENT_COST_OUTPUT_PER_M=12.0

# ── 视觉验证模型（步骤回放验证，需支持图片输入，如 gpt-4o）──
VISION_MODEL=gpt-4o
VISION_COST_INPUT_PER_M=2.5
VISION_COST_OUTPUT_PER_M=10.0

# ── 屏幕 & 环境 ───────────────────────────────────────────
# 发送给模型的截图尺寸（实际屏幕会缩放至此）
DISPLAY_WIDTH=1920
DISPLAY_HEIGHT=1080

# 环境类型: windows / mac / ubuntu / browser
ENVIRONMENT=windows

# ── Agent ─────────────────────────────────────────────────
MAX_ITERATIONS=30        # 单次任务最大迭代步数
MAX_RETRIES_PER_STEP=3   # 单步操作最大重试次数

# ── 服务器 ────────────────────────────────────────────────
HOST=0.0.0.0
PORT=8000
```

> **必填项**：`AZURE_OPENAI_ENDPOINT`、`AZURE_OPENAI_API_KEY`（或改用 `AUTH_METHOD=aad`）、`AZURE_OPENAI_MODEL`

### 3. 启动

```bash
python run.py
```

打开浏览器访问 `http://localhost:8000`

## 🎯 工作流程

```
用户提交任务
     │
     ▼
┌─────────────────────────────────────────┐
│ 1. 初始化                                │
│    ComputerUseAgent 创建 OpenAI 客户端   │
│    + ReplayEngine，检测主显示器信息       │
└──────────────┬──────────────────────────┘
               │
               ▼
┌─────────────────────────────────────────┐
│ 2. 缓存查询  (ReplayEngine)              │
│    task_memory.json 中相似度匹配         │
│    阈值: 85%                             │
└──────┬───────────────┬──────────────────┘
       │ 命中           │ 未命中
       ▼               ▼
┌────────────┐  ┌──────────────────────────┐
│ 3a. 回放   │  │ 3b. AI 驱动执行           │
│ (Replay)   │  │                          │
│            │  │  截取屏幕 (screenshot.py) │
│ 按序执行   │  │  → 发送任务 + 截图给模型  │
│ 每步后:    │  │  → 模型返回 computer_call │
│  截图      │  │  ┌─────────────────────┐ │
│  → GPT-4o  │  │  │ 执行循环 (core.py)  │ │
│    视觉验证│  │  │  执行动作           │ │
│            │  │  │  截图               │ │
│ 全部通过 ✓ │  │  │  回传截图给模型     │ │
│ 任意失败 ✗ │  │  │  重复直至完成       │ │
└──────┬─────┘  │  └─────────────────────┘ │
       │ ✗      └──────────────┬───────────┘
       │ 降级                  │
       └──────────────┬────────┘
                      ▼
          ┌───────────────────────┐
          │ 4. 保存任务记忆        │
          │    成功步骤序列写入    │
          │    task_memory.json   │
          └───────────────────────┘
```

**关键路径说明：**

| 阶段 | 负责模块 | 说明 |
|------|----------|------|
| 缓存查询 | `ReplayEngine.try_replay_cached` | 基于 `SequenceMatcher` 相似度匹配，阈值 85% |
| 步骤回放 | `ReplayEngine.replay_steps` | 依次执行，每步调用 GPT-4o 视觉验证成功与否 |
| 回放失败降级 | `ComputerUseAgent.run_task` | 回放任意步骤失败时自动切换到 AI 驱动模式 |
| AI 执行循环 | `ComputerUseAgent.run_task` | `previous_response_id` 链式调用，保留上下文 |
| 动作执行 | `ActionExecutor.execute` | 坐标从模型空间缩放到实际屏幕，支持多显示器偏移 |
| 结果保存 | `task_memory.save_successful_task` | 仅保存全程成功执行的步骤序列 |

## 🔧 支持的操作类型

| 操作 | 说明 |
|------|------|
| `click` | 点击指定坐标 (左键/右键/中键) |
| `double_click` | 双击指定坐标 |
| `type` | 在当前焦点输入文本 |
| `keypress` | 按键/组合键 (如 Ctrl+C) |
| `scroll` | 滚动屏幕 |
| `move` | 移动鼠标到指定坐标 |
| `drag` | 拖拽操作 |
| `wait` | 等待指定时间 |

## ⚠️ 注意事项

- 需要先申请 Azure OpenAI `computer-use-preview` 模型的访问权限
- 模型目前仅在 `eastus2`、`swedencentral`、`southindia` 区域可用
- 建议在低权限的测试环境中运行
- Agent 会直接操作您的电脑屏幕，请确保操作环境安全
- 安全检查 (safety checks) 目前设置为自动确认，生产环境应改为用户确认
- 使用 pyautogui 输入非 ASCII 文本 (如中文) 时侚自动通过剪贴板粘贴

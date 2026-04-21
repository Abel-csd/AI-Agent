# AI Computer Use Agent

基于 Azure OpenAI 的智能自动化代理，支持 `computer-use-preview`（CUA）和 `GPT-5.4` 两种模型。
通过原生屏幕截图 (mss) + 鼠标键盘控制 (pyautogui) 直接操作操作系统 UI，无需依赖 Playwright 或任何浏览器自动化工具。

## 📋 架构概览

```
用户 (前端) ──WebSocket──> FastAPI 后端 (app.py)
                              │
                              ├─ api/
                              │    ├─ routes.py        REST 端点 (health / tasks CRUD)
                              │    └─ websocket.py     WebSocket 任务调度
                              │
                              └─ agent/
                                   ├─ core.py               ComputerUseAgent 编排入口
                                   ├─ model_strategy.py     CUA / GPT-5.4 策略类 (ABC)
                                   ├─ phase_cache.py        阶段1: 缓存查询 & 回放
                                   ├─ phase_analysis.py     阶段2: 任务优化
                                   ├─ phase_planning.py     阶段3: 首次截图 & AI 调用
                                   ├─ phase_execution.py    阶段4: AI→动作执行循环
                                   ├─ execution_context.py  阶段间共享状态
                                   ├─ cost_tracker.py       统一成本统计
                                   ├─ replay.py             缓存回放引擎 (ReplayEngine)
                                   ├─ client.py             Azure OpenAI 客户端工厂
                                   ├─ prompt/               提示词包
                                   │    ├─ analysis.py      任务分析提示词
                                   │    ├─ cua.py           CUA 系统提示词
                                   │    ├─ gpt54.py         GPT-5.4 系统提示词
                                   │    └─ verify.py        步骤验证提示词
                                   ├─ screenshot.py         屏幕截图工具 (mss)
                                   ├─ action_serializer.py  动作序列化 / 描述
                                   ├─ action_library.py     pyautogui 动作执行器
                                   └─ task_memory.py        任务记忆存储
```

## 🏗️ 项目结构

```
AI Agent V2/
├── run.py                          # 启动入口
├── requirements.txt                # Python 依赖
├── backend/
│   ├── app.py                      # FastAPI 应用工厂 (中间件 + 路由注册)
│   ├── config.py                   # 统一配置 (从 .env 读取)
│   ├── api/
│   │   ├── routes.py               # REST 端点: /api/health, /api/tasks
│   │   └── websocket.py            # WebSocket 端点: /ws
│   └── agent/
│       ├── core.py                 # ComputerUseAgent — 薄编排层，委托给各 phase
│       ├── model_strategy.py       # ModelStrategy ABC + CUAStrategy / GPT54Strategy
│       ├── phase_cache.py          # 阶段1: 缓存查询 & 回放执行
│       ├── phase_analysis.py       # 阶段2: 任务描述优化 (GPT-5.4 轻量调用)
│       ├── phase_planning.py       # 阶段3: 首次截图 + 第一次 AI 调用
│       ├── phase_execution.py      # 阶段4: 主 AI→动作执行循环
│       ├── execution_context.py    # 阶段间共享的可变状态 dataclass
│       ├── cost_tracker.py         # 统一成本累计 & 汇总
│       ├── replay.py               # ReplayEngine — 缓存步骤回放 & AI 验证
│       ├── client.py               # Azure OpenAI 客户端工厂 (key / AAD)
│       ├── prompt/
│       │   ├── __init__.py         # 统一 re-export
│       │   ├── analysis.py         # TESTCASE_ANALYSIS_PROMPT
│       │   ├── cua.py              # CUA_SYSTEM_INSTRUCTIONS
│       │   ├── gpt54.py            # GPT54_SYSTEM_INSTRUCTIONS
│       │   └── verify.py           # step_verify_prompt()
│       ├── screenshot.py           # 屏幕截图工具 (mss + PIL)
│       ├── action_serializer.py    # 动作序列化 & 人类可读描述
│       ├── action_library.py       # 动作枚举 + pyautogui 执行器
│       └── task_memory.py          # 任务记忆 (保存 / 查询 / 删除)
├── frontend/
│   ├── index.html                  # 主页面
│   ├── css/style.css               # 样式
│   └── js/app.js                   # 前端交互逻辑
└── data/
    └── task_memory.json            # 持久化任务记忆
```

## 📦 模块职责说明

| 模块 | 职责 | 扩展场景 |
|------|------|----------|
| `config.py` | 所有环境变量的唯一入口 | 新增配置项直接加字段 |
| `agent/model_strategy.py` | 封装模型差异（工具定义、动作解析、成本参数、系统提示词） | **新增模型只需继承 `ModelStrategy` 并在工厂注册** |
| `agent/client.py` | OpenAI 客户端创建（API Key / Azure AD） | 切换认证方式只改这里 |
| `agent/prompt/` | 各模型与场景的提示词，独立文件管理 | A/B 测试、多语言提示 |
| `agent/phase_*.py` | `run_task` 的四个执行阶段，职责单一 | 修改某阶段逻辑不影响其他阶段 |
| `agent/execution_context.py` | 阶段间传递的共享状态 | 新增跨阶段字段加到 dataclass |
| `agent/cost_tracker.py` | 统一成本公式，避免重复计算逻辑 | 新增模型只需传入对应费率 |
| `agent/screenshot.py` | 屏幕截图（同步 + async 封装） | 替换截图后端或多显示器支持 |
| `agent/action_serializer.py` | Action 序列化 & 描述 | 新增 action 类型描述 |
| `agent/action_library.py` | pyautogui 动作执行器 | 新增动作类型（如 `right_click_menu`） |
| `agent/replay.py` | `ReplayEngine`：缓存查询 → 步骤重放 → AI 验证 | 替换相似度算法、调整验证策略 |
| `agent/core.py` | `ComputerUseAgent`：薄编排层，调用各 phase | 调整阶段顺序、新增阶段 |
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
| `openai` | Azure OpenAI SDK |
| `fastapi` + `uvicorn` | Web 框架 + ASGI 服务器 |
| `mss` | 跨平台屏幕截图 |
| `Pillow` | 截图缩放 / 编码 |
| `pyautogui` | 鼠标 / 键盘控制 |
| `pyperclip` | 非 ASCII 文本（中文等）通过剪贴板输入 |
| `azure-identity` | Azure AD 认证（`AUTH_METHOD=aad` 时使用） |
| `python-dotenv` | 从 `.env` 加载配置 |

### 2. 配置

在项目根目录创建 `.env` 文件：

```dotenv
# ── Azure OpenAI 公共配置 ──────────────────────────────────
AZURE_OPENAI_ENDPOINT=https://<your-resource>.openai.azure.com
AZURE_OPENAI_API_KEY=<your-api-key>

# 认证方式: key（API Key）或 aad（Azure AD / DefaultAzureCredential）
AUTH_METHOD=key

# ── CUA 模型 (computer-use-preview) ───────────────────────
CUA_MODEL=computer-use-preview
CUA_API_VERSION=2024-12-01-preview
CUA_COST_INPUT_PER_M=3.0
CUA_COST_OUTPUT_PER_M=12.0

# ── GPT-5.4 模型 ───────────────────────────────────────────
GPT54_MODEL=gpt-5.4
GPT54_API_VERSION=2025-04-01-preview
GPT54_REASONING_EFFORT=medium     # low / medium / high
GPT54_COST_INPUT_PER_M=2.5
GPT54_COST_OUTPUT_PER_M=15.0

# ── 模型选择 ────────────────────────────────────────────────
MODEL_MODE=cua                    # cua 或 gpt54（前端下拉框可覆盖）

# ── 屏幕 & 环境 ───────────────────────────────────────────
DISPLAY_WIDTH=1920
DISPLAY_HEIGHT=1080
ENVIRONMENT=windows               # windows / mac / ubuntu / browser

# ── Agent ─────────────────────────────────────────────────
MAX_ITERATIONS=30
MAX_RETRIES_PER_STEP=3

# ── 服务器 ────────────────────────────────────────────────
HOST=0.0.0.0
PORT=8000
```

> **必填项**：`AZURE_OPENAI_ENDPOINT`、`AZURE_OPENAI_API_KEY`（或改用 `AUTH_METHOD=aad`）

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
┌─────────────────────────────────────────────┐
│ 阶段1: 初始化                                │
│   ComputerUseAgent                          │
│   → create_model_strategy(mode)             │
│     CUAStrategy 或 GPT54Strategy            │
│   → ReplayEngine，检测主显示器信息            │
└────────────────┬────────────────────────────┘
                 │
                 ▼
┌─────────────────────────────────────────────┐
│ 阶段2: 缓存查询  (phase_cache)               │
│   task_memory.json 中相似度匹配              │
│   阈值: 85%                                 │
└────────┬────────────────┬───────────────────┘
         │ 命中            │ 未命中
         ▼                ▼
┌──────────────┐  ┌───────────────────────────┐
│ 回放执行      │  │ 阶段3: 任务优化            │
│              │  │       (phase_analysis)    │
│ (ReplayEngine│  │   GPT-5.4 轻量调用         │
│  每步 GPT-5.4│  │   将任务扁平化为原子步骤     │
│  视觉验证)   │  └──────────────┬─────────────┘
│              │                 │
│ 全部通过 ✓   │                 ▼
│ 任意失败 ✗   │  ┌───────────────────────────┐
└──────┬───────┘  │ 阶段4: 规划 (phase_planning)│
       │ ✗ 降级   │   首次截图 + 发送给模型      │
       └──────────┤   获取初始 AI 响应           │
                  └──────────────┬─────────────┘
                                 │
                                 ▼
                  ┌───────────────────────────┐
                  │ 阶段5: 执行 (phase_execution)│
                  │   AI→动作循环              │
                  │   strategy.run_computer_call│
                  │   截图 → 回传模型 → 重复    │
                  └──────────────┬─────────────┘
                                 │
                                 ▼
                  ┌───────────────────────────┐
                  │ 阶段6: 收尾               │
                  │   保存成功步骤到           │
                  │   task_memory.json        │
                  └───────────────────────────┘
```

**关键路径说明：**

| 阶段 | 负责模块 | 说明 |
|------|----------|------|
| 缓存查询 | `phase_cache` → `ReplayEngine.try_replay_cached` | 基于 `SequenceMatcher` 相似度匹配，阈值 85% |
| 步骤回放 | `ReplayEngine.replay_steps` | 依次执行，每步调用 GPT-5.4 视觉验证成功与否 |
| 回放失败降级 | `phase_cache` | 回放任意步骤失败时自动切换到 AI 驱动模式 |
| 任务优化 | `phase_analysis` | GPT-5.4 将原始任务描述扁平化为原子动作列表 |
| AI 执行循环 | `phase_execution` | 通过 `ModelStrategy` 抽象屏蔽 CUA / GPT-5.4 差异 |
| 动作执行 | `ActionExecutor.execute` | 坐标从模型空间缩放到实际屏幕，支持多显示器偏移 |
| 成本统计 | `CostTracker` | 统一公式，各阶段共享同一实例 |
| 结果保存 | `task_memory.save_successful_task` | 仅保存全程成功执行的步骤序列 |

## 🔌 新增模型

只需三步，无需修改 `core.py` 或任何 phase 文件：

1. 在 `agent/model_strategy.py` 中继承 `ModelStrategy` 实现新策略类
2. 在 `agent/prompt/` 中新建对应提示词文件并在 `__init__.py` 中 re-export
3. 在 `create_model_strategy()` 工厂函数中注册新 mode 字符串
4. 在前端 `index.html` 的 `<select>` 中添加对应 `<option>`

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

- 需要在 Azure 申请 `computer-use-preview` 或 `GPT-5.4` 模型的访问权限
- `computer-use-preview` 目前仅在 `eastus2`、`swedencentral`、`southindia` 区域可用
- 建议在低权限的测试环境中运行
- Agent 会直接操作您的电脑屏幕，请确保操作环境安全
- 使用 pyautogui 输入非 ASCII 文本 (如中文) 时自动通过剪贴板粘贴

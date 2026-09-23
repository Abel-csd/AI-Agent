# 远端 Worker 部署

FastAPI 服务作为本地控制平台，负责提供管理界面并调用 Azure OpenAI。每台目标 Windows
电脑运行一个 worker，worker 只负责截取和操作本机桌面。可在 Agent 页面中选择多台
已连接的电脑，同时下发同一个任务。

## 运行角色

- **控制平台电脑**：只需要启动一次 `python run.py`。它运行 FastAPI、提供网页控制台、调用 Azure OpenAI，并将动作命令转发给目标机器。
- **目标机器**：**不需要执行 `python run.py`，也不需要启动 FastAPI server**。每台机器只启动 `python -m backend.remote_worker`，由 worker 主动连接控制平台后接收抓屏和操作命令。

## 一、配置并启动控制平台

1. 在控制平台项目根目录创建或修改 `.env`，除 Azure OpenAI 配置外，增加一段长随机字符串。控制端和所有目标机器必须使用完全相同的值：

```dotenv
HOST=0.0.0.0
PORT=8000
WORKER_TOKEN=请替换为足够长的随机字符串
```

2. 在控制平台电脑的 PowerShell 中进入项目根目录并启动服务：

```powershell
cd "D:\AI Agent V2"
.\.venv\Scripts\python.exe run.py
```

3. 记下控制平台的局域网 IP。可在控制平台电脑执行以下命令查看，例如得到 `192.168.1.20`：

```powershell
ipconfig
```

4. 确保目标机器能访问控制平台的 `8000` 端口。首次使用 Windows Defender 防火墙询问时，允许 Python 在专用网络通信；也可由管理员显式放行 TCP `8000` 入站规则。

## 二、在每台目标机器部署并启动 Worker

1. 将项目复制到目标机器。Worker 不调用 Azure OpenAI，但当前仍会导入项目中的截图与操作模块，因此请安装项目依赖：

```powershell
cd "D:\AI Agent V2"
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```
服务器机器需要以管理员模式运行
Install-WindowsFeature Web-WebSockets
iisreset

2. 将项目根目录的 `start_remote_worker.ps1` 一并复制到目标机器。打开该文件，修改控制平台地址、共享令牌和这台机器的唯一标识。将 `192.168.1.20` 替换为控制平台的实际局域网 IP；每台目标机器必须使用不同的 `WORKER_ID`：

```powershell
$env:CONTROLLER_URL = "ws://192.168.1.20:8000/ws/worker"
$env:WORKER_TOKEN = "请替换为控制端 .env 中相同的 WORKER_TOKEN"
$env:WORKER_ID = "qa-pc-01"
$env:WORKER_NAME = "QA PC 01"
$env:WORKER_MEDIA_MODE = "auto" # 优先 WebRTC，协商失败时自动回退 JPEG
```

3. 在目标机器项目根目录执行脚本：

```powershell
.\start_remote_worker.ps1
```

若 PowerShell 阻止脚本执行，可只对本次启动绕过执行策略：

```powershell
powershell -ExecutionPolicy Bypass -File .\start_remote_worker.ps1
```

4. 保持这个 PowerShell 窗口运行。日志出现 worker connected 或没有持续重连错误时，说明 worker 已正常连入。worker 断线时会每 5 秒自动尝试重连。

5. 在控制平台浏览器打开 `http://localhost:8000`，进入 Agent 页面，点击 Target machines 的 Refresh。勾选已连接的目标电脑，输入任务后点击 Start；各机器的最新画面会显示在屏幕网格中。

## 三、WebRTC 实时画面

远端画面优先通过 WebRTC 从 worker 直接传给浏览器；鼠标和键盘控制仍通过已认证的
WebSocket 控制通道发送。若浏览器不支持 WebRTC、协商失败或网络不允许建立媒体连接，
界面会自动切换到 JPEG 画面，不需要手动操作。

- 同一局域网通常不需要额外配置，但浏览器电脑与目标机器必须允许 WebRTC 的 UDP 流量。
- Windows Defender 防火墙首次询问时，应允许 worker 使用的 Python 在专用网络通信。
- 跨 NAT、VPN 或严格企业防火墙时应部署 TURN。控制平台的 `.env` 可通过标准
     `RTCIceServer` JSON 同时配置浏览器和 worker：

```dotenv
WEBRTC_ICE_SERVERS=[{"urls":"stun:stun.example.com:3478"},{"urls":"turn:turn.example.com:3478","username":"agent","credential":"replace-me"}]
```

TURN 凭据会发送给已打开控制页面的浏览器，因此应使用短期凭据，并通过 HTTPS/WSS 访问
控制平台。修改配置或安装 WebRTC 依赖后，需要重启控制平台和所有 worker。

若 worker 日志出现 `Remote candidate "...local" could not be resolved`，说明浏览器发布了
mDNS 隐藏的 ICE 地址，而 VM 无法跨越虚拟网络解析该地址。系统默认使用 Cloudflare STUN
生成可路由的数字 IP 候选，因此单条 `.local` 警告不代表协商失败。若仍无法建立连接，说明
当前 NAT 或防火墙不允许点对点 UDP，需要在控制端设置带凭据的
`WEBRTC_ICE_SERVERS` TURN 配置；保持 `WORKER_MEDIA_MODE=auto` 即可继续使用 WebRTC。

## 四、使用限制与排查

- worker 必须在目标机器的**已登录桌面会话**中运行。若用 Windows 服务、锁屏会话或 RDP 断开后的非交互会话运行，`pyautogui` 可能无法看到或操作正确桌面。
- 目标机器的屏幕必须保持可用；锁屏、睡眠和安全桌面弹窗会阻止截图或自动化操作。
- WebRTC 在临时抓屏失败时会显示 `LOST SCREEN`，并在桌面恢复后自动继续，不会因单次失败终止视频轨道。
- 若通过 Windows RDP 连接目标机器，最小化 RDP 客户端可能让 Windows 停止渲染远程桌面。需要在运行 RDP 客户端的电脑上以管理员身份设置 `HKLM\Software\Microsoft\Terminal Server Client` 下的 DWORD `RemoteDesktop_SuppressWhenMinimized=2`；64 位 Windows 上若使用 32 位客户端，还需在 `HKLM\Software\Wow6432Node\Microsoft\Terminal Server Client` 设置相同值，然后重启 RDP 客户端。
- 若使用 Hyper-V、VMware 或 VirtualBox，请关闭“窗口最小化时暂停/挂起虚拟机”一类选项。无论使用哪种方式，VM 内的 Windows 会话都不能锁屏或注销。
- Agent 页面没有机器时，先检查目标机器的 `CONTROLLER_URL` IP 和 `WORKER_TOKEN`，再从目标机器执行 `Test-NetConnection 192.168.1.20 -Port 8000` 验证网络与防火墙。
- 同一个 `WORKER_ID` 后连接的机器会替换先连接的机器，因此请为每台机器配置唯一 ID。
- 不应在目标机器运行 `run.py`；那会额外启动一个独立控制平台，不能让当前控制端管理该机器。

worker 会主动向控制平台发起连接。请勿暴露未认证的控制平台；只要目标电脑与控制平台之间经过
不受信任的网络，就应使用 `wss://`。

# AI Computer Use Agent

基于 Azure OpenAI 的智能自动化代理，支持 `computer-use-preview`（CUA）、`GPT-5.4`、`GPT-5.6 Luna/Terra/Sol` 和 `GPT-6 Astra`。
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
| `aiortc` + `av` | WebRTC 桌面视频与视频帧编码；协商失败时自动回退到 JPEG |

### 2. 配置

在项目根目录创建 `.env` 文件：

```dotenv
# ── Azure OpenAI 公共配置 ──────────────────────────────────
AZURE_OPENAI_ENDPOINT=https://<your-resource>.openai.azure.com
AZURE_OPENAI_API_KEY=<your-api-key>

# 使用 Azure OpenAI Responses API 原生 token delta 流式传输
STREAM_RESPONSES=true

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

# ── 新增 GPT Computer 模型（值为 Azure deployment name）────────────
GPT56_LUNA_MODEL=gpt-5.6-luna
GPT56_TERRA_MODEL=gpt-5.6-terra
GPT56_SOL_MODEL=gpt-5.6-sol
GPT6_ASTRA_MODEL=gpt-6-astra

# 每个模型默认使用 short 价格；长上下文部署请改成 long。
GPT56_LUNA_CONTEXT_TIER=short
GPT56_TERRA_CONTEXT_TIER=short
GPT56_SOL_CONTEXT_TIER=short
GPT6_ASTRA_CONTEXT_TIER=short

# 可选：每个模型也支持独立的 API_VERSION 和 REASONING_EFFORT。
# 例如：GPT56_LUNA_API_VERSION=2025-04-01-preview
#       GPT56_LUNA_REASONING_EFFORT=medium

# ── 模型选择 ────────────────────────────────────────────────
MODEL_MODE=cua                    # cua / gpt54 / gpt5.6luna / gpt5.6terra / gpt5.6sol / gpt6astra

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

### 新模型价格（USD / 100 万 tokens）

| 模型 | 上下文 | Input | Cached Input | Cache writes | Output |
|------|--------|------:|-------------:|-------------:|-------:|
| GPT-5.6 Luna | Short | $0.20 | $0.02 | $0.25 | $1.20 |
| GPT-5.6 Luna | Long | $0.40 | $0.04 | $0.50 | $1.80 |
| GPT-5.6 Terra | Short | $2.00 | $0.20 | $2.50 | $12.00 |
| GPT-5.6 Terra | Long | $4.00 | $0.40 | $5.00 | $18.00 |
| GPT-5.6 Sol | Short | $5.00 | $0.50 | $6.25 | $30.00 |
| GPT-5.6 Sol | Long | $10.00 | $1.00 | $12.50 | $45.00 |
| GPT-6 Astra Standard | Short | $10.00 | $1.00 | $12.50 | $50.00 |
| GPT-6 Astra Standard | Long | $20.00 | $2.00 | $25.00 | $75.00 |

Agent 会读取 API usage 中的 cached/cache-write token 明细并按对应价格分类计算。上下文价格档位由各模型的 `*_CONTEXT_TIER` 环境变量选择，默认是 `short`。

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

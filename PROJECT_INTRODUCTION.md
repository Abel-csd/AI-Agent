# AI Computer Use Agent 项目介绍

## 1. 项目概述

AI Computer Use Agent 是一个基于 Azure OpenAI 的桌面智能自动化平台。用户只需用自然语言描述任务，Agent 即可通过“屏幕截图、模型理解、动作执行、结果反馈”的循环，直接操作 Windows 桌面应用和网页界面。

项目不依赖 Playwright 等浏览器自动化框架，而是使用 `mss` 获取真实桌面画面，并通过 `pyautogui` 执行鼠标和键盘操作。因此，它既能处理浏览器任务，也能覆盖传统桌面软件、跨应用流程以及难以通过 DOM 或固定接口自动化的场景。

系统采用集中式控制平台与远端 Worker 相结合的架构：控制端负责 Web 管理界面、Azure OpenAI 调用、任务编排与数据管理；每台目标 Windows 电脑运行轻量 Worker，负责桌面画面采集和本机操作执行。

## 2. 项目目标

- 通过自然语言降低桌面自动化任务的编写和维护成本。
- 使用视觉模型适应界面位置、布局和内容的动态变化。
- 集中管理多台目标电脑，并允许不同机器并发执行任务。
- 复用成功任务的操作步骤，减少重复模型调用和执行成本。
- 完整记录执行过程、步骤、模型输出和费用，便于追踪与复盘。
- 通过模型策略和阶段化架构支持后续模型与执行能力扩展。

## 3. 核心能力

### 3.1 自然语言驱动的桌面操作

用户输入任务描述后，Agent 自动分析目标、识别当前屏幕状态并决定下一步操作。当前支持点击、双击、移动、拖拽、滚动、文本输入和组合键等常用桌面动作。

### 3.2 多模型策略

系统通过统一的 `ModelStrategy` 抽象屏蔽不同模型的工具定义、提示词、动作解析和计费差异。目前支持以下模式：

- `computer-use-preview`（CUA）
- GPT-5.4
- GPT-5.6 Luna
- GPT-5.6 Terra
- GPT-5.6 Sol
- GPT-6 Astra

模型部署名称、API 版本、推理强度和上下文价格档位均可通过环境变量配置。

### 3.3 远端机器集中管理

目标电脑通过已认证的 WebSocket 主动连接控制端。控制端可查看在线机器、选择目标机器并下发任务。每次任务绑定一台目标机器，不同机器之间可并发运行，且各自保留独立的状态、步骤和对话记录。

### 3.4 实时桌面与人工接管

远端桌面画面优先使用 WebRTC 传输；协商失败或网络不支持时自动回退到 JPEG 帧流。用户可以在没有 AI 任务运行时申请独占人工控制，直接向远端机器发送鼠标和键盘输入。

### 3.5 阶段化任务执行

一次任务按以下阶段执行：

1. 初始化执行上下文与模型策略。
2. 查询团队范围内的任务记忆，并尝试回放已保存步骤。
3. 对未命中或回放失败的任务进行描述优化。
4. 获取初始截图并请求模型生成计划或动作。
5. 循环执行动作、重新截图并交由模型判断下一步。
6. 汇总结果、费用和执行步骤，生成执行报告。

### 3.6 任务记忆与成本优化

成功执行的步骤可作为候选记录，由用户决定是否保存。后续相似任务命中缓存后，可直接回放历史动作，并在执行过程中进行视觉验证；验证失败时自动回退到完整的 AI 执行流程。

系统按模型统计输入、缓存输入、缓存写入和输出 Token，并计算任务总费用，帮助评估不同模型和自动化策略的成本。

### 3.7 团队用例与执行报告

平台支持创建团队并维护团队专属测试用例。任务记录和回放匹配按团队隔离，便于不同业务或测试小组管理各自的自动化资产。每次完成、失败或取消的执行都会生成报告，保存状态、步骤、AI 消息和错误日志等信息。

## 4. 系统架构

```mermaid
flowchart LR
    U[用户浏览器] <-->|REST / WebSocket| C[FastAPI 控制平台]
    C <-->|Responses API| A[Azure OpenAI]
    C <-->|认证 WebSocket / RPC| W1[Windows Worker A]
    C <-->|认证 WebSocket / RPC| W2[Windows Worker B]
    W1 --> D1[目标桌面 A]
    W2 --> D2[目标桌面 B]
    W1 -. WebRTC / JPEG .-> U
    W2 -. WebRTC / JPEG .-> U
    C --> S[(任务记忆 / 团队 / 报告)]
```

### 控制平台

- 提供 FastAPI REST API、WebSocket 通道和前端静态资源。
- 调用 Azure OpenAI 完成任务分析、视觉推理和动作规划。
- 管理远端 Worker、人工控制租约、任务生命周期和媒体协商。
- 保存团队、任务记忆和执行报告。

### 远端 Worker

- 在目标 Windows 用户桌面会话中运行。
- 主动连接控制端并使用共享令牌完成注册。
- 执行截图、鼠标和键盘操作。
- 提供 WebRTC 视频流，并支持 JPEG 画面回退。
- 断线后自动重连控制端。

### Agent 核心

- `ComputerUseAgent` 负责流程编排和状态通知。
- `phase_cache`、`phase_analysis`、`phase_planning`、`phase_execution` 分别处理缓存、分析、规划和执行阶段。
- `ModelStrategy` 负责适配不同模型。
- `ActionExecutor` 负责坐标转换和本机动作执行。
- `ReplayEngine` 负责历史步骤回放与视觉验证。
- `CostTracker` 负责 Token 和费用汇总。

## 5. 技术栈

| 层级 | 技术 |
|---|---|
| AI 服务 | Azure OpenAI Responses API、Azure Identity |
| 后端 | Python、FastAPI、Uvicorn、Pydantic |
| 实时通信 | WebSocket、WebRTC、MJPEG/JPEG |
| 桌面能力 | mss、Pillow、pyautogui、pyperclip |
| 前端 | HTML、CSS、原生 JavaScript |
| 数据存储 | JSON 文件 |

## 6. 目录结构

```text
AI Agent V2/
├── run.py                         # 控制平台启动入口
├── start_remote_worker.ps1        # Windows Worker 启动脚本
├── backend/
│   ├── app.py                     # FastAPI 应用与静态资源注册
│   ├── config.py                  # 环境变量与模型配置
│   ├── remote_worker.py           # 远端桌面 Worker
│   ├── api/
│   │   ├── routes.py              # REST API
│   │   └── websocket.py           # 浏览器和 Worker WebSocket
│   ├── agent/                     # Agent 编排、模型、动作与存储模块
│   └── models/                    # API 数据模型
├── frontend/                      # Web 管理界面
├── data/                          # 任务记忆、团队和报告数据
└── tests/                         # 自动化测试
```

## 7. 典型应用场景

- Windows 桌面应用的端到端测试与回归验证。
- 无稳定 API 或自动化接口的业务系统操作。
- 浏览器与桌面应用之间的跨系统数据录入。
- 多台测试机、实验机或办公终端的集中任务调度。
- 高频重复操作的步骤沉淀、验证与回放。
- AI 桌面操作模型的能力、成本和稳定性评估。

## 8. 快速启动

### 控制平台

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py
```

在项目根目录创建 `.env`，至少配置：

```dotenv
AZURE_OPENAI_ENDPOINT=https://<your-resource>.openai.azure.com
AZURE_OPENAI_API_KEY=<your-api-key>
AUTH_METHOD=key
MODEL_MODE=cua
HOST=0.0.0.0
PORT=8000
WORKER_TOKEN=<long-random-secret>
```

启动后访问 `http://localhost:8000`。

### 远端 Worker

在目标电脑配置控制端地址、共享令牌和唯一机器标识：

```powershell
$env:CONTROLLER_URL = "ws://<controller-ip>:8000/ws/worker"
$env:WORKER_TOKEN = "<same-secret-as-controller>"
$env:WORKER_ID = "qa-pc-01"
$env:WORKER_NAME = "QA PC 01"
.\.venv\Scripts\python.exe -m backend.remote_worker
```

更完整的模型配置、网络配置和 Worker 部署步骤请参阅 `README.md`。

## 9. 安全与运行限制

- Worker 必须运行在已登录且未锁屏的交互式桌面会话中。
- 每台目标机器必须使用唯一的 `WORKER_ID`。
- 控制端和 Worker 必须配置相同且足够长的随机 `WORKER_TOKEN`。
- 跨不可信网络部署时应使用 HTTPS/WSS，并为 WebRTC 配置安全的 STUN/TURN 服务。
- TURN 凭据会提供给浏览器，应优先使用短期凭据。
- 当前数据使用本地 JSON 文件存储，适合原型验证和小规模使用；生产部署应进一步考虑数据库、访问控制、审计、备份和任务队列。
- 桌面自动化会真实操作目标机器，应在隔离环境中验证任务，并谨慎处理删除、支付、授权等高风险动作。

## 10. 项目价值

AI Computer Use Agent 将视觉理解、自然语言推理与真实桌面控制整合为统一平台。相比基于固定脚本或页面元素定位的传统自动化方式，它能够覆盖更广泛的桌面环境，并通过任务记忆、模型策略、远端 Worker 和执行报告逐步形成可管理、可复用、可追踪的自动化能力。
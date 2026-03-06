# AI Computer Use Agent

基于 Azure OpenAI `computer-use-preview` 模型的智能自动化代理。
通过原生屏幕截图 (mss) + 鼠标键盘控制 (pyautogui) 直接操作操作系统 UI，无需依赖 Playwright 或任何浏览器自动化工具。

## 📋 架构概览

```
用户 (前端) ──WebSocket──> FastAPI 后端
                              │
                              ├─ AI Agent Core (调用 Azure OpenAI)
                              │    ├─ 发送任务 + 屏幕截图 → 模型
                              │    ├─ 接收模型操作指令
                              │    └─ 循环: 执行→截图→反馈→下一步
                              │
                              ├─ Action Library (动作库)
                              │    └─ 将模型指令转为 pyautogui 原生操作
                              │
                              ├─ Task Memory (任务记忆)
                              │    └─ 成功步骤保存 & 复用
                              │
                              ├─ mss (屏幕截图)
                              │    └─ 截取整个屏幕，缩放后发给模型
                              │
                              └─ pyautogui (鼠标/键盘控制)
                                   └─ 执行点击/输入/滚动/拖拽等操作
```

## 🏗️ 项目结构

```
AI Agent V2/
├── backend/
│   ├── app.py                  # FastAPI 主应用 (REST + WebSocket)
│   ├── config.py               # 配置管理
│   ├── agent/
│   │   ├── action_library.py   # 动作库 (全部 computer-use 操作)
│   │   ├── core.py             # AI Agent 核心循环逻辑
│   │   └── task_memory.py      # 任务记忆 (保存/匹配/回放)
│   └── models/
│       └── schemas.py          # Pydantic 数据模型
├── frontend/
│   ├── index.html              # 主页面
│   ├── css/style.css           # 样式
│   └── js/app.js               # 前端交互逻辑
├── data/
│   └── task_memory.json        # 已保存的操作步骤
├── .env.example                # 环境变量模板
├── requirements.txt            # Python 依赖
├── run.py                      # 启动入口
└── README.md
```

## 🚀 快速开始

### 1. 环境准备

```bash
# 创建虚拟环境
python -m venv venv
venv\Scripts\activate       # Windows
# source venv/bin/activate  # macOS/Linux

# 安装依赖
pip install -r requirements.txt
```

### 2. 配置

复制 `.env.example` 为 `.env` 并填写你的 Azure OpenAI 配置：

```bash
copy .env.example .env
```

必须配置的项目：
- `AZURE_OPENAI_ENDPOINT` — 你的 Azure OpenAI 终结点
- `AZURE_OPENAI_API_KEY` — API 密钥 (或使用 `AUTH_METHOD=aad` 通过 Azure AD 认证)
- `AZURE_OPENAI_MODEL` — 部署名称 (默认 `computer-use-preview`)

### 3. 启动

```bash
python run.py
```

打开浏览器访问 `http://localhost:8000`

## 🎯 工作流程

1. **用户输入**: 在前端页面描述想要完成的任务
2. **缓存检查**: 系统检查是否有相同/相似任务的历史记录
   - 如果找到 → 直接回放已保存的操作步骤
   - 如果未找到 → 进入 AI 驱动模式
3. **AI 规划**: 模型接收任务描述 + 屏幕截图，返回第一个操作
4. **执行循环**:
   - 通过 pyautogui 执行操作 (点击/输入/滚动等)
   - 通过 mss 截取当前屏幕
   - 截图回传给 AI 验证操作结果
   - AI 判断成功 → 返回下一步操作
   - AI 判断失败 → 返回替代操作重试
5. **任务完成**: 保存成功的操作步骤序列到记忆库
6. **下次复用**: 相同需求直接调用已保存的步骤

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
| `screenshot` | 请求截图 |
| `wait` | 等待指定时间 |

## ⚠️ 注意事项

- 需要先申请 Azure OpenAI `computer-use-preview` 模型的访问权限
- 模型目前仅在 `eastus2`、`swedencentral`、`southindia` 区域可用
- 建议在低权限的测试环境中运行
- Agent 会直接操作您的电脑屏幕，请确保操作环境安全
- 安全检查 (safety checks) 目前设置为自动确认，生产环境应改为用户确认
- 使用 pyautogui 输入非 ASCII 文本 (如中文) 时侚自动通过剪贴板粘贴

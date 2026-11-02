# 远端 Worker 部署

FastAPI 服务作为本地控制平台，负责提供管理界面并调用 Azure OpenAI。每台目标 Windows
电脑运行一个 worker，worker 只负责截取和操作本机桌面。可在 Agent 页面中选择多台
已连接的电脑，同时下发同一个任务。

## 自定义模型

在 Agent 页面的 Model 下拉框选择 **Custom Model**，填写名称、Endpoint、
Model / deployment、Key 和执行协议。新增模型默认使用 OpenAI compatible v1 接口，
不需要选择 Service 或填写 API Version，也支持 Azure v1。Endpoint 应填写 API base URL，
例如 `https://your-resource.services.ai.azure.com/openai/v1/` 或 `https://api.openai.com/v1`，
不要添加 `/responses`。编辑已有版本化 Azure 模型时保留原连接模式和 API Version，
不会自动迁移已有配置。
模型必须支持 Responses API 和所选的 `computer` 或 `computer_use_preview` 工具，
普通聊天模型不能直接作为桌面执行模型。分析和回放验证模型仍使用原有环境配置。

Key 默认隐藏，只有按住眼睛按钮（鼠标、触屏或键盘空格 / Enter）时才显示，松开即隐藏；
关闭对话框或提交后会清空输入。已有模型可在同一对话框中确认删除；内置模型删除后不再
出现在列表中，但不修改 `.env`。已开始的任务不受删除影响。

点击下方已添加的模型即可回填参数，修改后点击 **Save changes**；模型 ID 保持不变。
模型选择菜单和已添加模型列表均将自定义模型按新增时间倒序排列，最新添加的显示在最上方；
内置模型保持原有顺序排列在后，刷新后顺序不变，编辑已有模型不会改变位置。
编辑时 Key 留空会保留已保存的值，输入新 Key 则替换原值，不会回传已有明文 Key。
点击 **New model** 可切回新增模式。内置模型参数仍由 `.env` 管理。

自定义参数和 Key 保存在控制端 `data/models.json` 中，重启后保留。该文件含明文凭据，
请限制文件访问权限，不要提交或共享；前端列表和 API 响应不会返回 Key。控制台当前没有
用户级权限隔离，仅应开放给可信用户；远程访问应使用 HTTPS。Token pricing 默认为 0，
需要准确费用时请填写服务商价格。

## Reports 执行记录

新生成报告的 **STEPS** 和任务完成计数仅统计可回放的执行 Action / checkpoint，
不计入初始或后续纯截图调用以及最终 AI `verify` 记录；同一次调用的批量操作只计一次。
截图、最终结论和完整执行证据仍保留，历史报告已保存的计数不自动改写。

Agent 页的任务描述下方提供 **Test Case ID (optional)**，可以留空。任务成功完成后，
选择保存 **Cost saving** 时会将该 ID 与回放步骤一起保存；不保存时不会更新 case 库。
再次执行时，优先在当前 Team 中按 ID 精确匹配并复用保存的步骤，不跨 Team 匹配。
ID 区分大小写，首尾空格会去除。同一 Team 下相同 ID 再次保存时更新同一条 case。
ID 留空或未命中时，继续按原有文本相似度（至少 85%）筛选候选，
再由 AI 确认操作、输入值和预期结果是否为同一 case；只有明确确认后才执行回放。
AI 不确认或确认请求失败时，转入正常 AI 执行，匹配请求费用计入本次任务用量。
从保存的 case 列表加载任务时会同时回填 ID，旧记录没有 ID 时保持空白。
Teams 的 case 卡片最上方显示 **Test Case ID**（位于任务描述之前），字体与 **Execution steps** 一致，没有 ID 时该值留空。
点击 **Edit** 可修改或清空 ID（最多 200 字符）；同一 Team 内不能重复使用非空 ID，
不同 Team 可以使用相同 ID。修改 ID 不改变内部记录标识、已有回放步骤或历史报告。
旧客户端仅提交任务描述时会保留原 ID。

中间 **AI Conversation** 仅在滚动条位于底部附近时自动跟随新内容；上滑阅读历史时，
新消息、流式输出、图片和完成提示不会强制滚到底部。手动回到底部后恢复自动跟随。
**AI Conversation** 和 **Reports** 在每个执行步骤的消息区域左侧显示 `Step N`、优化步骤原文，以及下方的 `Original step: N`（仅原始步骤序号）。
编号使用 AI 的 `CURRENT_STEP`，不使用模型响应轮次或鼠标操作次数；同一步的多次操作共用一个标记，切换或返回其他步骤时开启新的消息区。
步骤内容区为空时不显示左侧 timeline，也不占据空白高度；rerun / replay 的步骤标记与对应的 Action 内容同步出现。
步骤标记随消息和图片一起滚动；AI 确认 `CURRENT_STEP` 后，同一请求轮次的发送图片提示、图片及流式响应一起归入该步骤，步骤栏从发送图片处开始，而不是从 AI Response 开始。Reports 使用已保存的轮次与步骤映射恢复相同位置，不改变多机器独立日志和上滑阅读行为。
步骤开始前的分析、状态消息及独立图片、回放保存卡也预留相同的左侧步骤栏，和步骤内消息保持左右对齐；窄屏同步缩小预留宽度。
原始序号由分析阶段的独立映射元数据提供，不加入执行指令；新报告和回放保存此映射。旧报告即使缺少 `test_step.iteration` 或整个 `test_step` 事件，也会按日志顺序把截图请求与后续已保存的步骤声明（`CURRENT_STEP`、步骤日志）关联，从发送图片处恢复分区；相同轮次重新开始时独立关联，不跨回放或重新分析阶段。缺少可靠原始编号时显示 `—`，不猜测或改写历史记录。

中间 **AI Conversation** 会按请求顺序列出实际发送给 AI 的图片，
包括首次执行、后续操作、上下文恢复以及 replay 验证（含重试）的图片。
图片卡片与上下对话日志保持相同的居中宽度和左右边界，可折叠，不会替换远端机器实时预览；请求失败时仍保留已提交的图片日志。
这些图片随执行日志持久保存，重新打开 report 后仍可查看；旧的纯文本日志保持兼容。
每条报告独立保存为 `data/reports/<report_id>/report.json`，图片保存到同目录下的 `images/`，不再以内嵌 Base64 增大日志 JSON。
报告列表只读取 `data/reports/index.sqlite3` 中的摘要，详情只读取选中的报告；图片通过同一报告的图片接口按需加载，并使用私有浏览器缓存。
首次使用新存储时会事务化迁移旧历史，保留原 `data/reports.json` 不变作为备份；迁移失败不会发布部分索引，修复原因后可重试。
迁移完成后，新建、查看和删除报告均不再读取或更新旧文件。删除报告会同时删除其独立文档和图片，不影响旧备份。
备份新历史时请一并备份整个 `data/reports/`；不要单独删除索引或将旧备份当作当前报告库。
Reports 列表在 **Test case** 列内、任务描述前同一行显示本次输入的 **Test Case ID**，日志详情也显示同一 ID；未填写或旧报告未保存 ID 时显示 `—`，不猜测或补写历史 ID。图片可能包含桌面敏感信息，
请按与报告相同的访问权限保护 `data/reports/` 和旧 `data/reports.json` 备份。

在 Reports 页的 **TEAM** 表头展开筛选菜单，可勾选一个或多个组，仅显示所选组的记录；
默认显示 **All teams**，也可取消全选。Team、下拉箭头和选择状态在同一行显示，点击菜单外任意位置可关闭菜单。
刷新记录时会保留当前筛选，已删除组的历史记录仍可筛选查看。
点击记录会打开日志弹窗，不再跳转到页面底部；可在弹窗内滚动查看日志，通过 **Close** 或 **Esc** 关闭并返回列表。
报告日志与 **AI Conversation** 复用相同的分类活动卡片和图片卡片，保留历史时间；费用信息在报告内归入 **Usage** 卡片，不影响实时用量面板。
报告保存和旧报告导入保留结构化 observation 字段及原始文本，不修改传入的执行记录。此前已删除的历史字段不会自动恢复。
新报告完整保存 `📝 AI says:` 原文，包括 `FINAL_VERDICT`、`OBSERVED_OUTCOME`、步骤结果表和失败说明；仅保存最终完整消息，不重复保存流式片段。
首次运行和 Replay 的完整 AI 消息在 AI Conversation 与 Reports 中统一渲染常见 Markdown：
标题、加粗、行内代码、列表、代码块及表格。表头保持单行，正文单元格正常换行，表格提供边框和窄屏横向滚动；
流式片段仍显示纯文本，最终消息到达后渲染，保留原有上滑阅读行为。
原始日志不改写，重新打开历史报告也使用此显示方式；输入 HTML 仅作为文字展示，不执行脚本或加载其中的图片。
Replay 成功完成时，会根据本次执行和验证证据自动输出 `📝 AI says:` 总结，包含
`FINAL_VERDICT`、最后一次已验证观察，以及按保存的 `test_step_indices` 汇总的
**Steps / Test step / Actual result / Status** 表格；同一测试步骤的多次 Action 合并为一行。
**Actual result** 仅显示该组最后一条 Action 的本次结果，不拼接中间结果；
**Status** 仍根据整组执行与验证记录判断，不因只显示最后结果而隐藏前面的失败或未验证状态。
总结使用本次最终验证回复，不复用历史 observation，也不新增 AI 请求或 Steps 计数。
未验证的等待或缺少当前证据的步骤标为 **NOT VERIFIED**；被吸收的等待仅在其就绪条件
随前一步一起验证成功时标为 **PASS**。缺少可靠步骤映射的旧 Action 归入 `—`，不猜测编号。
Replay 失败转入 AI 接管或取消时，不提前生成成功总结；AI 接管仍使用原有最终输出。
总结同时显示在 AI Conversation 和新生成的 Reports 中，历史报告不自动补写。
旧报告的 `AI:`、`Reasoning:` 和步骤标签在显示时兼容转换，不改写历史数据；旧报告未保存的 AI 原文无法自动恢复。
报告的图片卡片与对话活动卡片使用相同的居中宽度，截图在卡片内居中。若手动补入已确认的历史总结，日志以 `source: user_provided` 标记来源，不改变原报告的判定。
每条 case 下方及日志详情中会显示执行方式：**Full AI** 表示首次执行（未使用 replay），
**Cost saving** 表示使用 replay，**Cost saving + AI** 表示 replay 失败后又调用 AI 继续执行。
Replay 自身的结果验证不算 AI 接管；失败或取消的记录也保留实际已进入的执行方式。
历史记录会根据已有日志识别，缺少足够日志的旧记录显示 **Unknown**，不修改原有历史数据。

Agent 页右侧 **Usage → Current cost** 同时显示累计费用和 **Input / Cached / Output / Total tokens**，
包含回放验证、分析和执行阶段的用量。Cached 为 Input 中命中模型输入缓存的部分，已包含在 Input 和 Total 中，
不会重复相加，也不等同于历史步骤回放。用量随当前机器实时更新；开始新任务或清空日志时归零。
下方 **Response usage** 中的 input/output/total 为单次响应的用量与费用；
`running total` 与 **Current cost** 使用同一全任务累计口径（回放验证 + Analysis cost + 执行费用），金额统一保留六位小数。
取消任务时，Reports 仍会保存取消前已返回用量的累计费用和 token 明细（包括回放验证），列表费用保留六位小数。
尚未返回用量的请求无法估算实际费用；历史上已保存为零的取消记录不会自动回填。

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

### 多浏览器 WebSocket 隔离与诊断

每个浏览器连接有独立 FIFO 发送队列，最多 **128 条 / 16 MiB**，包含正在发送的消息；
字节限制统计序列化后的 UTF-8 消息，不包含 Python 对象或系统网络缓冲区。
任务日志和 AI 图片广播只入队，不等待客户端接收，因此慢浏览器不再阻塞其他客户端或模型请求。
队列超限或单次发送超过 **5 秒**时，仅关闭该慢连接（`1013`）；不静默丢弃消息，浏览器仍按 3 秒间隔重连。
慢连接断开前未发送完成的消息不会自动补发，但任务原始日志和图片仍随报告保存。

浏览器断开、刷新或重连不再取消已接受的任务；任务由服务端持有，目标机器持续占用，
结束后保存报告并通知当前在线浏览器。同一机器不能重复启动任务。
打开站点时先输入姓名，当前标签页通过 `sessionStorage` 保留姓名，刷新或重连无需重新输入。
机器状态显示 `姓名 · Running` / `姓名 · Busy`，分别表示任务执行和手动占用。
只有与启动者姓名相同的会话可点击 **Stop**；后端也会校验，其他姓名的停止请求被拒绝。
停止请求未指定机器时只停止本人任务；混合包含他人任务的目标列表整体拒绝，不部分取消。
**姓名是自报身份，不是登录认证：任何人输入相同姓名都能停止该姓名的任务。**
姓名去除首尾空格后区分大小写，最长 100 字符；连接确认后不能通过后续消息更换姓名。
此方案仅适用于可信用户，真正的账号级隔离仍需接入可信登录身份。
主动 Stop 或服务正常关闭仍会取消任务并尝试保存报告；进程被强制终止不保证保存。
断开的浏览器不会自动保存或更新 Cost Saving case，其未完成的保存提示失效；已有 case 数据不变。

默认日志记录连接标识、客户端 IP/端口、路径及关闭码/原因；慢发送和失败还记录消息类型、
`message_bytes`、`queue_ms` 和 `send_ms`，不记录消息正文、截图 Base64 或凭据。
要临时记录每条成功发送的耗时和大小，在控制端启动前设置：

```powershell
$env:CONTROLLER_WS_DEBUG = "1"
python run.py
```

排查结束后移除该环境变量并重启，可减少高频日志：

```powershell
Remove-Item Env:CONTROLLER_WS_DEBUG -ErrorAction SilentlyContinue
```

`1013` 表示本应用检测到慢连接，`1011: keepalive ping timeout` 则来自 WebSocket 协议心跳；
本次隔离没有延长或关闭协议心跳。仅收到 `1006`、没有关闭原因时，日志会注明原因不可用，
不能据此反推出协议层超时原因。

## 四、使用限制与排查

- 长 case 会自动切换图片上下文，避免 Azure 返回 `Exceeded maximum number of images (50)`。
     控制端设置 `RESPONSE_CHAIN_MAX_IMAGES=40` 可指定每条响应链的图片预算（默认 40，限制为 1–45）。
     初始截图计入预算；下一张截图将超预算时，新建独立响应链，只发送最新截图及文本续接记录。
     原始任务、当前步骤、历史观察、回放记录及实时动作尝试（含失败和批次内动作）会保留；历史成功不代表当前画面已验证。
     切换本身不会重新执行动作，不重置步数、费用或剩余执行预算。日志会显示 `Image context handoff`。
     正常工具结果仍使用原响应链；新链不发送旧 `computer_call_output`，避免工具调用 ID 失配。
     若提前收到明确的图片数量超限或 `previous_response_not_found`（服务端找不到上一条响应）错误，
     仅用同一截图和执行记录新建响应链续接一次，不重做已执行动作；完成确认请求遇到响应丢失时，
     重新抓取当前截图后续接，仍保留“不重复已完成工作”的确认要求。
     其他错误和续接失败不会无限重试。修改代码后需重启控制端，旧的失败记录不会自动恢复。
     修改该配置后需重启控制端，无需修改 Azure 部署或远端 worker。
- worker 必须在目标机器的**已登录桌面会话**中运行。若用 Windows 服务、锁屏会话或 RDP 断开后的非交互会话运行，`pyautogui` 可能无法看到或操作正确桌面。
- 目标机器的屏幕必须保持可用；锁屏、睡眠和安全桌面弹窗会阻止截图或自动化操作。
- WebRTC 在临时抓屏失败时会显示 `LOST SCREEN`，并在桌面恢复后自动继续，不会因单次失败终止视频轨道。
- 若通过 Windows RDP 连接目标机器，最小化 RDP 客户端可能让 Windows 停止渲染远程桌面。需要在运行 RDP 客户端的电脑上以管理员身份设置 `HKLM\Software\Microsoft\Terminal Server Client` 下的 DWORD `RemoteDesktop_SuppressWhenMinimized=2`；64 位 Windows 上若使用 32 位客户端，还需在 `HKLM\Software\Wow6432Node\Microsoft\Terminal Server Client` 设置相同值，然后重启 RDP 客户端。
- 若使用 Hyper-V、VMware 或 VirtualBox，请关闭“窗口最小化时暂停/挂起虚拟机”一类选项。无论使用哪种方式，VM 内的 Windows 会话都不能锁屏或注销。
- Agent 页面没有机器时，先检查目标机器的 `CONTROLLER_URL` IP 和 `WORKER_TOKEN`，再从目标机器执行 `Test-NetConnection 192.168.1.20 -Port 8000` 验证网络与防火墙。
- 多人使用时，`Running` 表示目标机器持有 AI 任务锁，`Busy` 表示手动控制锁；其他浏览器不能抢占。任务结束会释放控制锁，即使报告或回放记录保存失败也不会继续占用机器。
- 若所有人均已停止使用但机器仍显示 `Running`，请在确认不会中断其他任务后重启控制平台以清除旧的内存锁；不要通过抢占锁绕过多人互斥。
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
│   ├── css/                        # 按功能拆分的样式，加载顺序见 index.html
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
| 结果保存 | `task_memory.save_replay_task` | 成功运行后由用户在 Cost Saving 中选择保存；仅成功恢复段使用合并检查点 |

### Cost Saving：步骤目的与验证条件

- 新运行的每次 computer call 使用 `ACTION_PURPOSE` 和 `EXPECTED_OUTCOME` 记录当前动作的具体目的、可观察成功条件，不再把原测试步骤标题当作所有动作的目的。
- 后端将下一轮 `OBSERVED_OUTCOME` 绑定到实际发出的上一调用，补充 `observed_outcome`，不依赖模型生成 API ID。可选的 `OBSERVED_CALL_ID` 若出现必须匹配。最终回复也可补充最后一个动作的观察。保存 case 时，将非空 `observed_outcome` 复制为 `expected_outcome`，原先的预期归档到 `original_expected_outcome`，原观察及调用标识不变；`expected_outcome_basis=original_observation` 标识来源。恢复段内的 `recovery_steps` 同样处理。已有归档的步骤不再次替换，后续手动修改或清空 Expected 会保留。
- `purpose_source` / `observation_source` 区分显式字段与旧格式兼容提取。旧格式仅从 `[Next Actions]` 获取动作目的、从紧邻的 `[Step Verification]` 获取历史观察，不推断缺失的成功条件。
- Replay 将当前截图与 `expected_outcome` 对比，不把历史观察当作本次成功的证据。带成功条件的 Wait 会验证就绪状态；仍在加载、证据不清或空回复会按配置重试，耗尽后回退到 AI 执行。
- Replay 动作全部执行成功、仅画面验证失败时，AI 最终返回 PASS / COMPLETE 后可保存完整恢复轨迹：保留已验证前缀，将实际执行的失败检查点、已吸收的等待和后续 AI 动作合为恢复检查点，下次在恢复段末尾验证，而不是在原失败位置提前中断。恢复段内原调用记录保存在 `recovery_steps`，报告仍保留原始验证失败及恢复证据；未执行的缓存后缀不会混入。执行器报错、部分 batch、取消或 AI 未成功完成时不放开此限制，旧缓存不变。保存仍需用户确认。
- Teams 中详细步骤默认折叠，展开后显示具体目的、动作、Expected、Original Expected (historical) 及所属测试步骤。Expected 可编辑，Original Expected 为只读归档。Replay 验证（含重试及合并的 wait 步骤）会同时将两者提供给 AI：Expected 作为当前验收条件，Original Expected 辅助理解原始意图；冲突时以当前 Expected 为准，仅有 Original Expected 时用它作为待核验条件。成功与否始终以本次截图为依据，历史预期和原观察本身不作为成功证据。
- 已有缓存通过 `task_memory.migrate_observation_expectations(backup_path)` 一次性迁移：先保留原文件备份，再原子替换；不改变动作、步骤顺序、调用标识或历史报告。重复迁移不覆盖已归档的 Expected，也不会改变手动编辑后的值。模型未提供观察、观察为空或只有空白时，保留旧 Expected；代码允许这种情况，不补造观察。没有成功条件的旧 Wait 仍保持原有跳过验证行为。
- 工具结果回传只包含匹配上一响应的 `computer_call_output`，不夹带用于观察关联的普通 user 消息。仅遇到当前 `call_id` 的 `No tool call found` 400 时重发同一结果一次，不重复桌面动作或截图；再次失败交由外层统一报告终态错误。服务端日志记录 response/call/request ID，供排查上游关联故障。

## 代码维护边界

- 对话中的 AI 输出和推理统一使用活动日志卡片；清空日志或切换机器时仍需结束当前动画、清理流状态，并使旧的空闲提示回调失效。
- 实时画面由远端 Worker 的 WebRTC 或 JPEG 回退提供，任务消息中的历史截图不覆盖实时画面。控制端本机的 `/stream` 接口仅为兼容已有客户端保留。
- `ActionExecutor` 通过动作类型动态查找 `_handle_*` 方法；这些方法以及框架注册的路由、校验器不能仅因没有直接调用就删除。
- `ComputerUseAgent.run_task` 的 `start_url` 参数保留用于旧调用兼容，不会单独触发导航；需要打开的地址应写入任务描述。

### 前端样式维护

样式使用普通 CSS，由 [index.html](frontend/index.html) 按固定顺序直接加载，不需要构建工具或 `@import`。

| 文件 | 维护范围 |
|------|----------|
| [base.css](frontend/css/base.css) | 主题变量、基础重置、字体和滚动条 |
| [components.css](frontend/css/components.css) | 通用按钮、表单控件、卡片和弹窗外壳 |
| [layout.css](frontend/css/layout.css) | 导航、页面外壳和通用页面布局 |
| [agent.css](frontend/css/agent.css) | 任务控制区、已保存用例和 Agent 工作区 |
| [remote-screen.css](frontend/css/remote-screen.css) | 目标机器、实时画面、手动控制和画面展开 |
| [conversation.css](frontend/css/conversation.css) | 活动日志、推理提示、动画和回放保存提示 |
| [execution.css](frontend/css/execution.css) | 费用、用量和执行步骤 |
| [model-manager.css](frontend/css/model-manager.css) | 模型选择器和模型管理弹窗 |
| [dialogs.css](frontend/css/dialogs.css) | 通用弹窗内容、表单字段和删除确认 |
| [teams.css](frontend/css/teams.css) | Teams、测试用例和步骤编辑器 |
| [reports.css](frontend/css/reports.css) | 报告列表、筛选和日志详情 |

- 每个属性独占一行；组件状态、动画和响应式规则保留在所属模块内。
- 不随意调整加载顺序：弹窗外壳先于模型编辑器；`dialogs.css` 的表单默认值保持在模型尺寸规则之后；步骤编辑器和报告详情再覆盖通用弹窗样式，以保留既有外观。
- 跨模块共用的低动态效果规则放在 `conversation.css` 的 `prefers-reduced-motion` 分组内。
- 修改模块后递增页面中该样式链接的版本号，避免浏览器沿用缓存。调整样式组织时需核对桌面、窄屏、弹窗及画面展开状态，而不只依赖交互单元测试。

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

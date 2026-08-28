/**
 * AI Computer Use Agent - Frontend Logic
 */

// ════════════════════════ Global State ════════════════════════
let ws = null;
let isRunning = false;
let isStarting = false;
let currentStepCount = 0;
let selectedAgentId = null;
let registeredAgents = new Map();

// ════════════════════════ DOM Elements ════════════════════════
const $ = (sel) => document.querySelector(sel);
const taskInput = $("#taskInput");
const maxIterations = $("#maxIterations");
const btnRun = $("#btnRun");
const btnStop = $("#btnStop");
const statusIndicator = $("#statusIndicator");
const statusText = $("#statusText");
const stepCounter = $("#stepCounter");
const liveStreamImg = $("#liveStreamImg");
const screenshotPlaceholder = $("#screenshotPlaceholder");
const logResizeHandle = $("#logResizeHandle");
const logContainer = $("#logContainer");
const stepsContainer = $("#stepsContainer");
const savedTasksList = $("#savedTasksList");
const agentsList = $("#agentsList");

// ════════════════════════ WebSocket ════════════════════════
function connectWebSocket() {
    const protocol = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${protocol}//${location.host}/ws`;

    ws = new WebSocket(url);

    ws.onopen = () => {
        addLog("Connected to server", "info");
        setStatus("idle", "Ready");
    };

    ws.onclose = () => {
        addLog("Disconnected from server, reconnecting in 3 seconds...", "warning");
        setStatus("error", "Disconnected");
        setTimeout(connectWebSocket, 3000);
    };

    ws.onerror = (err) => {
        addLog("WebSocket connection error", "error");
    };

    ws.onmessage = (event) => {
        try {
            const msg = JSON.parse(event.data);
            handleServerMessage(msg);
        } catch (e) {
            console.error("Failed to parse message:", e);
        }
    };
}

// ════════════════════════ Message Handling ════════════════════════
function handleServerMessage(msg) {
    const { type, data } = msg;

    switch (type) {
        case "status":
            handleStatusUpdate(data);
            break;

        case "step":
            handleStepUpdate(data);
            break;

        case "screenshot":
            updateScreenshot(data.screenshot);
            break;

        case "ai_message":
            if (data.messages) {
                data.messages.forEach((m) => addLog(`🧠 ${m}`, "ai"));
            }
            break;

        case "reasoning":
            if (data.messages) {
                addLog(`💡 ── AI Reasoning Process (round ${data.iteration || '?'}) ──`, "reasoning");
                data.messages.forEach((m) => addLog(`   ${m}`, "reasoning"));
            }
            break;

        case "safety_check":
            if (data.checks) {
                data.checks.forEach((c) =>
                    addLog(`⚠️ Safety check [${c.code}]: ${c.message}`, "warning")
                );
            }
            break;

        case "cached_hit":
            addLog(`📦 ${data.message}`, "success");
            addLog(`   Original task: ${data.task_description}`, "info");
            addLog(`   Steps: ${data.step_count}`, "info");
            break;

        case "testcase_optimized":
            addLog("─".repeat(60), "info");
            addLog("✏️  Test case optimised by AI:", "success");
            addLog("📋 Optimised version:", "ai");
            data.optimized.split("\n").forEach((line) => addLog(`   ${line}`, "ai"));
            addLog("─".repeat(60), "info");
            break;

        case "complete":
            handleComplete(data);
            break;

        case "final_result":
            handleFinalResult(data);
            break;

        case "error":
            addLog(`❌ Error: ${data.message}`, "error");
            break;

        case "tasks_list":
            renderSavedTasks(data.tasks);
            break;

        case "pong":
            break;

        default:
            console.log("Unhandled message type:", type, data);
    }
}

function handleStatusUpdate(data) {
    const statusMap = {
        initializing: "Initialising...",
        analyzing_testcase: "Analysing and optimising test case...",
        launching_browser: "Launching browser...",
        checking_cache: "Checking cache...",
        planning: "AI is planning actions...",
        executing: "Executing actions...",
        retrying: `Retrying step ${data.step_index} (attempt ${data.retry})...`,
        replaying: "Replaying cached actions...",
        replay_failed_fallback: "Cache replay failed, re-executing...",
        cancelling: "Cancelling task...",
        cancelled: data.message || "Task cancelled",
        ai_done: data.message || "AI considers task complete",
    };

    const text = statusMap[data.status] || data.status;
    setStatus("running", text);
    addLog(`📡 ${text}`, "info");
}

function handleStepUpdate(data) {
    currentStepCount = data.step_index;
    stepCounter.textContent = data.total_steps
        ? `Step ${data.step_index} / ${data.total_steps}`
        : `Step ${data.step_index}`;

    // Update screenshot
    if (data.screenshot) {
        updateScreenshot(data.screenshot);
    }

    // Add step card
    addStepCard(data);

    // Log
    const icon = data.success ? "✅" : "❌";
    if (data.is_replay) {
        const label = data.reason || data.action_detail;
        addLog(`${icon} Step ${data.step_index}: ${label} [Replay]`, data.success ? "success" : "error");
    } else {
        addLog(`${icon} Step ${data.step_index}: ${data.action_type} - ${data.reason}`, data.success ? "success" : "error");
    }
}

function handleComplete(data) {
    isRunning = false;
    btnRun.disabled = false;
    btnStop.disabled = true;
    stopStream();

    if (data.success) {
        setStatus("complete", `Task complete (${data.total_steps} steps)`);
        addLog(`🎉 ${data.message}`, "success");
    } else {
        setStatus("error", "Task failed");
        addLog(`💔 ${data.message}`, "error");
    }

    // Refresh saved tasks
    loadSavedTasks();
}

function handleFinalResult(data) {
    if (!isRunning) return; // Already handled via complete
    handleComplete(data);
}

// ════════════════════════ UI Updates ════════════════════════
function setStatus(state, text) {
    statusIndicator.className = `status-dot status-${state}`;
    statusText.textContent = text;
}

function updateScreenshot(base64Data) {
    // No-op: the main view is now a live MJPEG stream (/stream).
    // Individual screenshots from step data are no longer pushed to the display.
}

function addLog(message, level = "info") {
    const entry = document.createElement("div");
    entry.className = `log-entry log-${level}`;
    const time = new Date().toLocaleTimeString("en-US", { hour12: false });
    entry.textContent = `[${time}] ${message}`;
    logContainer.appendChild(entry);
    logContainer.scrollTop = logContainer.scrollHeight;
}

function clearLog() {
    logContainer.innerHTML = "";
    addLog("Log cleared", "info");
}

function addStepCard(data) {
    // Clear placeholder on first insert
    if (stepsContainer.querySelector(".empty-hint")) {
        stepsContainer.innerHTML = "";
    }

    const card = document.createElement("div");
    let stateClass = data.success ? "step-success" : "step-failed";
    if (data.is_replay) stateClass = "step-replay";

    card.className = `step-item ${stateClass}`;
    card.id = `step-${data.step_index}`;

    let badgeClass = data.success ? "badge-success" : "badge-failed";
    let badgeText = data.success ? "Success" : "Failed";
    if (data.is_replay) {
        badgeClass = "badge-replay";
        badgeText = "Replay";
    }

    if (data.is_replay) {
        const label = data.reason || data.action_detail;
        card.innerHTML = `
            <div class="step-header">
                <span class="step-number">Step ${data.step_index}</span>
                <span class="step-badge ${badgeClass}">${badgeText}</span>
            </div>
            <div class="step-detail">${label}</div>
        `;
    } else {
        const reasonHtml = data.reason
            ? `<div class="step-reason"><span class="step-meta-label">Reason:</span> ${data.reason}</div>`
            : "";
        card.innerHTML = `
            <div class="step-header">
                <span class="step-number">Step ${data.step_index}</span>
                <span class="step-badge ${badgeClass}">${badgeText}</span>
            </div>
            <div class="step-action">${data.action_type}</div>
            <div class="step-detail">${data.action_detail}</div>
            ${reasonHtml}
        `;
    }

    stepsContainer.appendChild(card);
    stepsContainer.scrollTop = stepsContainer.scrollHeight;
}

function startStream() {
    screenshotPlaceholder.style.display = "none";
    liveStreamImg.style.display = "block";
    liveStreamImg.src = "/stream?t=" + Date.now(); // unique URL forces a fresh connection
}

function stopStream() {
    liveStreamImg.src = ""; // disconnect from the MJPEG stream
    liveStreamImg.style.display = "none";
    screenshotPlaceholder.style.display = "flex";
}

function resetUI() {
    currentStepCount = 0;
    stepCounter.textContent = "";
    stepsContainer.innerHTML = '<p class="empty-hint">No steps executed yet</p>';
}

function initLogResizer() {
    const logSection = document.querySelector(".log-section");
    const mainContent = document.querySelector(".main-content");
    if (!logResizeHandle || !logSection || !mainContent) return;

    const MIN_HEIGHT = 140;
    const DEFAULT_HEIGHT = 220;
    const savedHeight = parseInt(localStorage.getItem("logSectionHeight") || "", 10);
    const initialHeight = Number.isFinite(savedHeight) ? savedHeight : DEFAULT_HEIGHT;
    logSection.style.height = `${initialHeight}px`;

    let dragging = false;

    const applyHeight = (nextHeight) => {
        const maxHeight = Math.max(MIN_HEIGHT + 20, Math.floor(mainContent.clientHeight * 0.8));
        const clamped = Math.max(MIN_HEIGHT, Math.min(nextHeight, maxHeight));
        logSection.style.height = `${clamped}px`;
        localStorage.setItem("logSectionHeight", String(clamped));
    };

    const onPointerMove = (event) => {
        if (!dragging) return;
        const mainRect = mainContent.getBoundingClientRect();
        const nextHeight = mainRect.bottom - event.clientY;
        applyHeight(nextHeight);
    };

    const stopDrag = () => {
        if (!dragging) return;
        dragging = false;
        logResizeHandle.classList.remove("is-dragging");
        document.body.style.userSelect = "";
        window.removeEventListener("pointermove", onPointerMove);
        window.removeEventListener("pointerup", stopDrag);
        window.removeEventListener("pointercancel", stopDrag);
    };

    logResizeHandle.addEventListener("pointerdown", (event) => {
        event.preventDefault();
        dragging = true;
        logResizeHandle.classList.add("is-dragging");
        document.body.style.userSelect = "none";
        window.addEventListener("pointermove", onPointerMove);
        window.addEventListener("pointerup", stopDrag);
        window.addEventListener("pointercancel", stopDrag);
    });

    window.addEventListener("resize", () => {
        const current = parseInt(logSection.style.height || "0", 10);
        if (current > 0) {
            applyHeight(current);
        }
    });
}

// ════════════════════════ Task Operations ════════════════════════
async function startTask() {
    const task = taskInput.value.trim();
    if (!task) {
        addLog("⚠️ Please enter a task description", "warning");
        return;
    }

    const selectedAgent = registeredAgents.get(selectedAgentId);
    if (!selectedAgent) {
        addLog("⚠️ Please select a registered agent and occupy it before starting", "warning");
        return;
    }

    if (!ws || ws.readyState !== WebSocket.OPEN) {
        addLog("❌ Not connected to server", "error");
        return;
    }

    const ip = selectedAgent.ip ?? selectedAgent.host;
    const port = Number(selectedAgent.port);
    const userId = getClientUserId();
    if (!ip || !Number.isInteger(port) || port < 1 || port > 65535 || !userId) {
        addLog("⚠️ Please occupy the selected agent before starting", "warning");
        return;
    }

    isStarting = true;
    btnRun.disabled = true;
    try {
        const response = await fetch(
            `http://${ip}:${port}/status?user_id=${encodeURIComponent(userId)}`,
            { cache: "no-store" }
        );
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.detail || `HTTP ${response.status}`);
        }
    } catch (error) {
        addLog(`⚠️ The selected agent is not occupied by this session: ${error.message}`, "warning");
        return;
    } finally {
        isStarting = false;
        if (!isRunning) {
            btnRun.disabled = false;
        }
    }

    isRunning = true;
    btnRun.disabled = true;
    btnStop.disabled = false;
    resetUI();
    startStream();

    setStatus("running", "Submitting task...");
    addLog(`🚀 Submit task: ${task}`, "info");

    ws.send(
        JSON.stringify({
            action: "run_task",
            task: task,
            max_iterations: parseInt(maxIterations.value) || 30,
            agent: { host: ip, port: port },
            user_id: userId,
        })
    );
}

function stopTask() {
    if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ action: "stop_task" }));
    }
    addLog("⚠️ Requesting task stop...", "warning");
    setStatus("running", "Cancelling...");
    // UI state will be updated after receiving complete/status message from backend
}

// ════════════════════════ Registered Agents ════════════════════════
async function loadAgents() {
    agentsList.innerHTML = '<p class="empty-hint">Loading agents...</p>';

    try {
        const response = await fetch("/api/agents", { cache: "no-store" });
        if (!response.ok) {
            throw new Error(`HTTP ${response.status}`);
        }
        const data = await response.json();
        renderAgents(data.agents);
    } catch (error) {
        console.error("Failed to load registered agents:", error);
        agentsList.innerHTML = '<p class="empty-hint agent-list-error">Unable to load agents</p>';
    }
}

function renderAgents(agents) {
    agentsList.replaceChildren();
    registeredAgents = new Map(
        (Array.isArray(agents) ? agents : []).map((agent) => [agent.agent_id, agent])
    );

    if (!Array.isArray(agents) || agents.length === 0) {
        selectedAgentId = null;
        agentsList.innerHTML = '<p class="empty-hint">No registered agents</p>';
        return;
    }

    if (!agents.some((agent) => agent.agent_id === selectedAgentId)) {
        selectedAgentId = null;
    }

    agents.forEach((agent) => {
        const item = document.createElement("div");
        item.className = "agent-item";
        item.dataset.agentId = agent.agent_id;
        item.classList.toggle("is-selected", agent.agent_id === selectedAgentId);

        const heading = document.createElement("button");
        heading.type = "button";
        heading.className = "agent-heading";
        heading.setAttribute("aria-pressed", String(agent.agent_id === selectedAgentId));
        heading.addEventListener("click", () => selectAgent(agent.agent_id));

        const name = document.createElement("span");
        name.className = "agent-name";
        name.textContent = agent.meta?.hostname || agent.agent_id;

        const actions = document.createElement("div");
        actions.className = "agent-actions";

        const occupyButton = document.createElement("button");
        occupyButton.type = "button";
        occupyButton.className = "agent-action agent-occupy";
        occupyButton.textContent = "occupy";
        occupyButton.addEventListener("click", () => controlAgent(agent, "occupy", item));

        const releaseButton = document.createElement("button");
        releaseButton.type = "button";
        releaseButton.className = "agent-action agent-release";
        releaseButton.textContent = "release";
        releaseButton.addEventListener("click", () => controlAgent(agent, "release", item));

        heading.appendChild(name);
        actions.append(occupyButton, releaseButton);
        item.append(heading, actions);
        agentsList.appendChild(item);
    });
}

function selectAgent(agentId) {
    selectedAgentId = agentId;
    agentsList.querySelectorAll(".agent-item").forEach((item) => {
        const isSelected = item.dataset.agentId === selectedAgentId;
        item.classList.toggle("is-selected", isSelected);
        item.querySelector(".agent-heading")?.setAttribute("aria-pressed", String(isSelected));
    });
}

async function controlAgent(agent, action, item) {
    const buttons = item.querySelectorAll(".agent-action");
    buttons.forEach((button) => { button.disabled = true; });

    try {
        const ip = agent.ip ?? agent.host;
        const port = Number(agent.port);
        if (!ip || !Number.isInteger(port) || port < 1 || port > 65535) {
            throw new Error("Agent IP or port is invalid");
        }

        const clientUserId = getClientUserId(action === "occupy");
        if (!clientUserId) {
            throw new Error("Please occupy a machine before releasing it");
        }

        const endpoint = `http://${ip}:${port}/${action}`;
        const response = await fetch(`${endpoint}?user_id=${encodeURIComponent(clientUserId)}`, {
            method: "POST",
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.detail || `HTTP ${response.status}`);
        }

        if (action === "occupy") {
            selectAgent(agent.agent_id);
            addLog(`已占用机器：${agent.meta?.hostname || agent.agent_id}`, "success");
        } else {
            addLog(`已释放机器：${agent.meta?.hostname || agent.agent_id}`, "success");
        }
    } catch (error) {
        addLog(`${action === "occupy" ? "占用" : "释放"}机器失败：${error.message}`, "error");
    } finally {
        buttons.forEach((button) => { button.disabled = false; });
    }
}

// ════════════════════════ Saved Tasks ════════════════════════
function loadSavedTasks() {
    if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ action: "get_tasks" }));
    } else {
        // Load via HTTP
        fetch("/api/tasks")
            .then((res) => res.json())
            .then((data) => renderSavedTasks(data.tasks))
            .catch((err) => console.error("Failed to load tasks:", err));
    }
}

function renderSavedTasks(tasks) {
    if (!tasks || tasks.length === 0) {
        savedTasksList.innerHTML = '<p class="empty-hint">No saved tasks</p>';
        return;
    }

    savedTasksList.innerHTML = tasks
        .map(
            (t) => `
        <div class="saved-task-item" data-desc="${escapeAttr(t.task_description)}">
            <div class="task-desc">${escapeHtml(t.task_description)}</div>
            <div class="task-meta">
                ${t.step_count} steps  ·  success ${t.success_count} times  ·  ${formatDate(t.created_at)}
            </div>
        </div>
    `
        )
        .join("");

    // Attach click listeners after DOM is built so any description text is safe
    savedTasksList.querySelectorAll(".saved-task-item").forEach((el) => {
        el.addEventListener("click", () => reuseTask(el.dataset.desc));
    });
}

function reuseTask(description) {
    taskInput.value = description;
    addLog(`📦 Loaded saved task: ${description}`, "info");
}

// ════════════════════════ Utility Functions ════════════════════════
function getClientUserId(createIfMissing = false) {
    const storageKey = "agentClientUserId";
    let userId = sessionStorage.getItem(storageKey);
    if (!userId && createIfMissing) {
        userId = globalThis.crypto?.randomUUID?.() || `web-${Date.now()}-${Math.random().toString(16).slice(2)}`;
        sessionStorage.setItem(storageKey, userId);
    }
    return userId;
}

function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str;
    return div.innerHTML;
}

function escapeAttr(str) {
    // Safely encode a string for use inside a double-quoted HTML attribute
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");
}

function formatDate(isoStr) {
    if (!isoStr) return "";
    try {
        const d = new Date(isoStr);
        return d.toLocaleDateString("en-US", {
            month: "short",
            day: "numeric",
            hour: "2-digit",
            minute: "2-digit",
        });
    } catch {
        return isoStr;
    }
}

// ════════════════════════ Initialization ════════════════════════
document.addEventListener("DOMContentLoaded", () => {
    connectWebSocket();
    loadAgents();
    loadSavedTasks();
    initLogResizer();

    // Ctrl+Enter shortcut
    taskInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
            e.preventDefault();
            startTask();
        }
    });
});

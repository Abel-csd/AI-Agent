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
let currentMode = "cua"; // "cua" | "gpt54"
let teams = [];
let selectedTeamId = "shared";
let editingTestCase = null;
let deletingTestCase = null;
let deletingTeam = null;

function setMode(mode) {
    currentMode = mode;
    const label = document.getElementById("modelSelect").options[
        document.getElementById("modelSelect").selectedIndex
    ].text;
    addLog(`🤖 Model switched to: ${label}`, "info");
}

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
const taskTeamSelect = $("#taskTeamSelect");
const teamsList = $("#teamsList");
const teamTasksList = $("#teamTasksList");
const reportsList = $("#reportsList");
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

        case "report_created":
            loadReports();
            loadSavedTasks();
            loadTeams();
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
    loadReports();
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
            team_id: taskTeamSelect.value || selectedTeamId,
            max_iterations: parseInt(maxIterations.value) || 30,
            mode: currentMode,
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
        ws.send(JSON.stringify({ action: "get_tasks", team_id: taskTeamSelect.value || selectedTeamId }));
    } else {
        // Load via HTTP
        fetch(`/api/tasks?team_id=${encodeURIComponent(taskTeamSelect.value || selectedTeamId)}`)
            .then((res) => res.json())
            .then((data) => renderSavedTasks(data.tasks))
            .catch((err) => console.error("Failed to load tasks:", err));
    }
}

function renderSavedTasks(tasks) {
    if (!tasks || tasks.length === 0) {
        savedTasksList.innerHTML = '<p class="empty-hint">No test cases</p>';
        return;
    }

    savedTasksList.innerHTML = tasks
        .map(
            (t) => `
        <div class="saved-task-item" data-desc="${escapeAttr(t.task_description)}">
            <div class="task-desc">${escapeHtml(t.task_description)}</div>
            <div class="task-meta">
                ${t.created_manually ? "Manually added" : `${t.step_count} saved steps`}  ·  ${formatDate(t.created_at)}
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
    navigateTo("agent");
    addLog(`📦 Loaded saved task: ${description}`, "info");
}

// ════════════════════════ Workspace Navigation ════════════════════════
function navigateTo(view) {
    const validViews = ["teams", "reports", "agent"];
    const target = validViews.includes(view) ? view : "teams";

    validViews.forEach((name) => {
        const page = document.getElementById(`${name}View`);
        page.hidden = name !== target;
        document.querySelector(`.nav-item[data-view="${name}"]`).classList.toggle("active", name === target);
    });

    history.replaceState(null, "", `#${target}`);
    if (target === "teams") loadTeams();
    if (target === "reports") loadReports();
    if (target === "agent") loadSavedTasks();
}

// ════════════════════════ Teams ════════════════════════
async function loadTeams() {
    try {
        const response = await fetch("/api/teams");
        const data = await response.json();
        teams = data.teams || [];
        if (!teams.some((team) => team.team_id === selectedTeamId)) {
            selectedTeamId = teams[0]?.team_id || "shared";
        }
        renderTeams();
        renderTeamSelect();
        loadTeamTasks();
    } catch (error) {
        console.error("Failed to load teams:", error);
        teamsList.innerHTML = '<p class="empty-hint">Unable to load teams</p>';
    }
}

function renderTeams() {
    document.getElementById("teamCount").textContent = teams.length;
    if (!teams.length) {
        teamsList.innerHTML = '<p class="empty-hint">No teams yet</p>';
        return;
    }
    teamsList.innerHTML = teams.map((team) => `
        <button type="button" class="team-item team-select ${team.team_id === selectedTeamId ? "selected" : ""}" data-team-id="${escapeAttr(team.team_id)}">
            <span class="team-avatar">${escapeHtml(team.name.charAt(0).toUpperCase())}</span>
            <span><strong>${escapeHtml(team.name)}</strong><small>${team.is_default ? "Shared default team" : "Team workspace"}</small></span>
        </button>`).join("");
    teamsList.querySelectorAll(".team-select").forEach((element) => {
        element.addEventListener("click", () => selectTeam(element.dataset.teamId));
    });
}

function renderTeamSelect() {
    taskTeamSelect.innerHTML = teams.map((team) =>
        `<option value="${escapeAttr(team.team_id)}">${escapeHtml(team.name)}</option>`
    ).join("");
    taskTeamSelect.value = selectedTeamId;
    taskTeamSelect.onchange = () => {
        selectedTeamId = taskTeamSelect.value;
        renderTeams();
    };
}

function selectTeam(teamId) {
    selectedTeamId = teamId;
    renderTeams();
    renderTeamSelect();
    loadTeamTasks();
}

async function createTeam(event) {
    event.preventDefault();
    const input = document.getElementById("newTeamName");
    const name = input.value.trim();
    if (!name) return;
    try {
        const response = await fetch("/api/teams", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || "Unable to create team");
        input.value = "";
        selectedTeamId = data.team.team_id;
        await loadTeams();
    } catch (error) {
        alert(error.message);
    }
}

function startTeamNameEdit() {
    const team = teams.find((item) => item.team_id === selectedTeamId);
    if (!team) return;
    document.getElementById("selectedTeamNameInput").value = team.name;
    document.getElementById("selectedTeamName").hidden = true;
    document.getElementById("selectedTeamNameEditor").hidden = false;
    document.getElementById("selectedTeamNameInput").focus();
}

function cancelTeamNameEdit() {
    document.getElementById("selectedTeamNameEditor").hidden = true;
    document.getElementById("selectedTeamName").hidden = false;
}

function initTeamNameEditorOutsideClick() {
    document.addEventListener("click", (event) => {
        const editor = document.getElementById("selectedTeamNameEditor");
        if (editor.hidden || editor.contains(event.target)) return;

        const team = teams.find((item) => item.team_id === selectedTeamId);
        const input = document.getElementById("selectedTeamNameInput");
        if (!team || input.value.trim() === team.name) {
            cancelTeamNameEdit();
            return;
        }

        // Keep unsaved changes visible until the user saves or explicitly cancels.
        event.preventDefault();
        event.stopPropagation();
    }, true);
}

async function saveSelectedTeamName(event) {
    event.preventDefault();
    const team = teams.find((item) => item.team_id === selectedTeamId);
    if (!team) return;
    const name = document.getElementById("selectedTeamNameInput").value.trim();
    if (!name) return;
    if (name === team.name) {
        cancelTeamNameEdit();
        return;
    }
    try {
        const response = await fetch(`/api/teams/${encodeURIComponent(team.team_id)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || "Unable to edit team");
        cancelTeamNameEdit();
        await loadTeams();
        loadReports();
    } catch (error) {
        alert(error.message);
    }
}

function deleteTeam(team) {
    deletingTeam = team;
    document.getElementById("deleteTeamName").textContent = team.name;
    document.getElementById("deleteTeamConfirmationInput").value = "";
    document.getElementById("confirmTeamDeleteButton").disabled = true;
    document.getElementById("teamDeleteDialog").hidden = false;
    document.getElementById("deleteTeamConfirmationInput").focus();
}

function deleteSelectedTeam() {
    const team = teams.find((item) => item.team_id === selectedTeamId);
    if (!team || team.is_default) return;
    deleteTeam(team);
}

function closeTeamDeleteDialog() {
    deletingTeam = null;
    document.getElementById("teamDeleteDialog").hidden = true;
}

function updateTeamDeleteConfirmation() {
    const typedName = document.getElementById("deleteTeamConfirmationInput").value.trim();
    document.getElementById("confirmTeamDeleteButton").disabled = !deletingTeam || typedName !== deletingTeam.name;
}

async function confirmTeamDelete() {
    if (!deletingTeam) return;
    if (document.getElementById("deleteTeamConfirmationInput").value.trim() !== deletingTeam.name) return;
    try {
        const response = await fetch(`/api/teams/${encodeURIComponent(deletingTeam.team_id)}`, { method: "DELETE" });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || "Unable to delete team");
        closeTeamDeleteDialog();
        await loadTeams();
        loadReports();
    } catch (error) {
        alert(error.message);
    }
}

async function loadTeamTasks() {
    const selectedTeam = teams.find((team) => team.team_id === selectedTeamId);
    document.getElementById("selectedTeamName").textContent = selectedTeam ? selectedTeam.name : "Test cases";
    document.getElementById("deleteSelectedTeam").disabled = !selectedTeam || selectedTeam.is_default;
    document.getElementById("deleteSelectedTeam").title = selectedTeam?.is_default ? "The shared default team cannot be deleted" : "Delete selected team";
    cancelTeamNameEdit();
    try {
        const response = await fetch(`/api/teams/${encodeURIComponent(selectedTeamId)}/tasks`);
        const data = await response.json();
        renderTeamTasks(data.tasks || []);
    } catch (error) {
        console.error("Failed to load team tasks:", error);
        teamTasksList.innerHTML = '<p class="empty-hint">Unable to load test cases</p>';
    }
}

function renderTeamTasks(tasks) {
    document.getElementById("selectedTeamMeta").textContent = `${tasks.length} saved test case${tasks.length === 1 ? "" : "s"}`;
    if (!tasks.length) {
        teamTasksList.innerHTML = '<p class="empty-hint">No saved test cases for this team</p>';
        return;
    }
    teamTasksList.innerHTML = tasks.map((task) => `
        <article class="testcase-item">
            <button type="button" class="testcase-load" data-task-id="${escapeAttr(task.task_id)}">
                <span class="testcase-title">${escapeHtml(task.task_description)}</span>
                <span class="testcase-meta">${task.created_manually ? "Manually added" : `${task.step_count} saved steps`} · ${formatDate(task.created_at)}</span>
            </button>
            <div class="testcase-actions">
                <button type="button" class="btn-small testcase-edit" data-task-id="${escapeAttr(task.task_id)}" aria-label="Edit test case">Edit</button>
                <button type="button" class="btn-small btn-delete testcase-delete" data-task-id="${escapeAttr(task.task_id)}" aria-label="Delete test case">Delete</button>
            </div>
        </article>`).join("");
    teamTasksList.querySelectorAll(".testcase-load").forEach((element) => {
        const task = tasks.find((item) => item.task_id === element.dataset.taskId);
        element.addEventListener("click", () => reuseTask(task.task_description));
    });
    teamTasksList.querySelectorAll(".testcase-edit").forEach((element) => {
        const task = tasks.find((item) => item.task_id === element.dataset.taskId);
        element.addEventListener("click", () => editTestCase(task));
    });
    teamTasksList.querySelectorAll(".testcase-delete").forEach((element) => {
        const task = tasks.find((item) => item.task_id === element.dataset.taskId);
        element.addEventListener("click", () => deleteTestCase(task));
    });
}

async function createTestCase(event) {
    event.preventDefault();
    const input = document.getElementById("newTestCaseDescription");
    const taskDescription = input.value.trim();
    if (!taskDescription) return;

    try {
        const response = await fetch(`/api/teams/${encodeURIComponent(selectedTeamId)}/tasks`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ task_description: taskDescription }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || "Unable to add test case");
        input.value = "";
        await loadTeamTasks();
        loadSavedTasks();
    } catch (error) {
        alert(error.message);
    }
}

function editTestCase(task) {
    editingTestCase = task;
    document.getElementById("editTestCaseDescription").value = task.task_description;
    document.getElementById("testCaseEditor").hidden = false;
    document.getElementById("editTestCaseDescription").focus();
}

function closeTestCaseEditor() {
    editingTestCase = null;
    document.getElementById("testCaseEditor").hidden = true;
}

async function saveTestCaseEdit(event) {
    event.preventDefault();
    if (!editingTestCase) return;
    const taskDescription = document.getElementById("editTestCaseDescription").value.trim();
    if (!taskDescription) return;
    if (taskDescription === editingTestCase.task_description.trim()) {
        closeTestCaseEditor();
        return;
    }

    try {
        const response = await fetch(`/api/teams/${encodeURIComponent(selectedTeamId)}/tasks/${encodeURIComponent(editingTestCase.task_id)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ task_description: taskDescription }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || "Unable to edit test case");
        closeTestCaseEditor();
        await loadTeamTasks();
        loadSavedTasks();
    } catch (error) {
        alert(error.message);
    }
}

async function deleteTestCase(task) {
    deletingTestCase = task;
    document.getElementById("deleteTestCaseDescription").textContent = task.task_description;
    document.getElementById("testCaseDeleteDialog").hidden = false;
}

function closeTestCaseDeleteDialog() {
    deletingTestCase = null;
    document.getElementById("testCaseDeleteDialog").hidden = true;
}

async function confirmTestCaseDelete() {
    if (!deletingTestCase) return;
    const task = deletingTestCase;
    try {
        const response = await fetch(`/api/teams/${encodeURIComponent(selectedTeamId)}/tasks/${encodeURIComponent(task.task_id)}`, {
            method: "DELETE",
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || "Unable to delete test case");
        closeTestCaseDeleteDialog();
        await loadTeamTasks();
        loadSavedTasks();
    } catch (error) {
        alert(error.message);
    }
}

// ════════════════════════ Reports ════════════════════════
async function loadReports() {
    try {
        const response = await fetch("/api/reports");
        const data = await response.json();
        renderReports(data.reports || []);
    } catch (error) {
        console.error("Failed to load reports:", error);
        reportsList.innerHTML = '<p class="empty-hint">Unable to load reports</p>';
    }
}

function renderReports(reports) {
    closeReportDetail();
    if (!reports.length) {
        reportsList.innerHTML = '<p class="empty-hint">No reports yet. Run a test case to create one.</p>';
        return;
    }
    reportsList.innerHTML = reports.map((report) => {
        const team = teams.find((item) => item.team_id === report.team_id);
        return `<button type="button" class="report-row" data-report-id="${escapeAttr(report.report_id)}" aria-label="Open report for ${escapeAttr(report.task_description)}">
            <strong title="${escapeAttr(report.task_description)}">${escapeHtml(report.task_description)}</strong>
            <span>${escapeHtml(team?.name || "Unknown team")}</span>
            <span class="status-badge ${report.status === "success" ? "success" : "failed"}">${escapeHtml(report.status.charAt(0).toUpperCase() + report.status.slice(1))}</span>
            <span>${report.total_steps}</span><span>$${Number(report.total_cost_usd || 0).toFixed(4)}</span>
            <span>${Number(report.duration_seconds || 0).toFixed(1)}s</span><time>${formatDate(report.created_at)}</time>
        </button>`;
    }).join("");
    reportsList.querySelectorAll(".report-row").forEach((element) => {
        element.addEventListener("click", () => openReport(element.dataset.reportId));
    });
}

async function openReport(reportId) {
    const detail = document.getElementById("reportDetail");
    const logContainer = document.getElementById("reportLogContainer");
    detail.hidden = false;
    document.getElementById("reportDetailTitle").textContent = "Loading execution log...";
    document.getElementById("reportDetailMeta").textContent = "";
    document.getElementById("reportDetailMessage").textContent = "";
    logContainer.innerHTML = '<p class="empty-hint">Loading...</p>';

    try {
        const response = await fetch(`/api/reports/${encodeURIComponent(reportId)}`);
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || "Unable to load report");
        const report = data.report;
        const team = teams.find((item) => item.team_id === report.team_id);
        document.getElementById("reportDetailTitle").textContent = report.task_description;
        document.getElementById("reportDetailMeta").textContent = `${team?.name || "Unknown team"} · ${report.status} · ${formatDate(report.created_at)} · ${report.mode}`;
        document.getElementById("reportDetailMessage").textContent = report.message || "No completion message was recorded.";
        renderReportLogs(report.logs || []);
        detail.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (error) {
        document.getElementById("reportDetailTitle").textContent = "Unable to load execution log";
        logContainer.innerHTML = '<p class="empty-hint">Please refresh and try again.</p>';
        console.error("Failed to load report:", error);
    }
}

function closeReportDetail() {
    const detail = document.getElementById("reportDetail");
    if (detail) detail.hidden = true;
}

function renderReportLogs(logs) {
    const logContainer = document.getElementById("reportLogContainer");
    logContainer.innerHTML = "";
    if (!logs.length) {
        logContainer.innerHTML = '<p class="empty-hint">This older report does not have a stored execution log.</p>';
        return;
    }
    logs.forEach((log) => {
        const entry = document.createElement("div");
        entry.className = `report-log-entry log-${log.level || "info"}`;
        const timestamp = document.createElement("time");
        timestamp.textContent = formatLogTime(log.timestamp);
        const message = document.createElement("span");
        message.textContent = log.message || "";
        entry.append(timestamp, message);
        logContainer.appendChild(entry);
    });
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

function formatLogTime(isoStr) {
    if (!isoStr) return "--:--:--";
    try {
        return new Date(isoStr).toLocaleTimeString("en-US", { hour12: false });
    } catch {
        return isoStr;
    }
}

// ════════════════════════ Initialization ════════════════════════
document.addEventListener("DOMContentLoaded", () => {
    connectWebSocket();
    loadAgents();
    loadTeams();
    loadReports();
    initLogResizer();
    initTeamNameEditorOutsideClick();
    navigateTo(location.hash.replace("#", "") || "teams");

    // Ctrl+Enter shortcut
    taskInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
            e.preventDefault();
            startTask();
        }
    });
});

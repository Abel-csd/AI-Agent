/**
 * AI Computer Use Agent - Frontend Logic
 */

// ════════════════════════ Global State ════════════════════════
let ws = null;
let websocketHeartbeatTimer = null;
let websocketReconnectTimer = null;
let isRunning = false;
let currentStepCount = 0;
let currentMode = "cua";
let teams = [];
let selectedTeamId = "shared";
let editingTestCase = null;
let editingExecutionStep = null;
let savingExecutionStep = false;
let deletingTestCase = null;
let deletingTeam = null;
let deletingReport = null;
let reportRecords = [];
let selectedReportTeamIds = null;
let reportDetailGeneration = 0;
let workers = [];
let activeWorkerIds = new Set();
let occupiedWorkerIds = new Set();
let currentUserName = "";
const workerOwnerNames = new Map();
let selectedWorkerId = null;
const workerViewStates = new Map();
let manualControlWorkerId = null;
let manualPointerStart = null;
let manualClickTimer = null;
let suppressManualClick = false;
let manualTypeBuffer = "";
let manualTypeTimer = null;
let manualMoveInFlight = false;
let pendingManualMove = null;
let manualScrollInFlight = false;
let pendingManualScroll = null;
const MANUAL_SCROLL_SENSITIVITY = 4;
let machinePanelTransitionInProgress = false;
let framePollingTimer = null;
let workerStatusRefreshTimer = null;
let workerLoadController = null;
let workerLoadGeneration = 0;
let streamingWorkerId = null;
let frameRequestController = null;
let frameStreamGeneration = 0;
let remotePeerConnection = null;
let remotePeerId = null;
let remotePeerTimeout = null;
let remoteFrameWatchdog = null;
let streamRecoveryTimer = null;
let streamRecoveryAttempt = 0;
let frameRefreshFailureCount = 0;
let usingFrameFallback = false;
let frameFallbackPending = false;
let webRTCConfiguration = null;
let savedTasksRefreshTimer = null;
const liveAssistantMessages = new Map();
const liveThinkingBlocks = new Map();
let conversationRenderEpoch = 0;
let activeActivityStream = null;
let conversationIdleTimer = null;
let conversationIdleWorkerId = null;

const CONVERSATION_ACTIVITY_TYPES = new Set([
    "status",
    "step",
    "test_step",
    "ai_message",
    "reasoning",
    "assistant_output",
    "assistant_output_delta",
    "reasoning_delta",
    "safety_check",
    "cached_hit",
    "testcase_optimized",
]);

function setMode(mode) {
    if (mode === "__custom__") {
        document.getElementById("modelSelect").value = currentMode;
        openModelManager();
        return;
    }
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
const screenshotPlaceholder = $("#screenshotPlaceholder");
const logResizeHandle = $("#logResizeHandle");
const logContainer = $("#logContainer");
const usageContainer = $("#usageContainer");
const currentCostValue = $("#currentCostValue");
const currentTokenUsage = $("#currentTokenUsage");
const EMPTY_TOKEN_USAGE = "Input: 0 · Cached (in Input): 0 · Output: 0 · Total: 0 tokens";
const usagePanel = $("#usagePanel");
const usageResizeHandle = $("#usageResizeHandle");
const executionStepsPanel = $("#executionStepsPanel");
const stepsContainer = $("#stepsContainer");
const savedTasksList = $("#savedTasksList");
const taskTeamSelect = $("#taskTeamSelect");
const teamsList = $("#teamsList");
const teamTasksList = $("#teamTasksList");
const reportsList = $("#reportsList");
const machineTargetList = $("#machineTargetList");
const machineScreenGrid = $("#machineScreenGrid");
const machineScreenViewport = $("#machineScreenViewport");
const compactMachinePanel = $("#compactMachinePanel");
const compactMachineMount = $("#compactMachineMount");
const expandedMachinePanel = $("#expandedMachinePanel");
const expandedMachineMount = $("#expandedMachineMount");
const expandMachinePanelButton = $("#expandMachinePanel");
const collapseMachinePanelButton = $("#collapseMachinePanel");
const agentMainContent = $("#agentMainContent");
const manualControlButton = $("#manualControlButton");
const manualControlStatus = $("#manualControlStatus");

// ════════════════════════ Identity ════════════════════════
function initializeIdentity() {
    try { currentUserName = sessionStorage.getItem("agentUserName") || ""; } catch (_) {}
    if (currentUserName) {
        document.getElementById("currentUserName").textContent = currentUserName;
        connectWebSocket();
    } else {
        document.querySelector(".app-shell").inert = true;
        document.getElementById("identityDialog").hidden = false;
        document.getElementById("identityName").focus();
    }
}

function confirmIdentity(event) {
    event.preventDefault();
    const input = document.getElementById("identityName");
    const name = input.value.trim();
    if (!name || [...name].length > 100 || /[\u0000-\u001f\u007f]/u.test(name)) {
        input.setCustomValidity("Enter a name of 1 to 100 characters without control characters.");
        input.reportValidity();
        return;
    }
    input.setCustomValidity("");
    currentUserName = name;
    try { sessionStorage.setItem("agentUserName", name); } catch (_) {}
    document.getElementById("currentUserName").textContent = name;
    document.getElementById("identityDialog").hidden = true;
    document.querySelector(".app-shell").inert = false;
    updateTaskControls();
    connectWebSocket();
}

function workerOwnerName(workerId) {
    return workerOwnerNames.get(workerId) || workers.find(worker => worker.worker_id === workerId)?.owner_name || "";
}

function canStopWorker(workerId) {
    return Boolean(currentUserName && activeWorkerIds.has(workerId) && workerOwnerName(workerId) === currentUserName);
}

function workerStatusLabel(worker) {
    const status = activeWorkerIds.has(worker.worker_id) || worker.status === "running"
        ? "Running" : occupiedWorkerIds.has(worker.worker_id) || worker.busy ? "Busy" : "Free";
    const owner = workerOwnerName(worker.worker_id);
    return owner && status !== "Free" ? `${owner} · ${status}` : status;
}

// ════════════════════════ WebSocket ════════════════════════
function connectWebSocket() {
    if (!currentUserName) return;
    const protocol = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${protocol}//${location.host}/ws`;
    const socket = new WebSocket(url);

    ws = socket;

    socket.onopen = () => {
        clearTimeout(websocketReconnectTimer);
        clearInterval(websocketHeartbeatTimer);
        websocketHeartbeatTimer = setInterval(() => {
            if (socket.readyState === WebSocket.OPEN) {
                socket.send(JSON.stringify({ action: "ping" }));
            }
        }, 15000);
        socket.send(JSON.stringify({ action: "identify", user_name: currentUserName }));
        addLog("Connected to server", "info");
        setStatus("idle", "Ready");
        if (!document.getElementById("agentView").hidden) {
            loadWorkers({ retryEmpty: false });
            if (selectedWorkerId) startStream();
        }
    };

    socket.onclose = (event) => {
        if (ws !== socket) return;
        clearInterval(websocketHeartbeatTimer);
        websocketHeartbeatTimer = null;
        stopRemoteMedia();
        setManualControlState(null);
        const detail = event.reason ? `code ${event.code}: ${event.reason}` : `code ${event.code}`;
        addLog(`Disconnected from server (${detail}), reconnecting in 3 seconds...`, "warning");
        setStatus("error", "Disconnected");
        clearTimeout(websocketReconnectTimer);
        websocketReconnectTimer = setTimeout(connectWebSocket, 3000);
    };

    socket.onerror = () => {
        addLog("WebSocket connection error", "error");
    };

    socket.onmessage = (event) => {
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

    if (CONVERSATION_ACTIVITY_TYPES.has(type)) {
        markConversationActivity(data?.worker_id);
    }

    switch (type) {
        case "status":
            handleStatusUpdate(data);
            break;

        case "step":
            handleStepUpdate(data);
            break;

        case "test_step":
            beginConversationStep(data, workerConversationContainer(data.worker_id));
            break;

        case "screenshot":
            // Legacy task screenshots must not replace the worker's WebRTC/JPEG preview.
            break;

        case "ai_image":
            addWorkerImageLog(data);
            break;

        case "ai_message":
            if (data.messages) {
                data.messages.forEach((message) => addWorkerLog(message, "ai", data.worker_id));
            }
            break;

        case "reasoning":
            finalizeLiveActivityStream(data, liveThinkingBlocks, "💭 AI thinking: ", data.messages);
            break;

        case "assistant_output":
            finalizeLiveActivityStream(data, liveAssistantMessages, "📝 AI says: ", [data.text]);
            break;

        case "assistant_output_delta":
            appendLiveActivityDelta(data, liveAssistantMessages, "📝 AI says: ");
            break;

        case "reasoning_delta":
            appendLiveActivityDelta(data, liveThinkingBlocks, "💭 AI thinking: ");
            break;

        case "safety_check":
            if (data.checks) {
                data.checks.forEach((c) =>
                    addWorkerLog(`⚠️ Safety check [${c.code}]: ${c.message}`, "warning", data.worker_id)
                );
            }
            break;

        case "cached_hit":
            addWorkerLog(`📦 ${data.message}`, "success", data.worker_id);
            addWorkerLog(`   Original task: ${data.task_description}`, "info", data.worker_id);
            addWorkerLog(`   Steps: ${data.step_count}`, "info", data.worker_id);
            break;

        case "testcase_optimized":
            // The optimized test case is already included in the following
            // ai_message Activity entries, so no separate card is needed.
            break;

        case "complete":
            handleComplete(data);
            break;

        case "final_result":
            handleFinalResult(data);
            break;

        case "error":
            handleError(data);
            break;

        case "tasks_list":
            renderSavedTasks(data.tasks);
            break;

        case "usage_update":
            setCurrentCost(data.current_cost_usd, data.worker_id, data);
            break;

        case "report_created":
            loadReports();
            loadSavedTasks();
            loadTeams();
            break;

        case "save_prompt":
            renderSavePrompt(data, workerConversationContainer(data.worker_id));
            break;

        case "memory_saved":
            addWorkerLog("✅ Test case saved. The next matching run will use Cost Saving replay.", "success", data.worker_id);
            resolveSavePrompt(data.completion_id, "Saved for Cost Saving replay", "saved", data.worker_id);
            loadSavedTasks();
            break;

        case "memory_discarded":
            addWorkerLog("Test case run was not saved.", "info", data.worker_id);
            resolveSavePrompt(data.completion_id, "Not saved", "discarded", data.worker_id);
            break;

        case "memory_save_error":
            addWorkerLog(`❌ Unable to save test case: ${data.message}`, "error", data.worker_id);
            setInlineSavePromptBusy(data.completion_id, false, "", data.worker_id);
            break;

        case "memory_save_unavailable":
            addWorkerLog(`⚠️ Cost Saving not available: ${data.message}`, "info", data.worker_id);
            break;

        case "manual_control_state":
            setManualControlState(data.active ? data.worker_id : null);
            break;

        case "manual_control_error":
            releaseManualControl();
            addLog(`Manual control: ${data.message}`, "error");
            break;

        case "manual_control_result":
            if (data.input_type === "move") {
                manualMoveInFlight = false;
                flushManualMove();
            }
            if (data.input_type === "scroll") {
                manualScrollInFlight = false;
                flushManualScroll();
            }
            if (data.result && data.result.success === false) {
                addLog(`Manual input failed: ${data.result.detail}`, "error");
            }
            break;

        case "webrtc_answer":
            applyWebRTCAnswer(data);
            break;

        case "webrtc_error":
            if (data.peer_id === remotePeerId) {
                console.warn("WebRTC unavailable:", data.message);
                if (data.fallback) requestFrameFallback();
                else scheduleStreamRecovery(data.worker_id, 1500);
            }
            break;

        case "frame_fallback_ready":
            if (data.peer_id === remotePeerId && data.worker_id === selectedWorkerId) {
                beginFrameFallback();
            }
            break;

        case "parallel_task_started":
            (data.worker_ids || []).forEach((workerId) => {
                activeWorkerIds.add(workerId);
                occupiedWorkerIds.delete(workerId);
            });
            isRunning = activeWorkerIds.size > 0;
            updateTaskControls();
            renderMachineScreens();
            break;

        case "worker_occupancy":
            handleWorkerOccupancy(data);
            break;

        case "identity_confirmed":
        case "pong":
            break;

        default:
            console.log("Unhandled message type:", type, data);
    }
}

function handleStatusUpdate(data) {
    const container = workerConversationContainer(data.worker_id);
    if (data.status === "initializing" && container.lastElementChild?.classList.contains("conversation-step-section")) {
        const divider = document.createElement("div");
        divider.className = "conversation-run-divider";
        container.appendChild(divider);
    }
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
    setWorkerStatus(data.worker_id, "running", text);
    addWorkerLog(`📡 ${text}`, "info", data.worker_id);
}

function handleStepUpdate(data) {
    const workerId = data.worker_id || selectedWorkerId;
    const state = workerId === selectedWorkerId ? null : ensureWorkerViewState(workerId);
    const targetStepCounter = state?.stepCounter || stepCounter;
    const targetSteps = state?.steps || stepsContainer;
    if (workerId === selectedWorkerId) currentStepCount = data.step_index;
    else state.stepCount = data.step_index;
    targetStepCounter.textContent = data.total_steps
        ? `Step ${data.step_index} / ${data.total_steps}`
        : `Step ${data.step_index}`;

    // Add step card
    addStepCard(data, targetSteps);

    // Log
    const icon = data.success ? "✅" : "❌";
    if (data.is_replay) {
        const label = data.reason || data.action_detail;
        addWorkerLog(`${icon} Step ${data.step_index}: ${label} [Replay]`, data.success ? "success" : "error", workerId);
    } else {
        addWorkerLog(`${icon} Step ${data.step_index}: ${data.action_type} - ${data.reason}`, data.success ? "success" : "error", workerId);
    }
}

function handleComplete(data) {
    const workerId = data.worker_id || selectedWorkerId;
    stopConversationIdleIndicator(workerId);
    if (workerId) activeWorkerIds.delete(workerId);
    isRunning = activeWorkerIds.size > 0;
    if (data.success) {
        setWorkerStatus(workerId, "complete", `Task complete (${data.total_steps} steps)`);
        addWorkerLog(`🎉 ${data.message}`, "success", workerId);
    } else {
        setWorkerStatus(workerId, "error", "Task failed");
        addWorkerLog(`💔 ${data.message}`, "error", workerId);
    }
    updateTaskControls();
    renderMachineScreens();
    // Refresh saved tasks
    loadSavedTasks();
    loadReports();
}

function handleFinalResult(data) {
    if (!data.worker_id && isRunning) handleComplete(data);
}

function handleError(data) {
    const workerId = data.worker_id || selectedWorkerId;
    if (data.terminal || (data.code === "RUN_REJECTED" && data.action === "run_task")) {
        stopConversationIdleIndicator(workerId);
    }
    addWorkerLog(`❌ Error: ${data.message}`, "error", workerId);
    if (data.terminal) {
        if (workerId) activeWorkerIds.delete(workerId);
        isRunning = activeWorkerIds.size > 0;
        setWorkerStatus(workerId, "error", data.message || "Task failed");
        updateTaskControls();
        renderMachineScreens();
        loadWorkers({ retryEmpty: false });
        loadReports();
        return;
    }
    if (data.code !== "RUN_REJECTED" || data.action !== "run_task") return;

    if (workerId) activeWorkerIds.delete(workerId);
    isRunning = activeWorkerIds.size > 0;
    setWorkerStatus(workerId, "error", data.message || "Task could not be started");
    updateTaskControls();
    if (String(data.message || "").includes("Target machine is offline")) {
        loadWorkers();
    }
}

function handleWorkerOccupancy(data) {
    const workerId = data.worker_id;
    if (!workerId) return;
    if (data.busy && data.owner_name) workerOwnerNames.set(workerId, data.owner_name);
    else workerOwnerNames.delete(workerId);
    if (data.busy && data.control_mode === "task") activeWorkerIds.add(workerId);
    else activeWorkerIds.delete(workerId);
    if (data.busy && data.control_mode !== "task" && !activeWorkerIds.has(workerId)) occupiedWorkerIds.add(workerId);
    else occupiedWorkerIds.delete(workerId);
    const worker = workers.find((item) => item.worker_id === workerId);
    if (worker) {
        worker.busy = Boolean(data.busy);
        worker.status = data.busy ? (data.control_mode === "task" ? "running" : "busy") : "free";
        worker.control_mode = data.control_mode || null;
        worker.owner_name = data.busy ? data.owner_name || null : null;
    }
    updateTaskControls();
    renderMachineScreens();
}

// ════════════════════════ UI Updates ════════════════════════
function setStatus(state, text) {
    statusIndicator.className = `status-dot status-${state}`;
    const owner = state === "running" ? workerOwnerName(selectedWorkerId) : "";
    statusText.textContent = owner ? `${owner} · ${text}` : text;
}

function resetConversationActivity() {
    // Invalidate idle callbacks before clearing or switching the visible conversation.
    conversationRenderEpoch += 1;
    activeActivityStream?.finish?.();
    activeActivityStream = null;
    liveAssistantMessages.clear();
    liveThinkingBlocks.clear();
}

function conversationContainer(workerId) {
    if (!workerId || workerId === selectedWorkerId) return logContainer;
    return workerViewStates.get(workerId)?.conversation || null;
}

function removeConversationIdleIndicator(workerId = selectedWorkerId) {
    conversationContainer(workerId)?.querySelector(".conversation-idle-thinking")?.remove();
}

function stopConversationIdleIndicator(workerId = conversationIdleWorkerId || selectedWorkerId) {
    if (conversationIdleTimer && conversationIdleWorkerId === workerId) {
        clearTimeout(conversationIdleTimer);
        conversationIdleTimer = null;
        conversationIdleWorkerId = null;
    }
    removeConversationIdleIndicator(workerId);
}

function markConversationActivity(workerId = selectedWorkerId) {
    if (!selectedWorkerId || workerId !== selectedWorkerId) return;
    const targetWorkerId = selectedWorkerId;
    stopConversationIdleIndicator(targetWorkerId);
    if (!activeWorkerIds.has(targetWorkerId)) return;
    const epoch = conversationRenderEpoch;
    conversationIdleWorkerId = targetWorkerId;
    conversationIdleTimer = setTimeout(() => {
        conversationIdleTimer = null;
        conversationIdleWorkerId = null;
        if (
            selectedWorkerId !== targetWorkerId
            || !activeWorkerIds.has(targetWorkerId)
            || epoch !== conversationRenderEpoch
        ) return;
        const wasFollowing = shouldFollowConversation();
        removeConversationEmptyState();
        const indicator = document.createElement("div");
        indicator.className = "conversation-idle-thinking";
        indicator.setAttribute("role", "status");
        indicator.setAttribute("aria-label", "Thinking");
        indicator.innerHTML = '<span class="thinking-spark" aria-hidden="true">✦</span><span>Thinking</span><span class="thinking-dots" aria-hidden="true"><i></i><i></i><i></i></span>';
        logContainer.appendChild(indicator);
        followConversation(wasFollowing);
    }, 1000);
}

function removeConversationEmptyState() {
    logContainer.querySelector(".conversation-empty")?.remove();
}

function shouldFollowConversation() {
    return logContainer.scrollHeight - logContainer.clientHeight - logContainer.scrollTop <= 24;
}

let conversationFollowScrollTop = null;

function followConversation(wasFollowing = shouldFollowConversation()) {
    if (!wasFollowing) return;
    logContainer.scrollTop = logContainer.scrollHeight;
    conversationFollowScrollTop = logContainer.scrollTop;
}

function workerConversationContainer(workerId) {
    return workerId && workerId !== selectedWorkerId
        ? ensureWorkerViewState(workerId).conversation
        : logContainer;
}

function conversationContentContainer(container) {
    const section = container.lastElementChild;
    return section?.classList.contains("conversation-step-section")
        ? section.querySelector(".conversation-step-body") : container;
}

function beginConversationStep(data, container) {
    if (!Number.isSafeInteger(data.step_index) || data.step_index < 1) return;
    const wasFollowing = container === logContainer && shouldFollowConversation();
    let section = container.lastElementChild;
    const previousBody = conversationContentContainer(container);
    const roundStart = Number.isSafeInteger(data.iteration)
        ? [...previousBody.children].findIndex(child => child.dataset.executionRound === String(data.iteration)) : -1;
    const roundContent = roundStart >= 0 ? [...previousBody.children].slice(roundStart) : [];
    if (!section?.classList.contains("conversation-step-section") || Number(section.dataset.stepIndex) !== data.step_index) {
        container.querySelector(".conversation-empty")?.remove();
        section = document.createElement("section");
        section.className = "conversation-step-section";
        section.dataset.stepIndex = String(data.step_index);
        const label = document.createElement("aside");
        label.className = "conversation-step-label";
        const number = document.createElement("strong");
        number.textContent = `Step ${data.step_index}`;
        const description = document.createElement("span");
        const original = document.createElement("small");
        label.append(number, description, original);
        const body = document.createElement("div");
        body.className = "conversation-step-body conversation-transcript";
        section.append(label, body);
        container.appendChild(section);
        section.querySelector(".conversation-step-body").append(...roundContent);
    }
    const label = section.querySelector(".conversation-step-label");
    if (data.step_description) label.children[1].textContent = data.step_description;
    const indices = (Array.isArray(data.original_step_indices) ? data.original_step_indices : []).filter(index => Number.isSafeInteger(index) && index > 0);
    label.children[2].textContent = `Original step: ${indices.length ? [...new Set(indices)].join(", ") : "—"}`;
    const pendingStreams = container === document.getElementById("reportLogContainer") ? [] : [liveAssistantMessages, liveThinkingBlocks];
    for (const streams of pendingStreams) {
        const entry = streams.get(streamKey(data));
        if (!entry || entry.closest(".conversation-step-section") === section) continue;
        const previousGroup = entry.closest(".activity-group");
        const group = getActivityGroup(data.worker_id, container, "ai");
        group.querySelector(".activity-entries").appendChild(entry);
        if (previousGroup && !previousGroup.querySelector(".activity-entries").children.length) previousGroup.remove();
    }
    if (container === logContainer) followConversation(wasFollowing);
}

function addWorkerLog(message, level = "info", workerId = selectedWorkerId) {
    const container = workerConversationContainer(workerId);
    if (container === logContainer) {
        markConversationActivity();
        addActivity(message, level, workerId, container, !document.hidden);
    } else {
        addActivity(message, level, workerId, container, false);
    }
}

function createImageLog(data) {
    if (typeof data.image_url !== "string") return null;
    const isReportImage = /^\/api\/reports\/[a-f0-9]{32}\/images\/[a-f0-9]{64}\.(?:png|jpeg|webp)(?![\s\S])/.test(data.image_url);
    const isInlineImage = /^data:image\/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=\r\n]+$/.test(data.image_url);
    if (!isReportImage && !isInlineImage) return null;
    const detail = document.createElement("details");
    detail.className = "ai-image-log";
    if (data.phase !== "replay_verification" && Number.isSafeInteger(data.iteration)) {
        detail.dataset.executionRound = String(data.iteration);
    }
    detail.open = true;
    const summary = document.createElement("summary");
    summary.textContent = `Image sent to AI · ${data.phase === "replay_verification" ? "Replay verification" : "Execution"}${data.iteration ? ` · Round ${data.iteration}` : ""}`;
    const image = document.createElement("img");
    image.src = data.image_url;
    image.alt = summary.textContent;
    image.loading = "lazy";
    detail.append(summary, image);
    return detail;
}

function addWorkerImageLog(data) {
    const detail = createImageLog(data);
    if (!detail) return;
    const container = workerConversationContainer(data.worker_id);
    const wasFollowing = container === logContainer && shouldFollowConversation();
    container.querySelector(".conversation-empty")?.remove();
    conversationContentContainer(container).appendChild(detail);
    if (container === logContainer) {
        markConversationActivity();
        followConversation(wasFollowing);
        detail.querySelector("img").addEventListener("load", () => {
            if ((detail.parentElement === logContainer || detail.closest?.("#logContainer") === logContainer) && logContainer.scrollTop === conversationFollowScrollTop) {
                followConversation(wasFollowing);
            }
        }, { once: true });
    }
}

function setWorkerStatus(workerId, stateName, text) {
    if (!workerId || workerId === selectedWorkerId) {
        setStatus(stateName, text);
        return;
    }
    const state = ensureWorkerViewState(workerId);
    state.statusIndicator.className = `status-dot status-${stateName}`;
    const owner = stateName === "running" ? workerOwnerName(workerId) : "";
    state.statusTextElement.textContent = owner ? `${owner} · ${text}` : text;
}

function updateTaskControls() {
    const selectedRunning = Boolean(selectedWorkerId && activeWorkerIds.has(selectedWorkerId));
    const selectedOccupied = Boolean(selectedWorkerId && occupiedWorkerIds.has(selectedWorkerId));
    btnRun.disabled = selectedRunning || selectedOccupied || !selectedWorkerId || !currentUserName;
    btnStop.disabled = !canStopWorker(selectedWorkerId);
    btnStop.title = selectedRunning && !canStopWorker(selectedWorkerId)
        ? "Only the person who started this task can stop it" : "Stop your task";
    manualControlButton.disabled = selectedRunning || (selectedOccupied && manualControlWorkerId !== selectedWorkerId)
        || !selectedWorkerId || !currentUserName;
    renderWorkerTargets();
}

function findSavePrompt(completionId, workerId = selectedWorkerId) {
    return workerConversationContainer(workerId).querySelector(
        `.cost-saving-card[data-completion-id="${CSS.escape(String(completionId || ""))}"]`
    );
}

function setInlineSavePromptBusy(completionId, isBusy, message = "", workerId = selectedWorkerId) {
    const card = findSavePrompt(completionId, workerId);
    if (!card) return;
    const wasFollowing = card.closest("#logContainer") && shouldFollowConversation();
    card.querySelectorAll("button").forEach((button) => {
        button.disabled = isBusy;
    });
    card.querySelector(".cost-saving-pending")?.remove();
    if (isBusy && message) {
        const pending = document.createElement("span");
        pending.className = "cost-saving-pending";
        pending.setAttribute("role", "status");
        pending.innerHTML = `<span class="inline-spinner" aria-hidden="true"></span><span>${message}</span>`;
        card.querySelector(".cost-saving-actions")?.appendChild(pending);
        followConversation(wasFollowing);
    }
}

function sendSavePromptChoice(completionId, shouldSave) {
    if (!ws || ws.readyState !== WebSocket.OPEN) {
        addLog("❌ Not connected to server", "error");
        return;
    }
    setInlineSavePromptBusy(completionId, true, shouldSave ? "Saving..." : "Discarding...");
    ws.send(JSON.stringify({
        action: shouldSave ? "save_completion" : "discard_completion",
        completion_id: completionId,
    }));
}

function resolveSavePrompt(completionId, message, state, workerId = selectedWorkerId) {
    const card = findSavePrompt(completionId, workerId);
    if (!card) return;
    const wasFollowing = card.closest("#logContainer") && shouldFollowConversation();
    card.classList.add(`is-${state}`);
    const actions = card.querySelector(".cost-saving-actions");
    actions.innerHTML = "";
    const result = document.createElement("span");
    result.className = "cost-saving-result";
    result.textContent = message;
    actions.appendChild(result);
    followConversation(wasFollowing);
}

function renderSavePrompt(data, container = logContainer) {
    const wasFollowing = container === logContainer && shouldFollowConversation();
    container.querySelector(".conversation-empty")?.remove();
    const card = document.createElement("section");
    card.className = "cost-saving-card";
    card.dataset.completionId = data.completion_id;

    const icon = document.createElement("div");
    icon.className = "cost-saving-icon";
    icon.textContent = "✓";
    const content = document.createElement("div");
    content.className = "cost-saving-content";
    const eyebrow = document.createElement("p");
    eyebrow.className = "cost-saving-eyebrow";
    eyebrow.textContent = "COST SAVING";
    const title = document.createElement("h4");
    title.textContent = "Test case completed successfully";
    const copy = document.createElement("p");
    copy.textContent = "Save this successful run? The next matching test case can replay these steps to reduce AI cost. This is optional—you can continue without choosing.";
    const meta = document.createElement("p");
    meta.className = "cost-saving-meta";
    const machine = workerLabel(data.worker_id);
    meta.textContent = `${data.task_description}\n${data.test_case_id ? `Test Case ID: ${data.test_case_id} · ` : ""}${machine ? `Machine: ${machine} · ` : ""}${data.step_count} replayable steps`;
    const actions = document.createElement("div");
    actions.className = "cost-saving-actions";
    const discard = document.createElement("button");
    discard.className = "btn-small";
    discard.type = "button";
    discard.textContent = "Don't save";
    discard.addEventListener("click", () => sendSavePromptChoice(data.completion_id, false));
    const save = document.createElement("button");
    save.className = "btn-primary compact";
    save.type = "button";
    save.textContent = "Save for Cost Saving";
    save.addEventListener("click", () => sendSavePromptChoice(data.completion_id, true));
    actions.append(discard, save);
    content.append(eyebrow, title, copy, meta, actions);
    card.append(icon, content);
    container.appendChild(card);
    followConversation(wasFollowing);
}

function workerLabel(workerId) {
    if (!workerId) return "";
    const worker = workers.find((item) => item.worker_id === workerId);
    return worker ? worker.name : workerId;
}

function streamKey(data) {
    return `${data.worker_id || "local"}:${data.iteration || "?"}`;
}

function streamText(element, text, speed = 9) {
    const content = String(text || "");
    if (!content) return Promise.resolve();
    element.classList.add("is-streaming");
    let index = 0;
    let lastFrame = 0;
    let finished = false;
    let resolveStream;
    const chunkSize = Math.max(1, Math.ceil(content.length / 12));

    const streamDone = new Promise((resolve) => {
        resolveStream = resolve;
        const writeFrame = (timestamp) => {
            if (finished) return;
            if (timestamp - lastFrame < speed) {
                requestAnimationFrame(writeFrame);
                return;
            }
            const wasFollowing = shouldFollowConversation();
            element.textContent += content.slice(index, index + chunkSize);
            index += chunkSize;
            lastFrame = timestamp;
            if (wasFollowing) followConversation(true);
            if (index < content.length) {
                requestAnimationFrame(writeFrame);
            } else {
                finished = true;
                element.classList.remove("is-streaming");
                resolve();
            }
        };
        requestAnimationFrame(writeFrame);
    });
    streamDone.finish = () => {
        if (finished) return;
        const wasFollowing = shouldFollowConversation();
        finished = true;
        element.textContent = content;
        element.classList.remove("is-streaming");
        followConversation(wasFollowing);
        resolveStream();
    };
    return streamDone;
}

const ACTIVITY_CATEGORY_LABELS = {
    ai: "AI Response",
    usage: "Usage",
    action: "Actions",
    status: "Status",
    alert: "Alerts",
    general: "Activity",
};

function activityCategory(message, level = "info") {
    const text = String(message || "").trim();
    if (
        /^Status:.*\btokens:/i.test(text)
        || /(?:cost=|cost:|cost —|running total:|Grand Total Cost|AI execution total cost)/i.test(text)
        || /^[━─]+$/.test(text)
    ) return "usage";
    if (/AI (?:says|thinking|Response)(?::|\s|\()/i.test(text)) return "ai";
    if (
        /(?:computer_call|AI decided action|Action verified|Action batch|Post-execution screenshot|Step \d+:)/i.test(text)
    ) return "action";
    if (level === "error" || level === "warning" || /Safety check/i.test(text)) return "alert";
    if (/^(?:📡|🚀|🎉|💔|📦|✅ Test case|Test case run)/u.test(text)) return "status";
    return "general";
}

function getActivityGroup(workerId, container = logContainer, category = "general", forceNew = false) {
    container = conversationContentContainer(container);
    const key = workerId || "system";
    let group = container.lastElementChild;
    if (
        forceNew || !group?.classList.contains("activity-group")
        || group.dataset.workerId !== key
        || group.dataset.category !== category
    ) {
        group = null;
    }
    if (group) {
        group.open = true;
        return group;
    }

    container.querySelector(".conversation-empty")?.remove();
    group = document.createElement("details");
    group.className = `activity-group activity-group-${category}`;
    group.dataset.workerId = key;
    group.dataset.category = category;
    group.open = true;
    const summary = document.createElement("summary");
    const title = document.createElement("span");
    title.textContent = ACTIVITY_CATEGORY_LABELS[category];
    const latest = document.createElement("small");
    latest.textContent = workerLabel(workerId) || "System";
    summary.append(title, latest);
    const entries = document.createElement("div");
    entries.className = "activity-entries";
    group.append(summary, entries);
    container.appendChild(group);
    return group;
}

function markdownInline(text) {
    const tokens = /`([^`\n]+)`|\*\*([^*\n]+)\*\*|__([^_\n]+)__|\*([^*\n]+)\*/g;
    let html = "";
    let offset = 0;
    for (const match of text.matchAll(tokens)) {
        html += escapeAttr(text.slice(offset, match.index));
        const tag = match[1] !== undefined ? "code" : match[4] !== undefined ? "em" : "strong";
        html += `<${tag}>${escapeAttr(match[1] ?? match[2] ?? match[3] ?? match[4])}</${tag}>`;
        offset = match.index + match[0].length;
    }
    return html + escapeAttr(text.slice(offset));
}

function markdownTableCells(line) {
    let row = line.trim();
    if (row.startsWith("|")) row = row.slice(1);
    if (row.endsWith("|") && !row.endsWith("\\|")) row = row.slice(0, -1);
    const cells = [];
    let cell = "";
    let inCode = false;
    for (let i = 0; i < row.length; i++) {
        const char = row[i];
        if (char === "\\" && row[i + 1] === "|") {
            cell += "|";
            i++;
        } else if (char === "|" && !inCode) {
            cells.push(cell.trim());
            cell = "";
        } else {
            if (char === "`") inCode = !inCode;
            cell += char;
        }
    }
    cells.push(cell.trim());
    return cells;
}

function renderConversationMarkdown(message) {
    const source = String(message);
    const lines = source.replace(/\r\n?/g, "\n").split("\n");
    const tableAt = index => {
        if (!lines[index]?.includes("|") || !lines[index + 1]?.includes("|")) return null;
        const headers = markdownTableCells(lines[index]);
        const separators = markdownTableCells(lines[index + 1]);
        return headers.length === separators.length && separators.every(cell => /^:?-{3,}:?$/.test(cell))
            ? headers : null;
    };
    const blockAt = index => /^\s*(?:#{1,6}\s|```|[-*+]\s|\d+[.)]\s)/.test(lines[index]) || tableAt(index);
    if (!lines.some((line, index) => blockAt(index))
        && !/`[^`\n]+`|\*\*[^*\n]+\*\*|__[^_\n]+__/.test(source)) return null;
    const blocks = [];
    let index = 0;
    while (index < lines.length) {
        const line = lines[index];
        if (!line.trim()) {
            index++;
            continue;
        }
        if (/^\s*```/.test(line)) {
            const code = [];
            index++;
            while (index < lines.length && !/^\s*```\s*$/.test(lines[index])) code.push(lines[index++]);
            if (index < lines.length) index++;
            blocks.push(`<pre><code>${escapeAttr(code.join("\n"))}</code></pre>`);
            continue;
        }
        const heading = /^\s*(#{1,6})\s+(.+)$/.exec(line);
        if (heading) {
            blocks.push(`<h${heading[1].length}>${markdownInline(heading[2])}</h${heading[1].length}>`);
            index++;
            continue;
        }
        const headers = tableAt(index);
        if (headers) {
            index += 2;
            const rows = [];
            while (index < lines.length && lines[index].includes("|")) {
                const cells = markdownTableCells(lines[index]);
                if (cells.length !== headers.length) break;
                rows.push(`<tr>${cells.map(cell => `<td>${markdownInline(cell)}</td>`).join("")}</tr>`);
                index++;
            }
            blocks.push(`<div class="markdown-table-scroll"><table><thead><tr>${headers.map(cell =>
                `<th scope="col">${markdownInline(cell)}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`);
            continue;
        }
        const list = /^\s*(?:([-*+])\s+|(\d+)[.)]\s+)(.+)$/.exec(line);
        if (list) {
            const ordered = list[2] !== undefined;
            const pattern = ordered ? /^\s*\d+[.)]\s+(.+)$/ : /^\s*[-*+]\s+(.+)$/;
            const items = [];
            while (index < lines.length) {
                const item = pattern.exec(lines[index]);
                if (!item) break;
                items.push(`<li>${markdownInline(item[1])}</li>`);
                index++;
            }
            const tag = ordered ? "ol" : "ul";
            const start = ordered ? ` start="${Number(list[2])}"` : "";
            blocks.push(`<${tag}${start}>${items.join("")}</${tag}>`);
            continue;
        }
        const paragraph = [line];
        index++;
        while (index < lines.length && lines[index].trim() && !blockAt(index)) paragraph.push(lines[index++]);
        blocks.push(`<p>${paragraph.map(markdownInline).join("<br>")}</p>`);
    }
    return blocks.join("");
}

function renderActivityMarkdown(element, message) {
    const html = renderConversationMarkdown(message);
    if (html === null) return false;
    element.innerHTML = html;
    element.classList.add("activity-markdown");
    element.activityRawText = String(message);
    return true;
}

function addActivity(message, level = "info", workerId = "", container = logContainer, animate = true, timestamp = null) {
    if (container === logContainer) activeActivityStream?.finish?.();
    const wasFollowing = container === logContainer && shouldFollowConversation();
    const category = activityCategory(message, level);
    if (category === "usage" && container !== document.getElementById("reportLogContainer")) return addUsage(message, workerId);
    const screenshotRound = /Sending screenshot to AI for analysis \(round (\d+)\)/i.exec(String(message));
    const group = getActivityGroup(workerId, container, category, Boolean(screenshotRound));
    if (screenshotRound) group.dataset.executionRound = screenshotRound[1];
    const entry = document.createElement("div");
    entry.className = `activity-entry activity-${level}`;
    if (/AI (?:says|thinking):/i.test(String(message))) {
        entry.classList.add("activity-ai-content");
    }
    const dot = document.createElement("span");
    dot.className = "activity-dot";
    const text = document.createElement("span");
    const time = document.createElement("time");
    time.textContent = timestamp === null ? new Date().toLocaleTimeString("en-US", {
        hour12: false,
        hour: "2-digit",
        minute: "2-digit",
    }) : formatLogTime(timestamp);
    entry.append(dot, text, time);
    group.querySelector(".activity-entries").appendChild(entry);
    group.querySelector("summary small").textContent = String(message).slice(0, 80);
    const formatted = (category === "ai" || level === "ai") && renderActivityMarkdown(text, message);
    if (formatted) animate = false;
    if (!animate && !formatted) text.textContent = message;
    followConversation(wasFollowing);
    entry.streamDone = animate ? streamText(text, message, 7) : Promise.resolve();
    if (!animate) return entry;
    activeActivityStream = entry.streamDone;
    entry.streamDone.then(() => {
        if (activeActivityStream === entry.streamDone) activeActivityStream = null;
    });
    return entry;
}

function workerUsageContainer(workerId) {
    return workerId && workerId !== selectedWorkerId
        ? ensureWorkerViewState(workerId).usage
        : usageContainer;
}

function setCurrentCost(cost, workerId = selectedWorkerId, usage = {}) {
    const formatted = `$${Number(cost || 0).toFixed(6)}`;
    const cached = Number.isSafeInteger(usage.cached_input_tokens) && usage.cached_input_tokens >= 0
        && usage.cached_input_tokens <= usage.input_tokens
        ? usage.cached_input_tokens.toLocaleString("en-US") : "unavailable";
    const tokens = Number.isSafeInteger(usage.input_tokens) && usage.input_tokens >= 0
        && Number.isSafeInteger(usage.output_tokens) && usage.output_tokens >= 0
        ? `Input: ${usage.input_tokens.toLocaleString("en-US")} · Cached (in Input): ${cached} · Output: ${usage.output_tokens.toLocaleString("en-US")} · Total: ${(usage.input_tokens + usage.output_tokens).toLocaleString("en-US")} tokens`
        : "Token usage unavailable";
    if (!workerId || workerId === selectedWorkerId) {
        currentCostValue.textContent = formatted;
        currentTokenUsage.textContent = tokens;
        return;
    }
    const state = ensureWorkerViewState(workerId);
    state.currentCost = formatted;
    state.currentTokenUsage = tokens;
}

function addUsage(message, workerId = selectedWorkerId) {
    const container = workerUsageContainer(workerId);
    const text = String(message || "").trim();
    if (!text || /^[━─]+$/.test(text)) return null;
    container.querySelector(".empty-hint")?.remove();
    const kind = /(?:Grand Total Cost|Replay verification|AI execution\s*:|^TOTAL\s*:)/i.test(text)
        ? "total"
        : /^Status:/i.test(text) ? "response" : "cost";
    let card = container.lastElementChild;
    if (kind !== "total" || card?.dataset.usageKind !== kind) {
        card = document.createElement("article");
        card.className = `usage-card usage-card-${kind}`;
        card.dataset.usageKind = kind;
        const label = document.createElement("strong");
        label.textContent = kind === "response" ? "Response usage" : kind === "total" ? "Total cost" : "Cost";
        card.appendChild(label);
        container.appendChild(card);
    }
    const row = document.createElement("p");
    row.textContent = text;
    card.appendChild(row);
    container.scrollTop = container.scrollHeight;
    return card;
}

function appendLiveActivityDelta(data, streams, label) {
    const wasFollowing = workerConversationContainer(data.worker_id) === logContainer && shouldFollowConversation();
    const key = streamKey(data);
    let entry = streams.get(key);
    if (!entry) {
        const container = workerConversationContainer(data.worker_id);
        entry = addActivity(label, "ai", data.worker_id, container, false);
        streams.set(key, entry);
    }
    const text = entry.children[1];
    text.textContent += data.delta || "";
    entry.closest(".activity-group")?.querySelector("summary small")?.replaceChildren(
        document.createTextNode(text.textContent.slice(0, 80))
    );
    if (entry.closest("#logContainer")) followConversation(wasFollowing);
}

function finalizeLiveActivityStream(data, streams, label, messages = []) {
    const wasFollowing = workerConversationContainer(data.worker_id) === logContainer && shouldFollowConversation();
    const key = streamKey(data);
    const entry = streams.get(key);
    if (!entry) {
        messages.forEach((message) => addWorkerLog(`${label}${message}`, "ai", data.worker_id));
        return;
    }
    const text = entry.children[1];
    const message = `${label}${messages.join("\n\n")}`;
    if (!renderActivityMarkdown(text, message)) text.textContent = message;
    entry.closest(".activity-group")?.querySelector("summary small")?.replaceChildren(
        document.createTextNode(message.slice(0, 80))
    );
    streams.delete(key);
    if (entry.closest("#logContainer")) followConversation(wasFollowing);
}

function addLog(message, level = "info") {
    addWorkerLog(message, level, selectedWorkerId);
}

function clearLog() {
    resetConversationActivity();
    stopConversationIdleIndicator();
    logContainer.innerHTML = '<div class="conversation-empty"><span>✦</span><p>Conversation cleared</p></div>';
    usageContainer.innerHTML = '<p class="empty-hint">No usage yet</p>';
    currentCostValue.textContent = "$0.000000";
    currentTokenUsage.textContent = EMPTY_TOKEN_USAGE;
    if (activeWorkerIds.has(selectedWorkerId)) markConversationActivity();
}

function addStepCard(data, container = stepsContainer) {
    // Clear placeholder on first insert
    if (container.querySelector(".empty-hint")) {
        container.innerHTML = "";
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

    container.appendChild(card);
    container.scrollTop = container.scrollHeight;
}

function startStream(isRecovery = false) {
    clearTimeout(streamRecoveryTimer);
    streamRecoveryTimer = null;
    if (!isRecovery) streamRecoveryAttempt = 0;
    stopRemoteMedia();
    if (!selectedWorkerId || document.hidden) return;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    const workerId = selectedWorkerId;
    // Each controller owns its media peer; other tabs must not stop this preview.
    streamingWorkerId = workerId;
    const generation = frameStreamGeneration;
    renderMachineScreens(workerId, generation);
    showInitialMachineFrame(workerId, generation);
    const worker = workers.find((item) => item.worker_id === workerId);
    if (worker?.capabilities?.includes("webrtc") && "RTCPeerConnection" in window) {
        startWebRTCStream(workerId);
    } else {
        requestFrameFallback();
    }
}

async function showInitialMachineFrame(workerId, generation) {
    const image = machineScreenGrid.querySelector(`img[data-worker-id="${CSS.escape(workerId)}"]`);
    const video = machineScreenGrid.querySelector(`video[data-worker-id="${CSS.escape(workerId)}"]`);
    if (!image || !video) return;
    await refreshMachineFrame(image, workerId, Date.now(), generation);
    if (
        generation !== frameStreamGeneration
        || workerId !== selectedWorkerId
        || !image.dataset.frameObjectUrl
        || video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA
    ) return;
    video.hidden = true;
    image.hidden = false;
}

function scheduleStreamRecovery(workerId = selectedWorkerId, delay = 1000) {
    if (!workerId || workerId !== selectedWorkerId || document.hidden || streamRecoveryTimer) return;
    const recoveryDelay = delay === 0
        ? 0
        : Math.max(delay, Math.min(10000, 1000 * (2 ** streamRecoveryAttempt)));
    streamRecoveryAttempt += 1;
    streamRecoveryTimer = setTimeout(() => {
        streamRecoveryTimer = null;
        if (workerId !== selectedWorkerId || document.hidden) return;
        startStream(true);
    }, recoveryDelay);
}

function armRemoteFrameWatchdog(workerId, video) {
    const generation = frameStreamGeneration;
    const playbackTime = video.currentTime;
    streamRecoveryAttempt = 0;
    if (streamRecoveryTimer) {
        clearTimeout(streamRecoveryTimer);
        streamRecoveryTimer = null;
    }
    clearTimeout(remoteFrameWatchdog);
    remoteFrameWatchdog = setTimeout(() => {
        if (generation === frameStreamGeneration && workerId === selectedWorkerId && video.isConnected && !video.hidden) {
            // Older browsers have no requestVideoFrameCallback. Check actual
            // playback progress rather than reconnecting healthy video every 5s.
            if (!video.paused && video.currentTime > playbackTime) {
                armRemoteFrameWatchdog(workerId, video);
                return;
            }
            console.warn("Remote video stopped producing frames; reconnecting media session");
            scheduleStreamRecovery(workerId, 0);
        }
    }, 5000);
}

function beginFrameFallback() {
    if (!selectedWorkerId || !remotePeerId) return;
    clearTimeout(remotePeerTimeout);
    remotePeerTimeout = null;
    frameFallbackPending = false;
    clearInterval(framePollingTimer);
    usingFrameFallback = true;
    machineScreenGrid.querySelector("video[data-worker-id]")?.setAttribute("hidden", "");
    machineScreenGrid.querySelector("img[data-worker-id]")?.removeAttribute("hidden");
    const workerId = selectedWorkerId;
    const generation = frameStreamGeneration;
    renderMachineScreens(workerId, generation);
    framePollingTimer = setInterval(() => {
        renderMachineScreens(workerId, generation);
    }, 150);
}

function stopFramePolling() {
    if (framePollingTimer) {
        clearInterval(framePollingTimer);
        framePollingTimer = null;
    }
    streamingWorkerId = null;
    frameStreamGeneration += 1;
    frameRequestController?.abort();
    frameRequestController = null;
}

function stopRemoteMedia() {
    stopFramePolling();
    clearTimeout(remotePeerTimeout);
    remotePeerTimeout = null;
    clearTimeout(remoteFrameWatchdog);
    remoteFrameWatchdog = null;
    frameRefreshFailureCount = 0;
    usingFrameFallback = false;
    frameFallbackPending = false;
    const peerId = remotePeerId;
    remotePeerId = null;
    if (remotePeerConnection) {
        remotePeerConnection.ontrack = null;
        remotePeerConnection.onconnectionstatechange = null;
        remotePeerConnection.close();
        remotePeerConnection = null;
    }
    showLastMachineFrame();
    machineScreenGrid.querySelectorAll("video[data-worker-id]").forEach((video) => {
        video.srcObject = null;
    });
    if (peerId && ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ action: "webrtc_stop", peer_id: peerId }));
    }
}

function showLastMachineFrame() {
    machineScreenGrid.querySelectorAll("video[data-worker-id]").forEach((video) => {
        video.hidden = true;
    });
    machineScreenGrid.querySelectorAll("img[data-worker-id]").forEach((image) => {
        image.hidden = !image.dataset.frameObjectUrl;
    });
}

function stopStream() {
    clearTimeout(streamRecoveryTimer);
    streamRecoveryTimer = null;
    streamRecoveryAttempt = 0;
    stopRemoteMedia();
    revokeMachineFrameUrls();
    machineScreenGrid.hidden = true;
    machineScreenGrid.innerHTML = "";
    delete machineScreenGrid.dataset.workerIds;
    screenshotPlaceholder.style.display = "";
}

function createWorkerViewState() {
    const conversation = document.createElement("div");
    conversation.innerHTML = '<div class="conversation-empty"><span>✦</span><p>Ready to work on your next task</p></div>';
    const usage = document.createElement("div");
    usage.innerHTML = '<p class="empty-hint">No usage yet</p>';
    const steps = document.createElement("div");
    steps.innerHTML = '<p class="empty-hint">No steps executed yet</p>';
    const stateStatusIndicator = document.createElement("span");
    stateStatusIndicator.className = "status-dot status-idle";
    const stateStatusText = document.createElement("span");
    stateStatusText.textContent = "Ready";
    const stateStepCounter = document.createElement("span");
    return {
        conversation,
        usage,
        currentCost: "$0.000000",
        currentTokenUsage: EMPTY_TOKEN_USAGE,
        steps,
        statusIndicator: stateStatusIndicator,
        statusTextElement: stateStatusText,
        stepCounter: stateStepCounter,
        stepCount: 0,
    };
}

function ensureWorkerViewState(workerId) {
    if (!workerViewStates.has(workerId)) workerViewStates.set(workerId, createWorkerViewState());
    return workerViewStates.get(workerId);
}

function saveSelectedWorkerView() {
    if (!selectedWorkerId) return;
    const state = ensureWorkerViewState(selectedWorkerId);
    state.conversation.replaceChildren(...logContainer.childNodes);
    state.usage.replaceChildren(...usageContainer.childNodes);
    state.currentCost = currentCostValue.textContent;
    state.currentTokenUsage = currentTokenUsage.textContent;
    state.steps.replaceChildren(...stepsContainer.childNodes);
    state.statusIndicator.className = statusIndicator.className;
    state.statusTextElement.textContent = statusText.textContent;
    state.stepCounter.textContent = stepCounter.textContent;
    state.stepCount = currentStepCount;
}

function restoreSelectedWorkerView() {
    const state = ensureWorkerViewState(selectedWorkerId);
    logContainer.replaceChildren(...state.conversation.childNodes);
    usageContainer.replaceChildren(...state.usage.childNodes);
    currentCostValue.textContent = state.currentCost;
    currentTokenUsage.textContent = state.currentTokenUsage;
    stepsContainer.replaceChildren(...state.steps.childNodes);
    statusIndicator.className = state.statusIndicator.className;
    statusText.textContent = state.statusTextElement.textContent;
    stepCounter.textContent = state.stepCounter.textContent;
    currentStepCount = state.stepCount;
    followConversation(true);
}

function selectWorker(workerId) {
    if (!workerId || workerId === selectedWorkerId) return;
    releaseManualControl();
    stopConversationIdleIndicator(selectedWorkerId);
    saveSelectedWorkerView();
    resetConversationActivity();
    selectedWorkerId = workerId;
    restoreSelectedWorkerView();
    renderWorkerTargets();
    updateTaskControls();
    startStream();
}

function waitForWorkerRefresh(delay, signal) {
    return new Promise((resolve, reject) => {
        const timer = setTimeout(resolve, delay);
        signal.addEventListener("abort", () => {
            clearTimeout(timer);
            reject(new DOMException("Worker refresh cancelled", "AbortError"));
        }, { once: true });
    });
}

async function loadWorkers({ retryEmpty = true } = {}) {
    const generation = ++workerLoadGeneration;
    const previousSelectedWorkerId = selectedWorkerId;
    workerLoadController?.abort();
    const controller = new AbortController();
    workerLoadController = controller;

    try {
        let data = null;
        const attempts = retryEmpty ? (workers.length ? 5 : 3) : 1;
        for (let attempt = 0; attempt < attempts; attempt += 1) {
            const response = await fetch(`/api/workers?_=${Date.now()}`, {
                cache: "no-store",
                signal: controller.signal,
                headers: { Accept: "application/json" },
            });
            if (!response.ok) throw new Error(`Unable to load machines (${response.status})`);
            data = await response.json();
            if ((data.workers || []).length || attempt === attempts - 1) break;
            await waitForWorkerRefresh(500 * (attempt + 1), controller.signal);
        }
        if (generation !== workerLoadGeneration) return;
        workers = data.workers || [];
        workerOwnerNames.clear();
        workers.forEach((worker) => {
            if (worker.busy && worker.owner_name) workerOwnerNames.set(worker.worker_id, worker.owner_name);
            if (worker.busy && worker.control_mode === "task") activeWorkerIds.add(worker.worker_id);
            else activeWorkerIds.delete(worker.worker_id);
        });
        occupiedWorkerIds = new Set(
            workers
                .filter((worker) => worker.busy && worker.control_mode !== "task" && !activeWorkerIds.has(worker.worker_id))
                .map((worker) => worker.worker_id)
        );
        if (!workers.some((worker) => worker.worker_id === selectedWorkerId)) {
            saveSelectedWorkerView();
            selectedWorkerId = workers[0]?.worker_id || null;
            if (selectedWorkerId) restoreSelectedWorkerView();
        }
        updateTaskControls();
        setManualControlState(manualControlWorkerId);
        if (selectedWorkerId !== previousSelectedWorkerId || streamingWorkerId !== selectedWorkerId) {
            startStream();
        } else {
            renderMachineScreens();
        }
    } catch (error) {
        if (error.name === "AbortError" || generation !== workerLoadGeneration) return;
        console.error("Failed to load workers:", error);
        if (!workers.length) {
            machineTargetList.innerHTML = '<p class="empty-hint">Unable to load machines</p>';
        }
    } finally {
        if (generation === workerLoadGeneration) workerLoadController = null;
    }
}

function renderWorkerTargets() {
    if (!workers.length) {
        machineTargetList.innerHTML = '<p class="empty-hint">No remote machines connected</p>';
        return;
    }
    machineTargetList.innerHTML = workers.map((worker) => `
        <button type="button" class="machine-target-item ${worker.worker_id === selectedWorkerId ? "selected" : ""} ${activeWorkerIds.has(worker.worker_id) || worker.status === "running" ? "running" : occupiedWorkerIds.has(worker.worker_id) ? "occupied" : "free"}" data-worker-id="${escapeAttr(worker.worker_id)}" aria-pressed="${worker.worker_id === selectedWorkerId}">
        <span><strong>${escapeHtml(worker.name)}</strong><small>${worker.display_width} x ${worker.display_height} · ${escapeHtml(workerStatusLabel(worker))}</small></span></button>`).join("");
    machineTargetList.querySelectorAll(".machine-target-item").forEach((item) => {
        item.addEventListener("click", () => selectWorker(item.dataset.workerId));
    });
}

function selectedWorkerIds() {
    return selectedWorkerId ? [selectedWorkerId] : [];
}

function renderMachineScreens(workerId = selectedWorkerId, generation = frameStreamGeneration) {
    if (
        document.hidden
        || document.getElementById("agentView").hidden
        || workerId !== selectedWorkerId
        || generation !== frameStreamGeneration
    ) return;
    const screenWorkers = workers.filter((worker) => worker.worker_id === workerId);
    if (!screenWorkers.length) {
        machineScreenGrid.hidden = true;
        screenshotPlaceholder.style.display = "";
        return;
    }
    screenshotPlaceholder.style.display = "none";
    machineScreenGrid.hidden = false;
    const visibleWorkerIds = screenWorkers.map((worker) => worker.worker_id).join("|");
    const renderedWorkerIds = [...machineScreenGrid.querySelectorAll("img[data-worker-id]")]
        .map((image) => image.dataset.workerId)
        .join("|");
    if (
        machineScreenGrid.dataset.workerIds !== visibleWorkerIds
        || renderedWorkerIds !== visibleWorkerIds
    ) {
        revokeMachineFrameUrls();
        machineScreenGrid.dataset.workerIds = visibleWorkerIds;
        machineScreenGrid.classList.toggle("single-machine", screenWorkers.length === 1);
        machineScreenGrid.innerHTML = screenWorkers.map((worker) => `
            <article class="machine-screen-card" data-worker-id="${escapeAttr(worker.worker_id)}"><header><strong>${escapeHtml(worker.name)}</strong><small>${escapeHtml(workerStatusLabel(worker))}</small></header>
            <video data-worker-id="${escapeAttr(worker.worker_id)}" aria-label="${escapeAttr(worker.name)} live WebRTC screen" autoplay muted playsinline hidden></video>
            <img data-worker-id="${escapeAttr(worker.worker_id)}" alt="${escapeAttr(worker.name)} fallback screen" draggable="false" hidden></article>`).join("");
    }
    screenWorkers.forEach((worker) => {
        const status = machineScreenGrid.querySelector(
            `.machine-screen-card[data-worker-id="${CSS.escape(worker.worker_id)}"] header small`
        );
        if (status) status.textContent = workerStatusLabel(worker);
    });
    if (!usingFrameFallback) return;
    const frameTime = Date.now();
    screenWorkers.forEach((worker) => {
        const image = machineScreenGrid.querySelector(`img[data-worker-id="${CSS.escape(worker.worker_id)}"]`);
        if (image) refreshMachineFrame(image, worker.worker_id, frameTime, generation);
    });
}

function waitForIceGathering(peer) {
    if (peer.iceGatheringState === "complete") return Promise.resolve();
    return new Promise((resolve) => {
        const timeout = setTimeout(() => {
            peer.removeEventListener("icegatheringstatechange", handleState);
            resolve();
        }, 5000);
        const handleState = () => {
            if (peer.iceGatheringState === "complete") {
                clearTimeout(timeout);
                peer.removeEventListener("icegatheringstatechange", handleState);
                resolve();
            }
        };
        peer.addEventListener("icegatheringstatechange", handleState);
    });
}

async function getWebRTCConfiguration() {
    if (webRTCConfiguration) return webRTCConfiguration;
    try {
        const response = await fetch("/api/webrtc/config", { cache: "no-store" });
        if (!response.ok) throw new Error(`WebRTC configuration failed (${response.status})`);
        const data = await response.json();
        webRTCConfiguration = { iceServers: Array.isArray(data.iceServers) ? data.iceServers : [] };
    } catch (error) {
        console.warn("Unable to load WebRTC configuration:", error);
        webRTCConfiguration = { iceServers: [] };
    }
    return webRTCConfiguration;
}

async function startWebRTCStream(workerId) {
    const generation = frameStreamGeneration;
    const peerId = crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`;
    const configuration = await getWebRTCConfiguration();
    if (generation !== frameStreamGeneration || workerId !== selectedWorkerId || streamingWorkerId !== workerId) return;
    const peer = new RTCPeerConnection(configuration);
    remotePeerId = peerId;
    remotePeerConnection = peer;
    const isCurrentPeer = () => generation === frameStreamGeneration
        && peer === remotePeerConnection && workerId === selectedWorkerId;
    peer.addTransceiver("video", { direction: "recvonly" });
    peer.ontrack = (event) => {
        if (!isCurrentPeer()) return;
        const video = machineScreenGrid.querySelector(`video[data-worker-id="${CSS.escape(workerId)}"]`);
        const image = machineScreenGrid.querySelector(`img[data-worker-id="${CSS.escape(workerId)}"]`);
        if (!video) return;
        const markFrameReceived = () => {
            if (!isCurrentPeer() || !video.isConnected) return;
            clearTimeout(remotePeerTimeout);
            remotePeerTimeout = null;
            video.hidden = false;
            if (image) image.hidden = true;
            armRemoteFrameWatchdog(workerId, video);
        };
        video.addEventListener("loadeddata", markFrameReceived, { once: true });
        video.srcObject = event.streams[0] || new MediaStream([event.track]);
        event.track.addEventListener("ended", () => {
            if (isCurrentPeer()) scheduleStreamRecovery(workerId, 0);
        }, { once: true });
        event.track.addEventListener("mute", () => {
            if (isCurrentPeer()) scheduleStreamRecovery(workerId, 1500);
        });
        if ("requestVideoFrameCallback" in video) {
            const watchFrames = () => {
                if (!isCurrentPeer() || !video.isConnected) return;
                markFrameReceived();
                video.requestVideoFrameCallback(watchFrames);
            };
            video.requestVideoFrameCallback(watchFrames);
        }
        video.play().catch(() => {});
    };
    peer.onconnectionstatechange = () => {
        if (!isCurrentPeer()) return;
        if (["failed", "closed"].includes(peer.connectionState)) requestFrameFallback();
        if (peer.connectionState === "disconnected") {
            scheduleStreamRecovery(workerId, 3000);
        }
        // Connected transport is not proof of a displayed frame. Only a decoded
        // frame may cancel the first-frame deadline.
    };
    try {
        const offer = await peer.createOffer();
        if (!isCurrentPeer()) return;
        await peer.setLocalDescription(offer);
        if (!isCurrentPeer()) return;
        await waitForIceGathering(peer);
        if (!isCurrentPeer()) return;
        if (!ws || ws.readyState !== WebSocket.OPEN) {
            peer.close();
            if (peer === remotePeerConnection) {
                remotePeerConnection = null;
                remotePeerId = null;
            }
            return;
        }
        ws.send(JSON.stringify({
            action: "webrtc_start",
            worker_id: workerId,
            peer_id: peerId,
            offer: { type: peer.localDescription.type, sdp: peer.localDescription.sdp },
        }));
        remotePeerTimeout = setTimeout(() => {
            if (isCurrentPeer()) requestFrameFallback();
        }, 8000);
    } catch (error) {
        if (!isCurrentPeer()) return;
        console.warn("Unable to start WebRTC:", error);
        requestFrameFallback();
    }
}

async function applyWebRTCAnswer(data) {
    if (data.peer_id !== remotePeerId || data.worker_id !== selectedWorkerId || !remotePeerConnection) return;
    const peer = remotePeerConnection;
    try {
        await peer.setRemoteDescription(data.answer);
    } catch (error) {
        if (peer !== remotePeerConnection) return;
        console.warn("Unable to apply WebRTC answer:", error);
        requestFrameFallback();
    }
}

function requestFrameFallback() {
    if (!selectedWorkerId || usingFrameFallback || frameFallbackPending || !ws || ws.readyState !== WebSocket.OPEN) return;
    clearTimeout(remotePeerTimeout);
    clearTimeout(remoteFrameWatchdog);
    remoteFrameWatchdog = null;
    frameFallbackPending = true;
    if (!remotePeerId) remotePeerId = crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`;
    if (remotePeerConnection) {
        remotePeerConnection.ontrack = null;
        remotePeerConnection.onconnectionstatechange = null;
        remotePeerConnection.close();
        remotePeerConnection = null;
    }
    showLastMachineFrame();
    const workerId = selectedWorkerId;
    const generation = frameStreamGeneration;
    ws.send(JSON.stringify({
        action: "frame_fallback",
        worker_id: workerId,
        peer_id: remotePeerId,
    }));
    remotePeerTimeout = setTimeout(() => {
        remotePeerTimeout = null;
        if (generation === frameStreamGeneration && frameFallbackPending) {
            scheduleStreamRecovery(workerId, 0);
        }
    }, 5000);
}

function revokeMachineFrameUrls() {
    machineScreenGrid.querySelectorAll("img[data-frame-object-url]").forEach((image) => {
        URL.revokeObjectURL(image.dataset.frameObjectUrl);
    });
}

async function refreshMachineFrame(image, workerId, frameTime, generation) {
    if (image.dataset.frameLoading === "true") return;
    image.dataset.frameLoading = "true";
    let nextObjectUrl = null;
    const controller = new AbortController();
    frameRequestController = controller;
    try {
        const response = await fetch(
            `/api/workers/${encodeURIComponent(workerId)}/frame?t=${frameTime}`,
            { cache: "no-store", signal: controller.signal }
        );
        if (!response.ok) throw new Error(`Frame request failed (${response.status})`);
        nextObjectUrl = URL.createObjectURL(await response.blob());
        const preload = new Image();
        await new Promise((resolve, reject) => {
            preload.onload = resolve;
            preload.onerror = () => reject(new Error("Remote frame could not be decoded"));
            preload.src = nextObjectUrl;
        });
        if (
            controller.signal.aborted
            || generation !== frameStreamGeneration
            || workerId !== selectedWorkerId
            || workerId !== streamingWorkerId
            || !image.isConnected
            || image.dataset.workerId !== workerId
        ) return;
        const previousObjectUrl = image.dataset.frameObjectUrl;
        image.src = nextObjectUrl;
        image.dataset.frameObjectUrl = nextObjectUrl;
        nextObjectUrl = null;
        frameRefreshFailureCount = 0;
        if (previousObjectUrl) {
            requestAnimationFrame(() => URL.revokeObjectURL(previousObjectUrl));
        }
    } catch (error) {
        if (error?.name !== "AbortError") {
            frameRefreshFailureCount += 1;
            console.debug("Remote frame refresh failed:", error);
            if (frameRefreshFailureCount >= 8) {
                frameRefreshFailureCount = 0;
                scheduleStreamRecovery(workerId, 500);
            }
        }
    } finally {
        if (nextObjectUrl) URL.revokeObjectURL(nextObjectUrl);
        image.dataset.frameLoading = "false";
        if (frameRequestController === controller) frameRequestController = null;
    }
}

function setManualControlState(workerId) {
    manualControlWorkerId = workerId || null;
    if (!manualControlWorkerId) {
        manualMoveInFlight = false;
        pendingManualMove = null;
        manualScrollInFlight = false;
        pendingManualScroll = null;
        manualPointerStart = null;
    }
    const active = Boolean(manualControlWorkerId && manualControlWorkerId === selectedWorkerId);
    machineScreenViewport.classList.toggle("manual-control-active", active);
    manualControlButton.classList.toggle("is-active", active);
    manualControlButton.textContent = active ? "Release Control" : "Take Control";
    manualControlButton.disabled = !currentUserName || !selectedWorkerId || activeWorkerIds.has(selectedWorkerId)
        || (occupiedWorkerIds.has(selectedWorkerId) && !active);
    manualControlStatus.textContent = active
        ? "Manual control active · Press Esc to release"
        : "Live view · View only";
    if (active) machineScreenViewport.focus();
}

function requestManualControl() {
    if (!currentUserName || !selectedWorkerId || activeWorkerIds.has(selectedWorkerId) || !ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({
        action: "manual_control",
        user_name: currentUserName,
        operation: "acquire",
        worker_id: selectedWorkerId,
    }));
}

function releaseManualControl() {
    if (!manualControlWorkerId) return;
    flushManualText();
    const workerId = manualControlWorkerId;
    setManualControlState(null);
    if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ action: "manual_control", operation: "release", worker_id: workerId }));
    }
}

function toggleManualControl() {
    if (manualControlWorkerId === selectedWorkerId) releaseManualControl();
    else requestManualControl();
}

function sendManualInput(input) {
    if (manualControlWorkerId !== selectedWorkerId || !ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({
        action: "manual_control",
        operation: "input",
        worker_id: selectedWorkerId,
        input,
    }));
}

function flushManualMove() {
    if (manualMoveInFlight || !pendingManualMove) return;
    const point = pendingManualMove;
    pendingManualMove = null;
    manualMoveInFlight = true;
    sendManualInput({ type: "move", ...point });
}

function queueManualMove(point) {
    pendingManualMove = point;
    flushManualMove();
}

function flushManualScroll() {
    if (manualScrollInFlight || !pendingManualScroll) return;
    const scroll = pendingManualScroll;
    pendingManualScroll = null;
    manualScrollInFlight = true;
    sendManualInput({ type: "scroll", ...scroll });
}

function queueManualScroll(point, scrollX, scrollY) {
    if (pendingManualScroll) {
        pendingManualScroll.x = point.x;
        pendingManualScroll.y = point.y;
        pendingManualScroll.scroll_x = Math.max(-2400, Math.min(2400, pendingManualScroll.scroll_x + scrollX));
        pendingManualScroll.scroll_y = Math.max(-2400, Math.min(2400, pendingManualScroll.scroll_y + scrollY));
    } else {
        pendingManualScroll = { ...point, scroll_x: scrollX, scroll_y: scrollY };
    }
    flushManualScroll();
}

function flushManualText() {
    clearTimeout(manualTypeTimer);
    manualTypeTimer = null;
    if (!manualTypeBuffer) return;
    const text = manualTypeBuffer;
    manualTypeBuffer = "";
    sendManualInput({ type: "type", text });
}

function queueManualText(text) {
    manualTypeBuffer += text;
    clearTimeout(manualTypeTimer);
    manualTypeTimer = setTimeout(flushManualText, 70);
}

function remotePoint(image, clientX, clientY) {
    const worker = workers.find((item) => item.worker_id === selectedWorkerId);
    if (!worker) return null;
    const rect = image.getBoundingClientRect();
    const targetWidth = worker.display_width;
    const targetHeight = worker.display_height;
    const mediaWidth = image.videoWidth || image.naturalWidth || targetWidth;
    const mediaHeight = image.videoHeight || image.naturalHeight || targetHeight;
    if (!rect.width || !rect.height || !mediaWidth || !mediaHeight || !targetWidth || !targetHeight) return null;
    const scale = Math.min(rect.width / mediaWidth, rect.height / mediaHeight);
    const renderedWidth = mediaWidth * scale;
    const renderedHeight = mediaHeight * scale;
    const left = rect.left + (rect.width - renderedWidth) / 2;
    const top = rect.top + (rect.height - renderedHeight) / 2;
    if (clientX < left || clientX > left + renderedWidth || clientY < top || clientY > top + renderedHeight) return null;
    return {
        x: Math.max(0, Math.min(targetWidth - 1, Math.round((clientX - left) / renderedWidth * (targetWidth - 1)))),
        y: Math.max(0, Math.min(targetHeight - 1, Math.round((clientY - top) / renderedHeight * (targetHeight - 1)))),
    };
}

function manualImageFromEvent(event) {
    return event.target.closest?.("img[data-worker-id], video[data-worker-id]")
        || machineScreenViewport.querySelector("video[data-worker-id]:not([hidden]), img[data-worker-id]:not([hidden])")
        || null;
}

function initManualRemoteControl() {
    machineScreenViewport.addEventListener("contextmenu", (event) => {
        if (manualControlWorkerId === selectedWorkerId) event.preventDefault();
    });
    machineScreenViewport.addEventListener("pointerdown", (event) => {
        const image = manualImageFromEvent(event);
        if (manualControlWorkerId !== selectedWorkerId || !image) return;
        const point = remotePoint(image, event.clientX, event.clientY);
        if (!point) return;
        event.preventDefault();
        machineScreenViewport.focus();
        manualPointerStart = { ...point, clientX: event.clientX, clientY: event.clientY, pointerId: event.pointerId };
        machineScreenViewport.setPointerCapture?.(event.pointerId);
    });
    machineScreenViewport.addEventListener("pointermove", (event) => {
        if (manualControlWorkerId !== selectedWorkerId || manualPointerStart || event.buttons !== 0) return;
        const image = manualImageFromEvent(event);
        const point = image && remotePoint(image, event.clientX, event.clientY);
        if (point) queueManualMove(point);
    });
    machineScreenViewport.addEventListener("pointerup", (event) => {
        if (!manualPointerStart || manualPointerStart.pointerId !== event.pointerId) return;
        const image = manualImageFromEvent(event) || machineScreenViewport.querySelector("video[data-worker-id]:not([hidden]), img[data-worker-id]:not([hidden])");
        const end = image && remotePoint(image, event.clientX, event.clientY);
        const moved = Math.hypot(event.clientX - manualPointerStart.clientX, event.clientY - manualPointerStart.clientY) > 6;
        if (end && moved) {
            suppressManualClick = true;
            sendManualInput({ type: "drag", start_x: manualPointerStart.x, start_y: manualPointerStart.y, end_x: end.x, end_y: end.y });
        }
        manualPointerStart = null;
    });
    machineScreenViewport.addEventListener("pointercancel", () => {
        manualPointerStart = null;
        suppressManualClick = false;
    });
    machineScreenViewport.addEventListener("click", (event) => {
        const image = manualImageFromEvent(event);
        if (manualControlWorkerId !== selectedWorkerId || !image) return;
        if (suppressManualClick) {
            suppressManualClick = false;
            return;
        }
        const point = remotePoint(image, event.clientX, event.clientY);
        if (!point) return;
        clearTimeout(manualClickTimer);
        manualClickTimer = setTimeout(() => sendManualInput({ type: "click", ...point, button: "left" }), 220);
    });
    machineScreenViewport.addEventListener("dblclick", (event) => {
        const image = manualImageFromEvent(event);
        if (manualControlWorkerId !== selectedWorkerId || !image) return;
        event.preventDefault();
        clearTimeout(manualClickTimer);
        const point = remotePoint(image, event.clientX, event.clientY);
        if (point) sendManualInput({ type: "double_click", ...point });
    });
    machineScreenViewport.addEventListener("auxclick", (event) => {
        const image = manualImageFromEvent(event);
        if (manualControlWorkerId !== selectedWorkerId || !image) return;
        event.preventDefault();
        const point = remotePoint(image, event.clientX, event.clientY);
        if (point) sendManualInput({ type: "click", ...point, button: event.button === 1 ? "middle" : "right" });
    });
    machineScreenViewport.addEventListener("wheel", (event) => {
        const image = manualImageFromEvent(event);
        if (manualControlWorkerId !== selectedWorkerId || !image) return;
        const point = remotePoint(image, event.clientX, event.clientY);
        if (!point) return;
        event.preventDefault();
        const deltaUnit = event.deltaMode === WheelEvent.DOM_DELTA_LINE
            ? 40
            : event.deltaMode === WheelEvent.DOM_DELTA_PAGE
                ? image.clientHeight
                : 1;
        queueManualScroll(
            point,
            Math.round(event.deltaX * deltaUnit * MANUAL_SCROLL_SENSITIVITY),
            Math.round(event.deltaY * deltaUnit * MANUAL_SCROLL_SENSITIVITY)
        );
    }, { passive: false });
    machineScreenViewport.addEventListener("keydown", (event) => {
        if (manualControlWorkerId !== selectedWorkerId) return;
        if (event.key === "Escape") {
            event.preventDefault();
            releaseManualControl();
            return;
        }
        const modifiers = [];
        if (event.ctrlKey) modifiers.push("ctrl");
        if (event.altKey) modifiers.push("alt");
        if (event.shiftKey) modifiers.push("shift");
        if (event.metaKey) modifiers.push("win");
        if (event.key.length === 1 && modifiers.length === 0) {
            event.preventDefault();
            queueManualText(event.key);
            return;
        }
        const ignored = new Set(["Control", "Alt", "Shift", "Meta"]);
        if (!ignored.has(event.key)) {
            event.preventDefault();
            flushManualText();
            sendManualInput({ type: "keypress", keys: [...modifiers, event.key.toLowerCase()] });
        }
    });
}

function setMachinePanelExpanded(expanded) {
    if (!machineScreenViewport || machinePanelTransitionInProgress) return;
    const shouldExpand = Boolean(expanded);
    if (!shouldExpand) releaseManualControl();
    const applyPanelState = () => {
        (shouldExpand ? expandedMachineMount : compactMachineMount).appendChild(machineScreenViewport);
        expandedMachinePanel.hidden = !shouldExpand;
        compactMachinePanel.hidden = shouldExpand;
        logResizeHandle.hidden = !shouldExpand;
        agentMainContent.classList.toggle("machine-panel-expanded", shouldExpand);
        agentMainContent.classList.toggle("machine-panel-collapsed", !shouldExpand);
        expandMachinePanelButton.setAttribute("aria-expanded", String(shouldExpand));
        renderMachineScreens();
    };
    const focusPanelControl = () => {
        (shouldExpand ? collapseMachinePanelButton : expandMachinePanelButton).focus();
    };

    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        applyPanelState();
        focusPanelControl();
        return;
    }

    const firstRect = machineScreenViewport.getBoundingClientRect();
    const transitionClone = machineScreenViewport.cloneNode(true);
    transitionClone.querySelectorAll("[id]").forEach((element) => element.removeAttribute("id"));
    const sourceVideos = machineScreenViewport.querySelectorAll("video");
    transitionClone.querySelectorAll("video").forEach((video, index) => {
        video.muted = true;
        video.srcObject = sourceVideos[index]?.srcObject || null;
        video.play().catch(() => {});
    });
    transitionClone.classList.add("machine-screen-transition-clone");
    document.body.appendChild(transitionClone);
    machineScreenViewport.style.visibility = "hidden";
    machinePanelTransitionInProgress = true;

    applyPanelState();
    const lastRect = machineScreenViewport.getBoundingClientRect();
    const scaleX = firstRect.width / Math.max(lastRect.width, 1);
    const scaleY = firstRect.height / Math.max(lastRect.height, 1);
    const translateX = firstRect.left - lastRect.left;
    const translateY = firstRect.top - lastRect.top;
    Object.assign(transitionClone.style, {
        left: `${lastRect.left}px`,
        top: `${lastRect.top}px`,
        width: `${lastRect.width}px`,
        height: `${lastRect.height}px`,
    });
    const animation = transitionClone.animate([
        { transform: `translate(${translateX}px, ${translateY}px) scale(${scaleX}, ${scaleY})`, borderRadius: "10px" },
        { transform: "translate(0, 0) scale(1, 1)", borderRadius: shouldExpand ? "0" : "10px" },
    ], {
        duration: 360,
        easing: "cubic-bezier(.2, .8, .2, 1)",
        fill: "forwards",
    });
    const finishTransition = () => {
        transitionClone.remove();
        machineScreenViewport.style.visibility = "";
        machinePanelTransitionInProgress = false;
        focusPanelControl();
    };
    animation.finished.then(finishTransition).catch(finishTransition);
}

function resetUI() {
    currentStepCount = 0;
    stepCounter.textContent = "";
    usageContainer.innerHTML = '<p class="empty-hint">No usage yet</p>';
    currentCostValue.textContent = "$0.000000";
    currentTokenUsage.textContent = EMPTY_TOKEN_USAGE;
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

function initUsageResizer() {
    const minimumUsageHeight = 96;
    const minimumStepsHeight = 110;

    const applyHeight = (height) => {
        const combinedHeight = usagePanel.getBoundingClientRect().height
            + executionStepsPanel.getBoundingClientRect().height;
        const maximumUsageHeight = Math.max(minimumUsageHeight, combinedHeight - minimumStepsHeight);
        const nextHeight = Math.max(minimumUsageHeight, Math.min(height, maximumUsageHeight));
        usagePanel.style.flexBasis = `${nextHeight}px`;
        usagePanel.style.height = `${nextHeight}px`;
        localStorage.setItem("usagePanelHeight", String(Math.round(nextHeight)));
    };

    const savedHeight = Number.parseInt(localStorage.getItem("usagePanelHeight") || "", 10);
    if (Number.isFinite(savedHeight)) {
        requestAnimationFrame(() => applyHeight(savedHeight));
    }

    usageResizeHandle.addEventListener("pointerdown", (event) => {
        event.preventDefault();
        const startY = event.clientY;
        const startHeight = usagePanel.getBoundingClientRect().height;
        usageResizeHandle.setPointerCapture(event.pointerId);
        usageResizeHandle.classList.add("is-dragging");

        const resize = (moveEvent) => applyHeight(startHeight + moveEvent.clientY - startY);
        const finish = () => {
            usageResizeHandle.classList.remove("is-dragging");
            usageResizeHandle.removeEventListener("pointermove", resize);
            usageResizeHandle.removeEventListener("pointerup", finish);
            usageResizeHandle.removeEventListener("pointercancel", finish);
        };
        usageResizeHandle.addEventListener("pointermove", resize);
        usageResizeHandle.addEventListener("pointerup", finish);
        usageResizeHandle.addEventListener("pointercancel", finish);
    });

    usageResizeHandle.addEventListener("keydown", (event) => {
        if (!['ArrowUp', 'ArrowDown'].includes(event.key)) return;
        event.preventDefault();
        const delta = event.key === "ArrowDown" ? 16 : -16;
        applyHeight(usagePanel.getBoundingClientRect().height + delta);
    });
}

// ════════════════════════ Task Operations ════════════════════════
function startTask() {
    if (!currentUserName) {
        initializeIdentity();
        return;
    }
    if (!modelsLoaded || !availableModels.some(model => model.id === currentMode)) {
        addLog("Select an available model before starting a task", "warning");
        return;
    }
    if (selectedWorkerId && activeWorkerIds.has(selectedWorkerId)) {
        addWorkerLog("⚠️ A task is already running or stopping on this machine", "warning", selectedWorkerId);
        return;
    }
    if (selectedWorkerId && occupiedWorkerIds.has(selectedWorkerId)) {
        addWorkerLog("⚠️ This machine is currently in use by another user", "warning", selectedWorkerId);
        return;
    }
    const task = taskInput.value.trim();
    if (!task) {
        addLog("⚠️ Please enter a task description", "warning");
        return;
    }

    if (!ws || ws.readyState !== WebSocket.OPEN) {
        addLog("❌ Not connected to server", "error");
        return;
    }
    const targetWorkerIds = selectedWorkerIds();
    if (!targetWorkerIds.length) {
        addLog("Select at least one remote machine", "warning");
        return;
    }

    releaseManualControl();
    const targetWorkerId = selectedWorkerId;
    activeWorkerIds.add(targetWorkerId);
    workerOwnerNames.set(targetWorkerId, currentUserName);
    isRunning = true;
    updateTaskControls();
    resetUI();
    workerViewStates.delete(targetWorkerId);
    resetConversationActivity();
    stopConversationIdleIndicator();
    logContainer.innerHTML = "";
    if (streamingWorkerId !== targetWorkerId || (!remotePeerConnection && !usingFrameFallback)) {
        startStream();
    } else {
        renderMachineScreens();
    }

    setStatus("running", "Submitting task...");
    addWorkerLog(`🚀 Submit task: ${task}`, "info", targetWorkerId);

    const replayAttemptsValue = parseInt(document.getElementById("replayAttempts").value, 10);
    const replayDelayValue = parseFloat(document.getElementById("replayDelay").value);
    const replayAttempts = Number.isFinite(replayAttemptsValue)
        ? Math.min(10, Math.max(1, replayAttemptsValue))
        : 3;
    const replayDelaySeconds = Number.isFinite(replayDelayValue)
        ? Math.min(60, Math.max(0, replayDelayValue))
        : 5;

    ws.send(
        JSON.stringify({
            action: "run_task",
            user_name: currentUserName,
            task: task,
            test_case_id: document.getElementById("testCaseIdInput").value.trim(),
            team_id: taskTeamSelect.value || selectedTeamId,
            max_iterations: parseInt(maxIterations.value) || 30,
            mode: currentMode,
            target_worker_ids: targetWorkerIds,
            replay_verification_attempts: replayAttempts,
            replay_verification_delay_seconds: replayDelaySeconds,
        })
    );
}

function stopTask() {
    const targetWorkerId = selectedWorkerId;
    if (!targetWorkerId || !canStopWorker(targetWorkerId)) return;
    if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ action: "stop_task", user_name: currentUserName, target_worker_ids: [targetWorkerId] }));
    }
    addWorkerLog("⚠️ Requesting task stop...", "warning", targetWorkerId);
    setWorkerStatus(targetWorkerId, "running", "Cancelling...");
    // UI state will be updated after receiving complete/status message from backend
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

function setSavedTasksAutoRefresh(enabled) {
    if (savedTasksRefreshTimer) {
        clearInterval(savedTasksRefreshTimer);
        savedTasksRefreshTimer = null;
    }
    if (enabled) {
        loadSavedTasks();
        savedTasksRefreshTimer = setInterval(loadSavedTasks, 5000);
    }
}

function setWorkerAutoRefresh(enabled) {
    if (workerStatusRefreshTimer) {
        clearInterval(workerStatusRefreshTimer);
        workerStatusRefreshTimer = null;
    }
    if (enabled) {
        loadWorkers({ retryEmpty: false });
        workerStatusRefreshTimer = setInterval(() => loadWorkers({ retryEmpty: false }), 3000);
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
        <div class="saved-task-item" data-desc="${escapeAttr(t.task_description)}" data-case-id="${escapeAttr(t.test_case_id || "")}">
            <div class="task-desc">${escapeHtml(t.task_description)}</div>
            <div class="task-meta">
                ${t.test_case_id ? `ID: ${escapeHtml(t.test_case_id)} · ` : ""}
                ${t.created_manually ? "Manually added" : `${t.step_count} saved steps`}  ·  ${formatDate(t.created_at)}
            </div>
        </div>
    `
        )
        .join("");

    // Attach click listeners after DOM is built so any description text is safe
    savedTasksList.querySelectorAll(".saved-task-item").forEach((el) => {
        el.addEventListener("click", () => reuseTask(el.dataset.desc, el.dataset.caseId));
    });
}

function reuseTask(description, testCaseId = "") {
    taskInput.value = description;
    document.getElementById("testCaseIdInput").value = testCaseId;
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
    setSavedTasksAutoRefresh(target === "agent");
    setWorkerAutoRefresh(target === "agent");
    if (target !== "agent") {
        workerLoadController?.abort();
        workerLoadController = null;
    }
    if (target !== "agent") stopStream();
    if (target === "teams") loadTeams();
    if (target === "reports") loadReports();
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
        renderReportTeamFilter();
        renderReports();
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
        loadSavedTasks();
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
    teamTasksList.innerHTML = tasks.map((task) => {
        const steps = task.steps || [];
        const executionSteps = steps.length
            ? `<details class="testcase-step-details">
                <summary>Execution Actions (${steps.length})</summary>
                <ol class="testcase-steps">${steps.map((step, index) => {
                const reasons = Array.isArray(step.reason) ? step.reason : [step.reason].filter(Boolean);
                const purpose = step.purpose || reasons.join(" / ");
                const testIndices = step.test_step_indices || [];
                const testContext = step.test_step_description
                    ? `Test step${testIndices.length > 1 ? "s" : ""}${testIndices.length ? ` ${testIndices.join(", ")}` : ""}: ${step.test_step_description}`
                    : "";
                return `<li>
                    <div class="testcase-step-header"><strong>Action ${step.replay_index || index + 1}${purpose ? `: ${escapeHtml(purpose)}` : ""}</strong><button type="button" class="btn-small testcase-step-edit" data-task-id="${escapeAttr(task.task_id)}" data-step-position="${index}" aria-label="Edit execution action ${index + 1}">Edit</button></div>
                    <span>${escapeHtml(step.action_detail || step.action_type || "Action details unavailable")}</span>
                    ${step.expected_outcome ? `<span class="testcase-step-expected">Expected: ${escapeHtml(step.expected_outcome)}</span>` : ""}
                    ${typeof step.original_expected_outcome === "string" ? `<span class="testcase-step-context">Original Expected (historical): ${escapeHtml(step.original_expected_outcome || "—")}</span>` : step.observed_outcome ? `<span class="testcase-step-context">${step.observation_source === "user" ? "Edited observation" : "Original observation"} (historical): ${escapeHtml(step.observed_outcome)}</span>` : ""}
                    ${testContext ? `<span class="testcase-step-context">${escapeHtml(testContext)}</span>` : ""}
                    ${step.manual_edit_at ? '<span class="testcase-step-edited">Manually edited · Not a new execution result</span>' : ""}
                </li>`;
            }).join("")}</ol>
            </details>`
            : '<p class="testcase-no-steps">No successful execution actions saved yet.</p>';
        return `
        <article class="testcase-item">
            <div class="testcase-header">
                <button type="button" class="testcase-load" data-task-id="${escapeAttr(task.task_id)}">
                    <span class="testcase-id">Test Case ID: <span>${escapeHtml(task.test_case_id || "")}</span></span>
                    <span class="testcase-title">${escapeHtml(task.task_description)}</span>
                    <span class="testcase-meta">${task.created_manually && !steps.length ? "Manually added" : `${task.step_count} saved actions`} · ${formatDate(task.created_at)}</span>
                </button>
                <div class="testcase-actions">
                    <button type="button" class="btn-small testcase-edit" data-task-id="${escapeAttr(task.task_id)}" aria-label="Edit test case">Edit</button>
                    <button type="button" class="btn-small btn-delete testcase-delete" data-task-id="${escapeAttr(task.task_id)}" aria-label="Delete test case">Delete</button>
                </div>
            </div>
            ${executionSteps}
        </article>`;
    }).join("");
    teamTasksList.querySelectorAll(".testcase-load").forEach((element) => {
        const task = tasks.find((item) => item.task_id === element.dataset.taskId);
        element.addEventListener("click", () => reuseTask(task.task_description, task.test_case_id || ""));
    });
    teamTasksList.querySelectorAll(".testcase-edit").forEach((element) => {
        const task = tasks.find((item) => item.task_id === element.dataset.taskId);
        element.addEventListener("click", () => editTestCase(task));
    });
    teamTasksList.querySelectorAll(".testcase-delete").forEach((element) => {
        const task = tasks.find((item) => item.task_id === element.dataset.taskId);
        element.addEventListener("click", () => deleteTestCase(task));
    });
    teamTasksList.querySelectorAll(".testcase-step-edit").forEach((element) => {
        const task = tasks.find((item) => item.task_id === element.dataset.taskId);
        element.addEventListener("click", () => editExecutionStep(task, Number(element.dataset.stepPosition)));
    });
}

function editExecutionStep(task, position) {
    if (savingExecutionStep || !task?.steps?.[position]) return;
    editingExecutionStep = { task, position, teamId: task.team_id || selectedTeamId };
    const step = task.steps[position];
    document.getElementById("executionStepEditorTitle").textContent = `Edit execution action ${step.replay_index || position + 1}`;
    for (const [id, field] of [
        ["editStepPurpose", "purpose"], ["editStepActionDetail", "action_detail"],
        ["editStepExpected", "expected_outcome"], ["editStepObserved", "observed_outcome"],
        ["editStepTestDescription", "test_step_description"],
    ]) document.getElementById(id).value = step[field] || "";
    const reasons = Array.isArray(step.reason) ? step.reason : [step.reason].filter(Boolean);
    document.getElementById("editStepReasons").value = JSON.stringify(reasons, null, 2);
    document.getElementById("editStepActions").value = JSON.stringify(step.action_raw || {}, null, 2);
    document.getElementById("editStepTestIndices").value = (step.test_step_indices || []).join(", ");
    const hasOriginalExpected = typeof step.original_expected_outcome === "string";
    document.getElementById("editStepOriginalExpected").value = step.original_expected_outcome || "";
    document.getElementById("editStepOriginalExpectedField").hidden = !hasOriginalExpected;
    document.getElementById("editStepObservedField").hidden = hasOriginalExpected;
    document.getElementById("executionStepEditorError").textContent = "";
    document.getElementById("executionStepEditor").hidden = false;
    document.getElementById("editStepPurpose").focus();
}

function closeExecutionStepEditor() {
    if (savingExecutionStep) return;
    editingExecutionStep = null;
    document.getElementById("executionStepEditor").hidden = true;
}

function executionStepDraft(revision) {
    const actionRaw = JSON.parse(document.getElementById("editStepActions").value);
    if (!actionRaw || typeof actionRaw !== "object" || Array.isArray(actionRaw)) throw new Error("Execution actions must be a JSON object.");
    const reason = JSON.parse(document.getElementById("editStepReasons").value);
    if (!Array.isArray(reason) || reason.some((item) => typeof item !== "string")) throw new Error("Reasons must be a JSON array of strings.");
    const indicesText = document.getElementById("editStepTestIndices").value.trim();
    const tokens = indicesText ? indicesText.split(",").map((part) => part.trim()) : [];
    if (tokens.some((part) => !/^[1-9]\d*$/.test(part) || !Number.isSafeInteger(Number(part)))) throw new Error("Test step numbers must be positive integers separated by commas.");
    return {
        revision, purpose: document.getElementById("editStepPurpose").value,
        reason, action_detail: document.getElementById("editStepActionDetail").value,
        action_raw: actionRaw, expected_outcome: document.getElementById("editStepExpected").value,
        observed_outcome: document.getElementById("editStepObserved").value,
        test_step_description: document.getElementById("editStepTestDescription").value,
        test_step_indices: tokens.map(Number),
    };
}

async function saveExecutionStepEdit(event) {
    event.preventDefault();
    if (!editingExecutionStep || savingExecutionStep) return;
    const editor = editingExecutionStep;
    const errorNode = document.getElementById("executionStepEditorError");
    errorNode.textContent = "";
    try {
        const payload = executionStepDraft(editor.task.revision);
        savingExecutionStep = true;
        document.querySelectorAll("#executionStepEditor button").forEach((button) => { button.disabled = true; });
        const response = await fetch(`/api/teams/${encodeURIComponent(editor.teamId)}/tasks/${encodeURIComponent(editor.task.task_id)}/steps/${editor.position}`, {
            method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok) {
            const detail = Array.isArray(data.detail) ? data.detail.map((item) => `${item.loc?.slice(1).join(".") || "Action"}: ${item.msg}`).join("; ") : data.detail;
            throw new Error(response.status === 409 ? "This test case changed since you opened it. Your draft is kept. Cancel and reopen the action to load the latest version." : detail || "Unable to save execution action");
        }
        savingExecutionStep = false;
        closeExecutionStepEditor();
        if (selectedTeamId === editor.teamId) await loadTeamTasks();
        await loadSavedTasks();
    } catch (error) {
        errorNode.textContent = error.message;
    } finally {
        savingExecutionStep = false;
        document.querySelectorAll("#executionStepEditor button").forEach((button) => { button.disabled = false; });
    }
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
    document.getElementById("editTestCaseId").value = task.test_case_id || "";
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
    const testCaseId = document.getElementById("editTestCaseId").value.trim();
    if (!taskDescription) return;
    if (taskDescription === editingTestCase.task_description.trim()
        && testCaseId === (editingTestCase.test_case_id || "")) {
        closeTestCaseEditor();
        return;
    }

    try {
        const response = await fetch(`/api/teams/${encodeURIComponent(editingTestCase.team_id || selectedTeamId)}/tasks/${encodeURIComponent(editingTestCase.task_id)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ task_description: taskDescription, test_case_id: testCaseId }),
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
function initReportTeamFilterOutsideClick() {
    document.addEventListener("click", (event) => {
        const filter = document.getElementById("reportTeamFilter");
        if (filter.open && !filter.contains(event.target)) filter.open = false;
    });
}

async function loadReports() {
    try {
        const response = await fetch("/api/reports");
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || "Unable to load reports");
        renderReports(data.reports || []);
    } catch (error) {
        console.error("Failed to load reports:", error);
        reportsList.innerHTML = '<p class="empty-hint">Unable to load reports</p>';
    }
}

function getReportTeams() {
    const options = new Map(teams.map((team) => [team.team_id, team.name]));
    reportRecords.forEach((report) => {
        if (!options.has(report.team_id)) options.set(report.team_id, `Unknown team (${report.team_id})`);
    });
    return options;
}

function renderReportTeamFilter() {
    const container = document.getElementById("reportTeamOptions");
    container.innerHTML = [...getReportTeams()].map(([id, name]) =>
        `<label><input type="checkbox" data-team-id="${escapeAttr(id)}"${selectedReportTeamIds === null || selectedReportTeamIds.has(id) ? " checked" : ""} /> ${escapeHtml(name)}</label>`
    ).join("");
    container.querySelectorAll("input").forEach((input) => {
        input.addEventListener("change", () => {
            if (selectedReportTeamIds === null) selectedReportTeamIds = new Set(getReportTeams().keys());
            if (input.checked) selectedReportTeamIds.add(input.dataset.teamId);
            else selectedReportTeamIds.delete(input.dataset.teamId);
            renderReports();
        });
    });
}

function selectAllReportTeams(checked) {
    selectedReportTeamIds = checked ? null : new Set();
    renderReportTeamFilter();
    renderReports();
}

function reportExecutionLabel(report) {
    switch (report.execution_type) {
        case "full_ai": return "Full AI";
        case "cost_saving": return "Cost saving";
        case "cost_saving_ai": return "Cost saving + AI";
        default: return "Unknown";
    }
}

function renderReports(reports) {
    if (reports !== undefined) {
        reportRecords = reports;
        renderReportTeamFilter();
    }
    const availableTeams = getReportTeams();
    const selectedCount = selectedReportTeamIds === null ? availableTeams.size
        : [...availableTeams.keys()].filter((id) => selectedReportTeamIds.has(id)).length;
    const allSelected = selectedReportTeamIds === null || (availableTeams.size > 0 && selectedCount === availableTeams.size);
    document.getElementById("reportTeamFilterSummary").textContent = allSelected ? "All teams" : `${selectedCount} selected`;
    const allCheckbox = document.getElementById("reportAllTeams");
    allCheckbox.checked = allSelected;
    allCheckbox.indeterminate = !allSelected && selectedCount > 0;
    const visibleReports = selectedReportTeamIds === null ? reportRecords
        : reportRecords.filter((report) => selectedReportTeamIds.has(report.team_id));
    if (!visibleReports.length) {
        reportsList.innerHTML = reportRecords.length
            ? '<p class="empty-hint">No reports for the selected teams.</p>'
            : '<p class="empty-hint">No reports yet. Run a test case to create one.</p>';
        return;
    }
    reportsList.innerHTML = visibleReports.map((report) => {
        const team = teams.find((item) => item.team_id === report.team_id);
        return `<article class="report-row">
            <button type="button" class="report-open" data-report-id="${escapeAttr(report.report_id)}" aria-label="Open report for ${escapeAttr(report.task_description)}">
                <div class="report-case"><strong title="${escapeAttr(report.task_description)}"><span class="report-test-case-id" title="Test Case ID: ${escapeAttr(report.test_case_id || "—")}">${escapeHtml(report.test_case_id || "—")}</span> ${escapeHtml(report.task_description)}</strong><span class="report-execution-badge">${reportExecutionLabel(report)}</span></div>
                <span>${escapeHtml(team?.name || "Unknown team")}</span>
                <span class="status-badge ${report.status === "success" ? "success" : "failed"}">${escapeHtml(report.status.charAt(0).toUpperCase() + report.status.slice(1))}</span>
                <span>${report.total_steps}</span><span>$${Number(report.total_cost_usd || 0).toFixed(6)}</span>
                <span>${Number(report.duration_seconds || 0).toFixed(1)}s</span><time>${formatDate(report.created_at)}</time>
            </button>
            <button type="button" class="btn-small btn-delete report-delete" data-report-id="${escapeAttr(report.report_id)}" aria-label="Delete report">Delete</button>
        </article>`;
    }).join("");
    reportsList.querySelectorAll(".report-open").forEach((element) => {
        element.addEventListener("click", () => openReport(element.dataset.reportId));
    });
    reportsList.querySelectorAll(".report-delete").forEach((element) => {
        const report = visibleReports.find((item) => item.report_id === element.dataset.reportId);
        element.addEventListener("click", () => deleteReport(report));
    });
}

function deleteReport(report) {
    deletingReport = report;
    document.getElementById("deleteReportDescription").textContent = report.task_description;
    document.getElementById("reportDeleteDialog").hidden = false;
    document.getElementById("confirmReportDeleteButton").focus();
}

function closeReportDeleteDialog() {
    deletingReport = null;
    document.getElementById("reportDeleteDialog").hidden = true;
}

async function confirmReportDelete() {
    if (!deletingReport) return;
    const report = deletingReport;
    const confirmButton = document.getElementById("confirmReportDeleteButton");
    confirmButton.disabled = true;
    try {
        const response = await fetch(`/api/reports/${encodeURIComponent(report.report_id)}`, { method: "DELETE" });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || "Unable to delete report");
        closeReportDeleteDialog();
        await loadReports();
    } catch (error) {
        alert(error.message);
    } finally {
        confirmButton.disabled = false;
    }
}

async function openReport(reportId) {
    const detail = document.getElementById("reportDetail");
    const logContainer = document.getElementById("reportLogContainer");
    const generation = ++reportDetailGeneration;
    document.getElementById("reportDetailTitle").textContent = "Loading execution log...";
    document.getElementById("reportDetailMeta").textContent = "";
    document.getElementById("reportDetailMessage").textContent = "";
    logContainer.innerHTML = '<p class="empty-hint">Loading...</p>';
    logContainer.scrollTop = 0;
    if (!detail.open) detail.showModal();

    try {
        const response = await fetch(`/api/reports/${encodeURIComponent(reportId)}`);
        const data = await response.json();
        if (generation !== reportDetailGeneration || !detail.open) return;
        if (!response.ok) throw new Error(data.detail || "Unable to load report");
        const report = data.report;
        const team = teams.find((item) => item.team_id === report.team_id);
        document.getElementById("reportDetailTitle").textContent = report.task_description;
        document.getElementById("reportDetailMeta").textContent = `Test Case ID: ${report.test_case_id || "—"} · ${team?.name || "Unknown team"} · ${report.worker_id || "Local controller"} · ${report.status} · ${reportExecutionLabel(report)} · ${formatDate(report.created_at)} · ${report.mode}`;
        document.getElementById("reportDetailMessage").textContent = report.message || "No completion message was recorded.";
        renderReportLogs(report.logs || [], report);
    } catch (error) {
        if (generation !== reportDetailGeneration || !detail.open) return;
        document.getElementById("reportDetailTitle").textContent = "Unable to load execution log";
        logContainer.innerHTML = '<p class="empty-hint">Please refresh and try again.</p>';
        console.error("Failed to load report:", error);
    }
}

function closeReportDetail() {
    reportDetailGeneration++;
    const detail = document.getElementById("reportDetail");
    if (detail?.open) detail.close();
}

function parseNumberedCase(text) {
    const matches = [...String(text || "").matchAll(/^\s*(\d+)[.)]\s*(\S[^\r\n]*)/gm)];
    return new Map(matches.map((match, index) => [Number(match[1]),
        String(text).slice(match.index + match[0].indexOf(match[2]), matches[index + 1]?.index ?? String(text).length).trim()]));
}

function renderReportLogs(logs, report = {}) {
    const logContainer = document.getElementById("reportLogContainer");
    logContainer.innerHTML = "";
    if (!logs.length) {
        logContainer.innerHTML = '<p class="empty-hint">This older report does not have a stored execution log.</p>';
        return;
    }
    const optimizedLog = logs.find(log => String(log.message || "").includes("Optimised test case:\n"));
    const unchanged = logs.some(log => String(log.message || "").includes("no changes needed, using original"));
    const optimizedText = optimizedLog?.message.split("Optimised test case:\n")[1] || (unchanged ? report.task_description : "") || "";
    const steps = parseNumberedCase(optimizedText);
    const originals = parseNumberedCase(report.task_description);
    if (!originals.size && report.task_description) originals.set(1, report.task_description.trim());
    const legacyStep = index => ({
        step_index: index,
        step_description: steps.get(index) || "",
        original_step_indices: [...originals].filter(([, text]) => text === steps.get(index)).map(([source]) => source),
    });
    const stepAnchors = new Map();
    let pendingAnchors = [];
    let pendingRound = null;
    let scanningReplay = false;
    logs.forEach((log, position) => {
        const message = String(log.message || "");
        if (log.status === "replaying" || message === "Status: replaying" || message === "📡 Replaying cached actions...") {
            scanningReplay = true;
            pendingAnchors = [];
        }
        if (log.status === "analyzing_testcase" || /Cache replay failed|Sending test case to AI for analysis/.test(message)) {
            scanningReplay = false;
            pendingAnchors = [];
        }
        if (scanningReplay || log.phase === "replay_verification") return;
        const sending = /Sending screenshot to AI for analysis \(round (\d+)\)/i.exec(message);
        if (sending) {
            pendingAnchors = [position];
            pendingRound = Number(sending[1]);
        } else if (log.image_url) {
            if (!Number.isSafeInteger(log.iteration) || pendingRound !== log.iteration) pendingAnchors = [];
            pendingAnchors.push(position);
            pendingRound = log.iteration;
        }
        const declared = /\bCURRENT_STEP\s*(?:\*\*)?\s*:\s*(\d+)/i.exec(message);
        const action = /^(?:✅ |❌ )?Step (\d+)(?::| Succeeded:| Failed:)/.exec(message);
        const index = declared ? Number(declared[1]) : action && !message.includes("[Replay]") && steps.has(Number(action[1])) ? Number(action[1]) : null;
        const progress = log.type === "test_step" ? log : index ? legacyStep(index) : null;
        if (progress && Number.isSafeInteger(progress.step_index) && progress.step_index > 0) {
            for (const anchor of pendingAnchors) stepAnchors.set(anchor, progress);
            pendingAnchors = [];
        }
    });
    let legacyReplay = false;
    logs.forEach((log, position) => {
        const rawMessage = String(log.message || "");
        if (log.status === "replaying" || rawMessage === "Status: replaying" || rawMessage === "📡 Replaying cached actions...") legacyReplay = true;
        if (log.status === "analyzing_testcase" || /Cache replay failed|Sending test case to AI for analysis/.test(rawMessage)) legacyReplay = false;
        if (log.type === "test_step") {
            beginConversationStep(log, logContainer);
            return;
        }
        const roundStep = stepAnchors.get(position);
        if (roundStep && !legacyReplay) beginConversationStep(roundStep, logContainer);
        const declaredStep = /\bCURRENT_STEP\s*(?:\*\*)?\s*:\s*(\d+)/i.exec(log.message || "");
        const legacyAction = /^(?:✅ |❌ )?Step (\d+)(?::| Succeeded:| Failed:)/.exec(log.message || "");
        const index = declaredStep ? Number(declaredStep[1]) : legacyAction && !legacyReplay && !rawMessage.includes("[Replay]") && steps.has(Number(legacyAction[1])) ? Number(legacyAction[1]) : null;
        if (index && Number(logContainer.lastElementChild?.dataset.stepIndex) !== index) {
            beginConversationStep(legacyStep(index), logContainer);
        }
        const image = createImageLog(log);
        if (image) {
            if (!legacyReplay && conversationContentContainer(logContainer) === logContainer && steps.has(1)) beginConversationStep(legacyStep(1), logContainer);
            conversationContentContainer(logContainer).appendChild(image);
            return;
        }
        let message = log.message || "";
        if (message.startsWith("AI: ")) message = message.slice(4);
        if (message.startsWith("Reasoning: ")) message = `💭 AI thinking: ${message.slice(11)}`;
        message = message.replace(/^Step (\d+) Succeeded: /, "✅ Step $1: ")
            .replace(/^Step (\d+) Failed: /, "❌ Step $1: ");
        const level = log.level === "reasoning" || rawMessage.startsWith("AI: ") ? "ai" : log.level || "info";
        addActivity(message, level, "", logContainer, false, log.timestamp || "");
    });
}

// ════════════════════════ Utility Functions ════════════════════════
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
    currentMode = document.getElementById("modelSelect").value;
    initModelManager();
    initModelPicker();
    initializeIdentity();
    loadTeams();
    loadReports();
    initLogResizer();
    initUsageResizer();
    initManualRemoteControl();
    initTeamNameEditorOutsideClick();
    initReportTeamFilterOutsideClick();
    navigateTo(location.hash.replace("#", "") || "teams");
    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && !expandedMachinePanel.hidden) {
            setMachinePanelExpanded(false);
        }
    });
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) stopRemoteMedia();
        else if (!document.getElementById("agentView").hidden) startStream();
    });

    // Ctrl+Enter shortcut
    taskInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
            e.preventDefault();
            startTask();
        }
    });
});

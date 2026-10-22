let availableModels = [];
let modelsLoaded = false;
let modelMutationPending = false;
let modelLoadGeneration = 0;
let editingModelId = null;
let modelPickerInitialized = false;

function renderModelPicker() {
    if (!modelPickerInitialized) return;
    const select = document.getElementById("modelSelect");
    document.getElementById("modelPickerLabel").textContent = select.selectedOptions[0]?.text || "Select model";
    const menu = document.getElementById("modelPickerMenu");
    menu.replaceChildren();
    for (const option of select.options) {
        const item = document.createElement("button");
        item.type = "button";
        item.className = "model-picker-option";
        item.textContent = option.text;
        item.setAttribute("role", "option");
        item.setAttribute("aria-selected", String(option.value === select.value));
        item.disabled = !option.value;
        if (option.value === "__custom__") item.classList.add("model-picker-custom");
        item.addEventListener("click", () => {
            select.value = option.value;
            setMode(option.value);
            renderModelPicker();
            closeModelPicker(option.value !== "__custom__");
        });
        menu.append(item);
    }
}

function closeModelPicker(restoreFocus = false) {
    if (!modelPickerInitialized) return;
    document.getElementById("modelPickerMenu").hidden = true;
    document.getElementById("modelPickerButton").setAttribute("aria-expanded", "false");
    if (restoreFocus) document.getElementById("modelPickerButton").focus();
}

function initModelPicker() {
    const select = document.getElementById("modelSelect");
    const wrapper = document.createElement("div");
    wrapper.className = "model-picker";
    const button = document.createElement("button");
    button.id = "modelPickerButton";
    button.type = "button";
    button.className = "model-picker-button";
    button.setAttribute("aria-haspopup", "listbox");
    button.setAttribute("aria-expanded", "false");
    button.setAttribute("aria-controls", "modelPickerMenu");
    const label = document.createElement("span");
    label.id = "modelPickerLabel";
    button.append(label);
    const menu = document.createElement("div");
    menu.id = "modelPickerMenu";
    menu.className = "model-picker-menu";
    menu.setAttribute("role", "listbox");
    menu.setAttribute("aria-label", "Model");
    menu.hidden = true;
    wrapper.append(button);
    select.parentElement.append(wrapper);
    document.body.append(menu);
    select.hidden = true;
    if (select.labels[0]) select.labels[0].htmlFor = button.id;
    modelPickerInitialized = true;
    const open = (last = false) => {
        renderModelPicker();
        const bounds = button.getBoundingClientRect();
        const width = Math.min(Math.max(bounds.width, 260), window.innerWidth - 24);
        menu.style.width = `${width}px`;
        menu.style.left = `${Math.max(12, Math.min(bounds.left, window.innerWidth - width - 12))}px`;
        const below = window.innerHeight - bounds.bottom - 12;
        const above = bounds.top - 12;
        const upwards = below < 200 && above > below;
        menu.style.top = upwards ? "auto" : `${bounds.bottom + 6}px`;
        menu.style.bottom = upwards ? `${window.innerHeight - bounds.top + 6}px` : "auto";
        menu.style.maxHeight = `${Math.max(80, Math.min(320, (upwards ? above : below) - 6))}px`;
        menu.hidden = false;
        button.setAttribute("aria-expanded", "true");
        const options = [...menu.querySelectorAll("button:not(:disabled)")];
        (last ? options.at(-1) : menu.querySelector('[aria-selected="true"]') || options[0])?.focus();
    };
    button.addEventListener("click", () => menu.hidden ? open() : closeModelPicker());
    button.addEventListener("keydown", event => {
        if (["ArrowDown", "ArrowUp"].includes(event.key)) {
            event.preventDefault();
            open(event.key === "ArrowUp");
        }
    });
    menu.addEventListener("keydown", event => {
        const options = [...menu.querySelectorAll("button:not(:disabled)")];
        const index = options.indexOf(document.activeElement);
        if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
            event.preventDefault();
            const next = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1
                : (index + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length;
            options[next]?.focus();
        } else if (event.key === "Escape") {
            event.preventDefault();
            closeModelPicker(true);
        } else if (event.key === "Tab") {
            closeModelPicker(true);
        } else if (event.key.length === 1 && event.key !== " ") {
            options.find(option => option.textContent.toLowerCase().startsWith(event.key.toLowerCase()))?.focus();
        }
    });
    document.addEventListener("pointerdown", event => {
        if (!wrapper.contains(event.target) && !menu.contains(event.target)) closeModelPicker();
    });
    window.addEventListener("resize", () => closeModelPicker());
    document.addEventListener("scroll", event => {
        if (!menu.contains(event.target)) closeModelPicker();
    }, true);
    new MutationObserver(renderModelPicker).observe(select, { childList: true, subtree: true });
    renderModelPicker();
}

function selectModelForEditing(model) {
    if (modelMutationPending || model.builtin) return;
    editingModelId = model.id;
    const form = document.getElementById("customModelForm");
    form.reset();
    for (const [name, value] of Object.entries(model)) {
        const field = form.elements.namedItem(name);
        if (field && name !== "api_key") field.value = value;
    }
    document.getElementById("customModelKey").value = "";
    hideModelKey();
    updateModelFields();
    document.getElementById("addCustomModel").textContent = "Save changes";
    document.getElementById("modelEditorTitle").textContent = model.name;
    document.querySelector(".model-pricing").open = true;
    modelStatus("");
    renderExistingModels();
    document.getElementById("modelManager").scrollTop = 0;
}

function resetModelEditor() {
    editingModelId = null;
    document.getElementById("customModelForm").reset();
    hideModelKey();
    updateModelFields();
    document.getElementById("addCustomModel").textContent = "Add model";
    document.getElementById("modelEditorTitle").textContent = "New model";
    document.querySelector(".model-pricing").open = false;
    renderExistingModels();
}

async function modelRequest(url, options = {}) {
    const response = await fetch(url, { cache: "no-store", ...options });
    const body = await response.json();
    if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "Model request failed");
    return body;
}

function modelStatus(message, isError = false) {
    const status = document.getElementById("modelManagerStatus");
    status.textContent = message;
    status.classList.toggle("is-error", isError);
}

function renderModelSelect(preferred = currentMode) {
    const select = document.getElementById("modelSelect");
    select.replaceChildren();
    for (const model of availableModels) select.add(new Option(model.name, model.id));
    if (!availableModels.length) select.add(new Option("No models available", ""));
    select.add(new Option("Custom Model", "__custom__"));
    currentMode = availableModels.some(model => model.id === preferred) ? preferred : (availableModels[0]?.id || "");
    select.value = currentMode;
    renderModelPicker();
}

function renderExistingModels() {
    const list = document.getElementById("existingModelsList");
    list.replaceChildren();
    for (const model of availableModels) {
        const row = document.createElement("li");
        row.classList.toggle("is-selected", model.id === editingModelId);
        const description = document.createElement("button");
        description.type = "button";
        description.className = "model-edit-select";
        description.disabled = model.builtin || modelMutationPending;
        description.setAttribute("aria-pressed", String(model.id === editingModelId));
        description.setAttribute("aria-label", `Edit ${model.name}`);
        description.addEventListener("click", () => selectModelForEditing(model));
        const name = document.createElement("strong");
        name.textContent = model.name;
        const detail = document.createElement("small");
        detail.textContent = model.builtin ? "Built-in / environment configuration" : `${model.model} / ${model.provider === "azure" ? "Azure OpenAI" : "OpenAI compatible"}`;
        description.append(name, detail);
        const actions = document.createElement("div");
        actions.className = "model-row-actions";
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "btn-small btn-delete";
        remove.textContent = "Delete";
        remove.setAttribute("aria-label", `Delete ${model.name}`);
        remove.disabled = modelMutationPending;
        remove.addEventListener("click", () => {
            const confirm = document.createElement("button");
            confirm.type = "button";
            confirm.className = "btn-small btn-delete";
            confirm.textContent = "Confirm delete";
            confirm.addEventListener("click", () => deleteRegisteredModel(model));
            const cancel = document.createElement("button");
            cancel.type = "button";
            cancel.className = "btn-small";
            cancel.textContent = "Cancel";
            cancel.addEventListener("click", () => actions.replaceChildren(remove));
            actions.replaceChildren(confirm, cancel);
            confirm.focus();
        });
        actions.append(remove);
        row.append(description, actions);
        list.append(row);
    }
    if (!availableModels.length) {
        const empty = document.createElement("li");
        empty.textContent = modelsLoaded ? "No models available" : "Models not loaded";
        list.append(empty);
    }
}

async function loadModels() {
    const generation = ++modelLoadGeneration;
    try {
        const body = await modelRequest("/api/models");
        if (generation !== modelLoadGeneration) return;
        availableModels = [
            ...body.models.filter(model => !model.builtin).reverse(),
            ...body.models.filter(model => model.builtin),
        ];
        modelsLoaded = true;
        renderModelSelect();
        renderExistingModels();
        if (editingModelId && !availableModels.some(model => model.id === editingModelId)) resetModelEditor();
    } catch {
        if (generation !== modelLoadGeneration) return;
        modelStatus("Unable to load models. Try Refresh.", true);
        if (!modelsLoaded) {
            document.getElementById("modelSelect").options[0].text = "Models unavailable";
        }
    }
}

function hideModelKey() {
    document.getElementById("customModelKey").type = "password";
    document.getElementById("revealModelKey").setAttribute("aria-pressed", "false");
}

function openModelManager() {
    resetModelEditor();
    hideModelKey();
    modelStatus("");
    document.getElementById("modelManager").showModal();
    document.getElementById("modelManager").scrollTop = 0;
    renderExistingModels();
    loadModels();
}

function setModelMutationPending(pending) {
    modelMutationPending = pending;
    document.getElementById("addCustomModel").disabled = pending;
    document.getElementById("refreshModels").disabled = pending;
    document.getElementById("newCustomModel").disabled = pending;
    renderExistingModels();
}

async function saveCustomModel(event) {
    event.preventDefault();
    if (modelMutationPending) return;
    hideModelKey();
    const form = document.getElementById("customModelForm");
    const payload = Object.fromEntries(new FormData(form));
    for (const key of Object.keys(payload)) {
        if (key.startsWith("cost_")) payload[key] = Number(payload[key]);
    }
    payload.reasoning_effort = form.elements.reasoning_effort.value || "medium";
    const modelId = editingModelId;
    if (!modelId) {
        payload.provider = "openai";
        payload.api_version = "";
    }
    setModelMutationPending(true);
    modelStatus(modelId ? "Saving changes..." : "Adding model...");
    try {
        const body = await modelRequest(modelId ? `/api/models/${encodeURIComponent(modelId)}` : "/api/models", {
            method: modelId ? "PATCH" : "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
        });
        ++modelLoadGeneration;
        const existingIndex = availableModels.findIndex(model => model.id === body.model.id);
        if (existingIndex === -1) availableModels.unshift(body.model);
        else availableModels[existingIndex] = body.model;
        modelsLoaded = true;
        renderModelSelect(body.model.id);
        modelMutationPending = false;
        selectModelForEditing(body.model);
        modelStatus(`${modelId ? "Saved" : "Added"} ${body.model.name}.`);
    } catch (error) {
        modelStatus(error.message || "Unable to add model", true);
    } finally {
        payload.api_key = "";
        document.getElementById("customModelKey").value = "";
        hideModelKey();
        setModelMutationPending(false);
    }
}

async function deleteRegisteredModel(model) {
    if (modelMutationPending) return;
    setModelMutationPending(true);
    try {
        await modelRequest(`/api/models/${encodeURIComponent(model.id)}`, { method: "DELETE" });
        ++modelLoadGeneration;
        availableModels = availableModels.filter(item => item.id !== model.id);
        if (editingModelId === model.id) resetModelEditor();
        renderModelSelect();
        modelStatus(`Deleted ${model.name}.`);
    } catch (error) {
        modelStatus(error.message || "Unable to delete model", true);
    } finally {
        setModelMutationPending(false);
    }
}

function updateModelFields() {
    const fields = document.getElementById("customModelForm").elements;
    fields.reasoning_effort.disabled = fields.protocol.value === "cua";
    const key = document.getElementById("customModelKey");
    key.required = !editingModelId;
    key.placeholder = editingModelId ? "Leave blank to keep saved Key" : "";
}

function initModelManager() {
    const dialog = document.getElementById("modelManager");
    const form = document.getElementById("customModelForm");
    const reveal = document.getElementById("revealModelKey");
    const show = () => {
        if (!dialog.open) return;
        document.getElementById("customModelKey").type = "text";
        reveal.setAttribute("aria-pressed", "true");
    };
    reveal.addEventListener("pointerdown", event => {
        if (event.button !== 0) return;
        event.preventDefault();
        reveal.focus();
        reveal.setPointerCapture(event.pointerId);
        show();
    });
    reveal.addEventListener("pointermove", event => {
        const bounds = reveal.getBoundingClientRect();
        if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) hideModelKey();
    });
    for (const type of ["pointerup", "pointercancel", "pointerleave", "lostpointercapture", "blur"]) reveal.addEventListener(type, hideModelKey);
    reveal.addEventListener("contextmenu", event => event.preventDefault());
    reveal.addEventListener("keydown", event => {
        if (event.key === " " || event.key === "Enter") {
            event.preventDefault();
            if (!event.repeat) show();
        }
    });
    reveal.addEventListener("keyup", hideModelKey);
    window.addEventListener("blur", hideModelKey);
    document.addEventListener("visibilitychange", hideModelKey);
    dialog.addEventListener("cancel", hideModelKey);
    dialog.addEventListener("close", () => {
        hideModelKey();
        resetModelEditor();
        document.getElementById(modelPickerInitialized ? "modelPickerButton" : "modelSelect").focus();
    });
    document.getElementById("closeModelManager").addEventListener("click", () => dialog.close());
    document.getElementById("refreshModels").addEventListener("click", () => {
        modelStatus("");
        loadModels();
    });
    form.addEventListener("submit", saveCustomModel);
    document.getElementById("newCustomModel").addEventListener("click", () => {
        resetModelEditor();
        modelStatus("");
        form.elements.name.focus();
    });
    form.elements.protocol.addEventListener("change", updateModelFields);
    loadModels();
}
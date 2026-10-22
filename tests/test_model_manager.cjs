const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

function harness() {
    const nodes = new Map();
    const makeNode = () => ({
        listeners: {}, attributes: {}, children: [], value: '', type: 'password', open: true,
        classList: { toggle() {} },
        addEventListener(type, callback) { this.listeners[type] = callback; },
        setAttribute(name, value) { this.attributes[name] = value; },
        setPointerCapture() {}, focus() {},
        getBoundingClientRect() { return { left: 0, top: 0, right: 40, bottom: 40 }; },
        replaceChildren(...children) { this.children = children; },
        append(...children) { this.children.push(...children); },
        add(option) { this.children.push(option); },
    });
    const get = id => {
        if (!nodes.has(id)) nodes.set(id, makeNode());
        return nodes.get(id);
    };
    get('customModelForm').elements = Object.fromEntries(
        ['name', 'model', 'protocol', 'endpoint', 'reasoning_effort', 'cost_input_per_m', 'cost_output_per_m', 'cost_cached_input_per_m', 'cost_cache_write_per_m'].map(name => [name, makeNode()])
    );
    get('customModelForm').elements.namedItem = name => get('customModelForm').elements[name];
    get('customModelForm').reset = () => { get('customModelKey').value = ''; };
    const window = makeNode();
    const document = Object.assign(makeNode(), { getElementById: get, createElement: makeNode, querySelector: get });
    const context = vm.createContext({
        document, window, console,
        Option: function(text, value) { this.text = text; this.value = value; },
        FormData: class {
            *[Symbol.iterator]() {
                yield ['name', 'Test model'];
                yield ['api_key', 'temporary-key'];
            }
        },
        fetch: async () => ({ ok: true, json: async () => ({ models: [] }) }),
    });
    vm.runInContext('let currentMode = "";', context);
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../frontend/js/model-manager.js'), 'utf8'), context);
    const run = code => vm.runInContext(code, context);
    run('initModelManager()');
    const fire = (node, type, values = {}) => node.listeners[type]({ preventDefault() {}, ...values });
    return { get, run, fire, window, document };
}

test('Key requires continuous pointer or keyboard press and always remasks', () => {
    const { get, fire, window, document } = harness();
    const eye = get('revealModelKey');
    const key = get('customModelKey');
    assert.equal(key.type, 'password');
    for (const event of ['pointerup', 'pointercancel', 'pointerleave', 'lostpointercapture', 'blur']) {
        fire(eye, 'pointerdown', { button: 0, pointerId: 1 });
        assert.equal(key.type, 'text');
        fire(eye, event);
        assert.equal(key.type, 'password');
        assert.equal(eye.attributes['aria-pressed'], 'false');
    }
    fire(eye, 'pointerdown', { button: 2 });
    assert.equal(key.type, 'password');
    for (const pressedKey of [' ', 'Enter']) {
        fire(eye, 'keydown', { key: pressedKey });
        assert.equal(key.type, 'text');
        fire(eye, 'keyup', { key: pressedKey });
        assert.equal(key.type, 'password');
    }
    for (const [target, event] of [[window, 'blur'], [document, 'visibilitychange'], [get('modelManager'), 'cancel']]) {
        fire(eye, 'pointerdown', { button: 0, pointerId: 1 });
        fire(target, event);
        assert.equal(key.type, 'password');
    }
    fire(eye, 'pointerdown', { button: 0, pointerId: 1 });
    fire(eye, 'pointermove', { clientX: 80, clientY: 20 });
    assert.equal(key.type, 'password');
    key.value = 'temporary-key';
    fire(get('modelManager'), 'close');
    assert.equal(key.type, 'password');
    assert.equal(key.value, '');
});

test('model selector preserves selection, falls back after deletion, and handles empty lists', () => {
    const { get, run } = harness();
    run('availableModels = [{id: "first", name: "First"}, {id: "second", name: "Second"}]; renderModelSelect("second");');
    assert.equal(get('modelSelect').value, 'second');
    run('availableModels = availableModels.filter(model => model.id !== "second"); renderModelSelect();');
    assert.equal(get('modelSelect').value, 'first');
    run('availableModels = []; renderModelSelect();');
    assert.equal(get('modelSelect').value, '');
    assert.equal(get('modelSelect').children.at(-1).text, 'Custom Model');
});

test('newest custom models appear first after loading without reordering built-ins or losing selection', async () => {
    const { get, run } = harness();
    await run('loadModels()');
    run(`currentMode = 'old'; modelRequest = async () => ({models:[
        {id:'builtin-a',name:'Built-in A',builtin:true},
        {id:'builtin-b',name:'Built-in B',builtin:true},
        {id:'old',name:'Old',builtin:false},
        {id:'new',name:'New',builtin:false}
    ]})`);
    await run('loadModels()');
    assert.deepEqual(get('modelSelect').children.map(option => option.value),
        ['new', 'old', 'builtin-a', 'builtin-b', '__custom__']);
    assert.deepEqual(get('existingModelsList').children.map(row => row.children[0].children[0].textContent),
        ['New', 'Old', 'Built-in A', 'Built-in B']);
    assert.equal(get('modelSelect').value, 'old');
    await run('loadModels()');
    assert.equal(get('modelSelect').children[0].value, 'new');
});

test('adding prepends a model and editing keeps its existing position', async () => {
    const { get, run } = harness();
    await run('loadModels()');
    run(`availableModels = [{id:'old',name:'Old'},{id:'builtin',name:'Built-in',builtin:true}];
        modelRequest = async () => ({model:{id:'new',name:'New'}});`);
    await run('saveCustomModel({preventDefault() {}})');
    assert.deepEqual(get('modelSelect').children.map(option => option.value),
        ['new', 'old', 'builtin', '__custom__']);
    assert.equal(get('modelSelect').value, 'new');
    run(`selectModelForEditing(availableModels[1]);
        modelRequest = async () => ({model:{id:'old',name:'Renamed'}});`);
    await run('saveCustomModel({preventDefault() {}})');
    assert.deepEqual(get('modelSelect').children.map(option => option.value),
        ['new', 'old', 'builtin', '__custom__']);
    assert.equal(get('modelSelect').children[1].text, 'Renamed');
});

test('successful add recovers a failed initial load and clears the Key on failure too', async () => {
    const { get, run } = harness();
    await run('loadModels()');
    run('modelsLoaded = false; modelRequest = async () => ({ model: { id: "custom-test", name: "Test model" } });');
    await run('saveCustomModel({ preventDefault() {} })');
    assert.equal(run('modelsLoaded'), true);
    assert.equal(get('modelSelect').value, 'custom-test');
    assert.equal(get('customModelKey').value, '');
    get('customModelKey').value = 'temporary-key';
    run('modelRequest = async () => { throw new Error("Request failed"); };');
    await run('saveCustomModel({ preventDefault() {} })');
    assert.equal(get('customModelKey').value, '');
    assert.equal(get('customModelKey').type, 'password');
    assert.equal(get('addCustomModel').disabled, false);
    assert.equal(get('modelManagerStatus').textContent, 'Request failed');
});

test('selecting a saved model fills parameters and saves the same model ID', async () => {
    const { get, run } = harness();
    await run('loadModels()');
    run('availableModels = [{ id: "custom-edit", name: "Original", model: "deployment", provider: "azure", protocol: "gpt", endpoint: "https://example.com", api_version: "version", reasoning_effort: "high", cost_output_per_m: 12 }]; selectModelForEditing(availableModels[0]);');
    const fields = get('customModelForm').elements;
    assert.equal(fields.name.value, 'Original');
    assert.equal(fields.endpoint.value, 'https://example.com');
    assert.equal(fields.cost_output_per_m.value, 12);
    assert.equal(get('customModelKey').value, '');
    assert.equal(get('customModelKey').required, false);
    assert.equal(get('addCustomModel').textContent, 'Save changes');
    run('modelRequest = async (url, options) => { globalThis.savedRequest = { url, options }; return { model: { ...availableModels[0], name: "Updated" } }; };');
    await run('saveCustomModel({ preventDefault() {} })');
    assert.equal(run('savedRequest.url'), '/api/models/custom-edit');
    assert.equal(run('savedRequest.options.method'), 'PATCH');
    assert.equal('provider' in JSON.parse(run('savedRequest.options.body')), false);
    assert.equal('api_version' in JSON.parse(run('savedRequest.options.body')), false);
    assert.equal(run('availableModels.length'), 1);
    assert.equal(fields.name.value, 'Updated');
    assert.equal(run('editingModelId'), 'custom-edit');
    run('resetModelEditor()');
    assert.equal(run('editingModelId'), null);
    assert.equal(get('customModelKey').required, true);
    assert.equal(get('addCustomModel').textContent, 'Add model');
});

test('new models use compatible v1 without Service or API Version controls', async () => {
    const { get, run } = harness();
    await run('loadModels()');
    assert.equal(get('customModelForm').elements.provider, undefined);
    assert.equal(get('customModelForm').elements.api_version, undefined);
    run('modelRequest = async (url, options) => { globalThis.savedRequest = {url, options}; return { model: {id: "custom-new", name: "New", provider: "openai", api_version: ""} }; };');
    await run('saveCustomModel({ preventDefault() {} })');
    const payload = JSON.parse(run('savedRequest.options.body'));
    assert.equal(payload.provider, 'openai');
    assert.equal(payload.api_version, '');
    assert.equal(run('savedRequest.options.method'), 'POST');
});
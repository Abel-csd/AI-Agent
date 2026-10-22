const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../frontend/js/app.js'), 'utf8');

function harness() {
    const nodes = new Map();
    function element() {
        return {
            textContent: '', innerHTML: '', childNodes: [], className: '',
            replaceChildren(...children) { this.childNodes = children; },
        };
    }
    function node(id) {
        if (!nodes.has(id)) nodes.set(id, element());
        return nodes.get(id);
    }
    const context = vm.createContext({
        console,
        document: {
            querySelector: (selector) => node(selector.replace(/^#/, '')),
            getElementById: node, createElement: element, addEventListener() {},
        },
    });
    vm.runInContext(source, context);
    const run = (code) => vm.runInContext(code, context);
    run(`selectedWorkerId = 'a'; followConversation = () => {};
        resetConversationRenderQueue = stopConversationIdleIndicator = () => {};`);
    return { run, node };
}

test('usage update shows cumulative input, output, and total tokens with the price', () => {
    const h = harness();
    h.run(`handleServerMessage({type:'usage_update', data:{
        worker_id:'a', current_cost_usd:0.123456, input_tokens:12345, output_tokens:678, cached_input_tokens:10000
    }})`);
    assert.equal(h.node('currentCostValue').textContent, '$0.123456');
    assert.match(h.node('currentTokenUsage').textContent, /Input: 12,345/);
    assert.match(h.node('currentTokenUsage').textContent, /Output: 678/);
    assert.match(h.node('currentTokenUsage').textContent, /Cached \(in Input\): 10,000/);
    assert.match(h.node('currentTokenUsage').textContent, /Total: 13,023 tokens/);
});

test('background machine updates are isolated and survive switching machines', () => {
    const h = harness();
    h.run(`setCurrentCost(1, 'a', {input_tokens:10, output_tokens:2, cached_input_tokens:5});
        setCurrentCost(2, 'b', {input_tokens:30, output_tokens:4, cached_input_tokens:20});`);
    assert.equal(h.node('currentCostValue').textContent, '$1.000000');
    assert.match(h.node('currentTokenUsage').textContent, /Total: 12 tokens/);
    h.run(`saveSelectedWorkerView(); selectedWorkerId = 'b'; restoreSelectedWorkerView()`);
    assert.equal(h.node('currentCostValue').textContent, '$2.000000');
    assert.match(h.node('currentTokenUsage').textContent, /Total: 34 tokens/);
    assert.match(h.node('currentTokenUsage').textContent, /Cached \(in Input\): 20/);
    h.run(`saveSelectedWorkerView(); selectedWorkerId = 'a'; restoreSelectedWorkerView()`);
    assert.match(h.node('currentTokenUsage').textContent, /Total: 12 tokens/);
    assert.match(h.node('currentTokenUsage').textContent, /Cached \(in Input\): 5/);
});

test('reset, clear, and a fresh worker show zero tokens', () => {
    const h = harness();
    for (const action of ['resetUI()', 'clearLog()', "selectedWorkerId = 'new'; restoreSelectedWorkerView()"]) {
        h.run("setCurrentCost(5, selectedWorkerId, {input_tokens:900, output_tokens:100})");
        h.run(action);
        assert.equal(h.node('currentCostValue').textContent, '$0.000000');
        assert.match(h.node('currentTokenUsage').textContent, /Input: 0.*Cached \(in Input\): 0.*Output: 0.*Total: 0 tokens/);
    }
});

test('missing token counts are explicitly unavailable, not fabricated as zero', () => {
    const h = harness();
    h.run("setCurrentCost(1, 'a')");
    assert.equal(h.node('currentCostValue').textContent, '$1.000000');
    assert.equal(h.node('currentTokenUsage').textContent, 'Token usage unavailable');
    h.run("setCurrentCost(1, 'a', {input_tokens:10, output_tokens:2})");
    assert.match(h.node('currentTokenUsage').textContent, /Cached \(in Input\): unavailable/);
});

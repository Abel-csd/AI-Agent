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
        stopConversationIdleIndicator = () => {};`);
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

test('reset finishes active animation, clears streams, and invalidates idle callbacks', () => {
    const h = harness();
    h.run(`
        let finished = 0;
        const previousEpoch = conversationRenderEpoch;
        activeActivityStream = { finish() { finished += 1; } };
        liveAssistantMessages.set('a:1', {});
        liveThinkingBlocks.set('a:1', {});
        resetConversationActivity();
    `);
    assert.equal(h.run('finished'), 1);
    assert.equal(h.run('activeActivityStream'), null);
    assert.equal(h.run('liveAssistantMessages.size + liveThinkingBlocks.size'), 0);
    assert.equal(h.run('conversationRenderEpoch'), h.run('previousEpoch + 1'));
});

test('an idle callback scheduled before reset cannot update the cleared conversation', () => {
    const h = harness();
    h.run(`
        let pendingIdleCallback;
        globalThis.setTimeout = callback => { pendingIdleCallback = callback; return 1; };
        document.createElement = () => { throw new Error('Stale idle callback changed the DOM'); };
        activeWorkerIds.add('a');
        markConversationActivity('a');
        resetConversationActivity();
    `);
    assert.doesNotThrow(() => h.run('pendingIdleCallback()'));
    assert.equal(h.run('conversationIdleTimer'), null);
});

test('AI output and reasoning events use the current activity stream pipeline', () => {
    const h = harness();
    h.run(`
        const routed = [];
        markConversationActivity = () => {};
        appendLiveActivityDelta = (data, streams) => routed.push([
            'delta', data.worker_id, data.delta,
            streams === liveAssistantMessages ? 'assistant' : 'reasoning'
        ]);
        finalizeLiveActivityStream = (data, streams, label, messages) => routed.push([
            'final', data.worker_id, messages.join('|'),
            streams === liveAssistantMessages ? 'assistant' : 'reasoning'
        ]);
        handleServerMessage({ type: 'reasoning_delta', data: { worker_id: 'a', delta: 'Thinking' } });
        handleServerMessage({ type: 'reasoning', data: { worker_id: 'a', messages: ['Thought'] } });
        handleServerMessage({ type: 'assistant_output_delta', data: { worker_id: 'b', delta: 'Working' } });
        handleServerMessage({ type: 'assistant_output', data: { worker_id: 'b', text: 'Done' } });
    `);
    assert.equal(h.run('JSON.stringify(routed)'), JSON.stringify([
        ['delta', 'a', 'Thinking', 'reasoning'],
        ['final', 'a', 'Thought', 'reasoning'],
        ['delta', 'b', 'Working', 'assistant'],
        ['final', 'b', 'Done', 'assistant'],
    ]));
});

test('legacy screenshot events and step screenshots leave the live preview untouched', () => {
    const h = harness();
    h.run(`
        const stepCards = [];
        addStepCard = data => stepCards.push(data);
        addWorkerLog = () => {};
        handleServerMessage({ type: 'screenshot', data: { screenshot: 'legacy-image' } });
        handleServerMessage({ type: 'step', data: {
            worker_id: 'a', step_index: 2, total_steps: 3, success: true,
            action_type: 'click', reason: 'Open menu', screenshot: 'step-image'
        } });
    `);
    assert.equal(h.node('stepCounter').textContent, 'Step 2 / 3');
    assert.equal(h.run('stepCards.length'), 1);
    assert.equal(h.run('stepCards[0].screenshot'), 'step-image');
    assert.equal(h.node('machineScreenGrid').innerHTML, '');
});

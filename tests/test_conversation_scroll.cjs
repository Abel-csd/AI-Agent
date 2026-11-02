const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../frontend/js/app.js'), 'utf8');

function harness() {
    const nodes = new Map();
    const frames = [];
    const timers = new Map();
    let timerId = 0;
    let height = 1000;
    let top = 100;
    const matches = (node, selector) => selector.startsWith('#') ? node.id === selector.slice(1)
        : selector.startsWith('.') ? node.className.split(' ').includes(selector.slice(1))
            : node.tag === selector;
    function element(tag = 'div') {
        let text = '';
        const node = {
            tag, children: [], dataset: {}, className: '', parentElement: null, listeners: {},
            get textContent() { return text; },
            set textContent(value) { text = value; if (this.closest('#logContainer')) height += 80; },
            get lastElementChild() { return this.children.at(-1); },
            append(...children) { children.forEach(child => this.appendChild(child)); },
            appendChild(child) {
                if (child.parentElement) child.parentElement.children = child.parentElement.children.filter(item => item !== child);
                child.parentElement = this;
                this.children.push(child);
                if (this.closest('#logContainer')) height += 80;
            },
            querySelector(selector) {
                const [first, ...rest] = selector.split(' ');
                for (const child of this.children) {
                    if (matches(child, first)) {
                        const result = rest.length ? child.querySelector(rest.join(' ')) : child;
                        if (result) return result;
                    }
                    const nested = child.querySelector(selector);
                    if (nested) return nested;
                }
                return null;
            },
            querySelectorAll() { return []; },
            closest(selector) {
                return matches(this, selector) ? this : this.parentElement?.closest(selector) || null;
            },
            addEventListener(type, callback) { this.listeners[type] = callback; },
            setAttribute() {},
            remove() {
                if (this.parentElement) this.parentElement.children = this.parentElement.children.filter(child => child !== this);
            },
            replaceChildren(...children) { this.children = []; this.append(...children); },
        };
        node.classList = {
            contains: name => node.className.split(' ').includes(name),
            add: name => { node.className += ` ${name}`; },
            remove: name => { node.className = node.className.split(' ').filter(item => item !== name).join(' '); },
        };
        return node;
    }
    function getNode(id) {
        if (!nodes.has(id)) { const node = element(); node.id = id; nodes.set(id, node); }
        return nodes.get(id);
    }
    const log = getNode('logContainer');
    Object.defineProperties(log, {
        scrollHeight: { get: () => height },
        clientHeight: { value: 200 },
        scrollTop: { get: () => top, set: value => { top = Math.max(0, Math.min(value, height - 200)); } },
    });
    const context = vm.createContext({
        console, Promise, Date,
        document: {
            hidden: false, querySelector: selector => getNode(selector.slice(1)),
            getElementById: getNode, createElement: element, createTextNode: text => { const node = element(); node.textContent = text; return node; },
            addEventListener() {},
        },
        requestAnimationFrame: callback => frames.push(callback),
        setTimeout: callback => { const id = ++timerId; timers.set(id, callback); return id; },
        clearTimeout: id => timers.delete(id),
        CSS: { escape: value => value },
    });
    vm.runInContext(source, context);
    const run = code => vm.runInContext(code, context);
    run("selectedWorkerId = 'a'");
    return {
        run, log, frames, timers,
        atBottom() { top = height - 200; },
        isBottom() { return top === height - 200; },
    };
}

for (const bottom of [false, true]) {
    test(`ordinary messages ${bottom ? 'follow from the bottom' : 'preserve reading position'}`, () => {
        const h = harness();
        if (bottom) h.atBottom();
        h.run("addActivity('New message', 'info', 'a', logContainer, false)");
        assert.equal(bottom ? h.isBottom() : h.log.scrollTop === 100, true);
    });

    test(`native text and reasoning deltas ${bottom ? 'follow from the bottom' : 'preserve reading position'}`, () => {
        const h = harness();
        if (bottom) h.atBottom();
        for (const stream of ['liveAssistantMessages', 'liveThinkingBlocks']) {
            h.run(`appendLiveActivityDelta({worker_id:'a', iteration:1, delta:'New tokens'}, ${stream}, 'AI: ')`);
            assert.equal(bottom ? h.isBottom() : h.log.scrollTop === 100, true);
            h.run(`finalizeLiveActivityStream({worker_id:'a', iteration:1}, ${stream}, 'AI: ', ['Final text'])`);
            assert.equal(bottom ? h.isBottom() : h.log.scrollTop === 100, true);
        }
    });

    test(`animated text and forced completion ${bottom ? 'follow from the bottom' : 'preserve reading position'}`, () => {
        const h = harness();
        if (bottom) h.atBottom();
        h.run("animated = addActivity('A long animated AI response', 'ai', 'a', logContainer, true)");
        h.frames.shift()(100);
        assert.equal(bottom ? h.isBottom() : h.log.scrollTop === 100, true);
        h.run('animated.streamDone.finish()');
        assert.equal(bottom ? h.isBottom() : h.log.scrollTop === 100, true);
    });

    test(`image and completion cards ${bottom ? 'follow from the bottom' : 'preserve reading position'}`, () => {
        const h = harness();
        if (bottom) h.atBottom();
        h.run("addWorkerImageLog({worker_id:'a', image_url:'data:image/png;base64,aGVsbG8=', iteration:1})");
        assert.equal(bottom ? h.isBottom() : h.log.scrollTop === 100, true);
        h.run("renderSavePrompt({worker_id:'a', completion_id:'1', task_description:'Case', step_count:1})");
        assert.equal(bottom ? h.isBottom() : h.log.scrollTop === 100, true);
    });

    test(`idle thinking indicator ${bottom ? 'follows from the bottom' : 'preserves reading position'}`, () => {
        const h = harness();
        if (bottom) h.atBottom();
        h.run("activeWorkerIds.add('a'); markConversationActivity()");
        [...h.timers.values()][0]();
        assert.equal(bottom ? h.isBottom() : h.log.scrollTop === 100, true);
    });
}

for (const bottom of [false, true]) {
    test(`final Markdown replaces first-run text deltas and ${bottom ? 'follows at the bottom' : 'preserves reading position'}`, () => {
        const h = harness();
        if (bottom) h.atBottom();
        const summary = '**First run — PASS**\n\n| Steps | Actual result | Status |\n|---|---|---|\n| 1 | Ready | PASS |';
        h.run(`appendLiveActivityDelta({worker_id:'a', iteration:3, delta:'**First run'}, liveAssistantMessages, '📝 AI says: ')`);
        const body = h.log.querySelector('.activity-ai-content').children[1];
        assert.equal(body.textContent, '📝 AI says: **First run');
        assert.equal(body.classList.contains('activity-markdown'), false);
        h.run(`finalizeLiveActivityStream({worker_id:'a', iteration:3}, liveAssistantMessages, '📝 AI says: ', [${JSON.stringify(summary)}])`);
        assert.match(body.innerHTML, /<strong>First run — PASS<\/strong>/);
        assert.match(body.innerHTML, /<table><thead>/);
        assert.equal(body.activityRawText, `📝 AI says: ${summary}`);
        assert.equal(h.run('liveAssistantMessages.size'), 0);
        assert.equal(bottom ? h.isBottom() : h.log.scrollTop === 100, true);
    });
}

test('step rails group images and messages, repeat once per transition, and move pending streams', () => {
    const h = harness();
    h.run(`beginConversationStep({worker_id:'a', step_index:1, step_description:'Open Visual Studio', original_step_indices:[1]}, logContainer);
        addActivity('First action', 'info', 'a', logContainer, false);
        addWorkerImageLog({worker_id:'a', image_url:'data:image/png;base64,aGVsbG8='});
        appendLiveActivityDelta({worker_id:'a', iteration:2, delta:'CURRENT_STEP: 2'}, liveAssistantMessages, '📝 AI says: ');
        appendLiveActivityDelta({worker_id:'a', iteration:2, delta:'Check the second step'}, liveThinkingBlocks, '💭 AI thinking: ');
        beginConversationStep({worker_id:'a', iteration:2, step_index:2, step_description:'Create project', original_step_indices:[1]}, logContainer);
        finalizeLiveActivityStream({worker_id:'a', iteration:2}, liveAssistantMessages, '📝 AI says: ', ['CURRENT_STEP: 2']);
        finalizeLiveActivityStream({worker_id:'a', iteration:2}, liveThinkingBlocks, '💭 AI thinking: ', ['Check the second step']);
        beginConversationStep({worker_id:'a', iteration:3, step_index:2, step_description:'Create project', original_step_indices:[1]}, logContainer);
        addActivity('Second action', 'info', 'a', logContainer, false)`);
    assert.equal(h.log.children.length, 2);
    const [first, second] = h.log.children;
    assert.equal(first.dataset.stepIndex, '1');
    assert.equal(second.dataset.stepIndex, '2');
    assert.equal(first.querySelector('.conversation-step-label').children[0].textContent, 'Step 1');
    assert.equal(second.querySelector('.conversation-step-label').children[2].textContent, 'Original step: 1');
    assert.ok(first.querySelector('img'));
    assert.equal(first.querySelector('.activity-ai-content'), null);
    assert.equal(second.querySelector('.activity-ai-content').children[1].textContent, '📝 AI says: CURRENT_STEP: 2');
    assert.equal(h.run('liveAssistantMessages.size'), 0);
    assert.equal(h.run('liveThinkingBlocks.size'), 0);
    assert.equal(h.log.scrollTop, 100);
});

test('a step transition starts at its screenshot round rather than the AI response', () => {
    const h = harness();
    h.run(`beginConversationStep({worker_id:'a', step_index:6}, logContainer);
        addActivity('Earlier round action', 'info', 'a', logContainer, false);
        addActivity('📤 Sending screenshot to AI for analysis (round 20)...', 'info', 'a', logContainer, false);
        addWorkerImageLog({worker_id:'a', phase:'execution', iteration:20, image_url:'data:image/png;base64,aGVsbG8='});
        appendLiveActivityDelta({worker_id:'a', iteration:20, delta:'CURRENT_STEP: 7'}, liveAssistantMessages, '📝 AI says: ');
        beginConversationStep({worker_id:'a', iteration:20, step_index:7, step_description:'Verify project'}, logContainer);`);
    const [previous, current] = h.log.children;
    assert.equal(previous.dataset.stepIndex, '6');
    assert.equal(current.dataset.stepIndex, '7');
    assert.equal(previous.querySelector('img'), null);
    assert.equal(previous.querySelector('.activity-entries').children.length, 1);
    const body = current.querySelector('.conversation-step-body');
    assert.match(body.children[0].querySelector('.activity-entries').children[0].children[1].textContent, /round 20/);
    assert.equal(body.children[1].className, 'ai-image-log');
    assert.ok(current.querySelector('.activity-ai-content'));
    assert.equal(h.log.scrollTop, 100);
});

test('a round image alone moves with its response but unrelated and replay images stay put', () => {
    const h = harness();
    h.run(`beginConversationStep({worker_id:'a', step_index:6}, logContainer);
        addWorkerImageLog({worker_id:'a', phase:'execution', iteration:19, image_url:'data:image/png;base64,aGVsbG8='});
        addWorkerImageLog({worker_id:'a', phase:'replay_verification', iteration:20, image_url:'data:image/png;base64,aGVsbG8='});
        addWorkerImageLog({worker_id:'a', phase:'execution', iteration:20, image_url:'data:image/png;base64,aGVsbG8='});
        beginConversationStep({worker_id:'a', iteration:20, step_index:7}, logContainer);`);
    assert.equal(h.log.children[0].querySelector('.conversation-step-body').children.length, 2);
    assert.equal(h.log.children[1].querySelector('.conversation-step-body').children.length, 1);
});

test('replay step metadata leaves an empty body until the matching Action arrives', () => {
    const h = harness();
    h.run(`beginConversationStep({worker_id:'a', step_index:1, step_description:'Open VS', original_step_indices:[1]}, logContainer)`);
    const first = h.log.lastElementChild;
    assert.equal(first.querySelector('.conversation-step-body').children.length, 0);
    h.run(`addActivity('✅ Step 1: Open VS [Replay]', 'success', 'a', logContainer, false);
        beginConversationStep({worker_id:'a', step_index:2, step_description:'Create project', original_step_indices:[2]}, logContainer)`);
    assert.equal(first.querySelector('.activity-group').dataset.category, 'action');
    const second = h.log.lastElementChild;
    assert.equal(second.querySelector('.conversation-step-body').children.length, 0);
    h.run(`addActivity('✅ Step 2: Create project [Replay]', 'success', 'a', logContainer, false)`);
    assert.equal(h.log.children.length, 2);
    assert.equal(h.log.lastElementChild, second);
    assert.equal(second.querySelector('.activity-group').dataset.category, 'action');
    assert.equal(first.querySelector('.conversation-step-body').children.length, 1);
    assert.equal(second.querySelector('.conversation-step-body').children.length, 1);
    assert.equal(h.log.scrollTop, 100);
});

test('step rails follow only at the bottom and remain isolated across workers', () => {
    const h = harness();
    h.atBottom();
    h.run(`beginConversationStep({worker_id:'a', step_index:1, step_description:'Open VS', original_step_indices:[1]}, logContainer)`);
    assert.equal(h.isBottom(), true);
    h.run(`beginConversationStep({worker_id:'b', step_index:2, step_description:'Other worker', original_step_indices:[2]}, workerConversationContainer('b'))`);
    assert.equal(h.log.children.length, 1);
    assert.equal(h.run(`ensureWorkerViewState('b').conversation.children[0].dataset.stepIndex`), '2');
    h.run(`addWorkerImageLog({worker_id:'a', image_url:'data:image/png;base64,aGVsbG8='})`);
    const image = h.log.querySelector('img');
    image.textContent = 'Image height';
    image.listeners.load();
    assert.equal(h.isBottom(), true);
});

test('scrolling up during streaming stops following and returning to bottom resumes it', () => {
    const h = harness();
    h.atBottom();
    h.run("appendLiveActivityDelta({worker_id:'a', iteration:1, delta:'First'}, liveAssistantMessages, 'AI: ')");
    assert.equal(h.isBottom(), true);
    h.log.scrollTop = 150;
    h.run("appendLiveActivityDelta({worker_id:'a', iteration:1, delta:'Second'}, liveAssistantMessages, 'AI: ')");
    assert.equal(h.log.scrollTop, 150);
    h.atBottom();
    h.run("appendLiveActivityDelta({worker_id:'a', iteration:1, delta:'Third'}, liveAssistantMessages, 'AI: ')");
    assert.equal(h.isBottom(), true);
});

test('lazy report URL images preserve live steps and following state on load', () => {
    for (const following of [true, false]) {
        const h = harness();
        h.atBottom();
        h.run(`beginConversationStep({worker_id:'a', step_index:1, step_description:'Open VS', original_step_indices:[1]}, logContainer);
            addWorkerImageLog({worker_id:'a', image_url:'/api/reports/${'a'.repeat(32)}/images/${'b'.repeat(64)}.png'})`);
        const image = h.log.querySelector('img');
        assert.equal(image.loading, 'lazy');
        assert.equal(h.log.children[0].dataset.stepIndex, '1');
        if (!following) h.log.scrollTop = 100;
        image.textContent = 'Simulate loaded image height';
        image.listeners.load();
        assert.equal(following ? h.isBottom() : h.log.scrollTop === 100, true);
    }
});

test('late image loading does not pull a reader back to the bottom', () => {
    const h = harness();
    h.atBottom();
    h.run("addWorkerImageLog({worker_id:'a', image_url:'data:image/png;base64,aGVsbG8='})");
    const image = h.log.querySelector('img');
    h.log.scrollTop = 100;
    image.listeners.load();
    assert.equal(h.log.scrollTop, 100);
});

test('late image loading keeps following if the reader has not scrolled away', () => {
    const h = harness();
    h.atBottom();
    h.run("addWorkerImageLog({worker_id:'a', image_url:'data:image/png;base64,aGVsbG8='})");
    const image = h.log.querySelector('img');
    image.textContent = 'Simulate loaded image height';
    assert.equal(h.isBottom(), false);
    image.listeners.load();
    assert.equal(h.isBottom(), true);
});

test('late image loading still follows after intervening text updates', () => {
    const h = harness();
    h.atBottom();
    h.run("addWorkerImageLog({worker_id:'a', image_url:'data:image/png;base64,aGVsbG8='})");
    const image = h.log.querySelector('img');
    h.run("addActivity('Message after the image', 'info', 'a', logContainer, false)");
    assert.equal(h.isBottom(), true);
    image.textContent = 'Simulate loaded image height';
    image.listeners.load();
    assert.equal(h.isBottom(), true);
});

test('fractional bottom positions follow but scrolling away disables following', () => {
    const h = harness();
    h.atBottom();
    h.log.scrollTop -= 0.5;
    assert.equal(h.run('shouldFollowConversation()'), true);
    h.log.scrollTop -= 50;
    assert.equal(h.run('shouldFollowConversation()'), false);
});

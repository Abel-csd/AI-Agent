const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../frontend/js/app.js'), 'utf8');

function harness({ frameCallbacks = true } = {}) {
    const timers = new Map();
    const sent = [];
    const peers = [];
    const channels = [];
    let nextId = 0;
    const node = () => ({ dataset: {}, style: {}, classList: { toggle() {} } });
    const image = { ...node(), hidden: true, isConnected: true, dataset: { workerId: 'worker', frameObjectUrl: 'blob:last-frame' } };
    const listeners = new Map();
    const callbacks = [];
    const video = {
        ...node(), hidden: false, isConnected: true, srcObject: {}, readyState: 2,
        currentTime: 10, paused: false,
        addEventListener: (name, fn) => listeners.set(name, fn),
        play: () => Promise.resolve(),
        setAttribute(name) { if (name === 'hidden') this.hidden = true; },
    };
    image.removeAttribute = (name) => { if (name === 'hidden') image.hidden = false; };
    if (frameCallbacks) video.requestVideoFrameCallback = (fn) => callbacks.push(fn);
    const grid = {
        ...node(),
        querySelector: (selector) => selector.startsWith('video') ? video : image,
        querySelectorAll: (selector) => selector.startsWith('video') ? [video] : [image],
    };
    class Peer {
        constructor() { this.connectionState = 'new'; this.iceGatheringState = 'complete'; peers.push(this); }
        addTransceiver() {}
        async createOffer() { return { type: 'offer', sdp: 'test' }; }
        async setLocalDescription(offer) { this.localDescription = offer; }
        async setRemoteDescription() {}
        close() { this.connectionState = 'closed'; }
    }
    const context = vm.createContext({
        console, Map, Set, Promise, AbortController,
        crypto: { randomUUID: () => `peer-${++nextId}` },
        CSS: { escape: (s) => s }, HTMLMediaElement: { HAVE_CURRENT_DATA: 2 },
        RTCPeerConnection: Peer, WebSocket: { OPEN: 1 },
        window: { RTCPeerConnection: Peer, BroadcastChannel: true },
        BroadcastChannel: class {
            constructor() { channels.push(this); }
            postMessage(message) { this.message = message; }
        },
        document: {
            hidden: false,
            querySelector: (selector) => selector === '#machineScreenGrid' ? grid : node(),
            getElementById: () => ({ hidden: false }),
            addEventListener() {},
        },
        setTimeout: (fn, delay) => { const id = ++nextId; timers.set(id, { fn, delay }); return id; },
        clearTimeout: (id) => timers.delete(id),
        setInterval: (fn, delay) => { const id = ++nextId; timers.set(id, { fn, delay, interval: true }); return id; },
        clearInterval: (id) => timers.delete(id),
        sent,
    });
    vm.runInContext(source, context);
    const run = (code) => vm.runInContext(code, context);
    run(`
        selectedWorkerId = streamingWorkerId = 'worker';
        ws = { readyState: 1, send: message => sent.push(JSON.parse(message)) };
        webRTCConfiguration = { iceServers: [] };
        workers = [{ worker_id: 'worker', capabilities: ['webrtc'] }];
        renderMachineScreens = () => {};
        showInitialMachineFrame = async () => {};
        updateTaskControls = setWorkerStatus = addWorkerLog = stopConversationIdleIndicator = () => {};
        loadSavedTasks = loadReports = () => {};
    `);
    const fire = (id) => {
        const timer = timers.get(id);
        assert.ok(timer, 'expected an active timer');
        if (!timer.interval) timers.delete(id);
        timer.fn();
    };
    const track = () => {
        const events = {};
        peers.at(-1).ontrack({ streams: [{}], track: { addEventListener: (name, fn) => { events[name] = fn; } } });
        return events;
    };
    return { run, timers, fire, peers, sent, channels, video, image, listeners, callbacks, track };
}

test('media teardown shows the last screenshot instead of a source-less video', () => {
    const h = harness();
    h.run('stopRemoteMedia()');
    assert.equal(h.video.srcObject, null);
    assert.equal(h.video.hidden, true);
    assert.equal(h.image.hidden, false);
});

test('connected without a decoded frame still times out to fallback', async () => {
    const h = harness();
    await h.run("startWebRTCStream('worker')");
    const timeout = h.run('remotePeerTimeout');
    h.peers[0].connectionState = 'connected';
    h.peers[0].onconnectionstatechange();
    h.fire(timeout);
    assert.equal(h.sent.at(-1).action, 'frame_fallback');
});

test('fallback hides the closed video while waiting for acknowledgement', async () => {
    const h = harness();
    await h.run("startWebRTCStream('worker')");
    h.run('requestFrameFallback()');
    assert.equal(h.video.hidden, true);
    assert.equal(h.image.hidden, false);
    assert.ok(h.run('remotePeerTimeout'), 'fallback acknowledgement must have a deadline');
});

test('duplicate fallback acknowledgements keep exactly one polling interval', () => {
    const h = harness();
    h.run("remotePeerId = 'peer'; beginFrameFallback(); beginFrameFallback()");
    assert.equal([...h.timers.values()].filter(t => t.interval).length, 1);
});

test('missing fallback acknowledgement reconnects without switching workers', () => {
    const h = harness();
    h.run('requestFrameFallback(); requestFrameFallback()');
    assert.equal(h.sent.filter(message => message.action === 'frame_fallback').length, 1);
    h.fire(h.run('remotePeerTimeout'));
    assert.ok(h.run('streamRecoveryTimer'));
    h.run('beginFrameFallback()');
    assert.equal(h.run('remotePeerTimeout'), null);
});

test('decoded frames cancel the first-frame deadline and a later stall recovers', async () => {
    const h = harness();
    await h.run("startWebRTCStream('worker')");
    h.track();
    h.callbacks.shift()();
    assert.equal(h.run('remotePeerTimeout'), null);
    assert.equal(h.video.hidden, false);
    assert.equal(h.image.hidden, true);
    h.fire(h.run('remoteFrameWatchdog'));
    assert.ok(h.run('streamRecoveryTimer'));
});

test('same-worker restart ignores the older configuration continuation', async () => {
    const h = harness();
    h.run('var resolveConfig; getWebRTCConfiguration = () => new Promise(resolve => { resolveConfig = resolve; })');
    const first = h.run("startWebRTCStream('worker')");
    h.run("stopRemoteMedia(); streamingWorkerId = 'worker'; resolveConfig({ iceServers: [] })");
    await first;
    assert.equal(h.peers.length, 0);
});

test('old track events cannot reconnect a newer session', async () => {
    const h = harness();
    await h.run("startWebRTCStream('worker')");
    const events = h.track();
    h.run("stopRemoteMedia(); streamingWorkerId = 'worker'");
    await h.run("startWebRTCStream('worker')");
    events.ended();
    events.mute();
    assert.equal(h.run('streamRecoveryTimer'), null);
});

test('healthy playback without video-frame callbacks does not reconnect', async () => {
    const h = harness({ frameCallbacks: false });
    await h.run("startWebRTCStream('worker')");
    h.track();
    h.listeners.get('loadeddata')();
    h.video.currentTime += 5;
    h.fire(h.run('remoteFrameWatchdog'));
    assert.equal(h.run('streamRecoveryTimer'), null);
    // No progress during the next watchdog window must still recover.
    h.fire(h.run('remoteFrameWatchdog'));
    assert.ok(h.run('streamRecoveryTimer'));
});

test('task completion and lease release preserve an active peer and video', async () => {
    const h = harness();
    await h.run("startWebRTCStream('worker')");
    h.track();
    h.listeners.get('loadeddata')();
    const stream = h.video.srcObject;
    h.run(`
        activeWorkerIds.add('worker');
        handleComplete({ worker_id: 'worker', success: true, total_steps: 1, message: 'Done' });
        handleWorkerOccupancy({ worker_id: 'worker', busy: false });
    `);
    assert.equal(h.video.srcObject, stream);
    assert.equal(h.video.hidden, false);
    assert.notEqual(h.peers[0].connectionState, 'closed');
    assert.equal(h.sent.filter(message => message.action === 'webrtc_stop').length, 0);
    assert.ok(h.run('remoteFrameWatchdog'));
});

test('task completion preserves fallback polling', () => {
    const h = harness();
    h.run("remotePeerId = 'peer'; beginFrameFallback()");
    const timer = h.run('framePollingTimer');
    h.run("handleComplete({ worker_id: 'worker', success: true, total_steps: 1 })");
    assert.equal(h.run('framePollingTimer'), timer);
    assert.ok(h.timers.has(timer));
    assert.equal(h.image.hidden, false);
});

test('starting a preview does not claim or stop another tabs preview', async () => {
    const h = harness();
    h.run('startStream()');
    await Promise.resolve();
    assert.equal(h.channels.length, 0);
});
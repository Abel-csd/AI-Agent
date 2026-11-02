const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../frontend/js/app.js'), 'utf8');

function harness() {
    const nodes = new Map();
    function element(tag = 'div') {
        const matches = (node, selector) => selector.startsWith('.')
            ? node.className.split(' ').includes(selector.slice(1)) : node.tag === selector;
        const node = {
            tag, textContent: '', open: false, checked: false, children: [],
            className: '', dataset: {},
            get innerHTML() { return this.html || ''; },
            set innerHTML(value) { this.html = value; this.children = []; },
            get lastElementChild() { return this.children.at(-1); },
            querySelectorAll() { return []; },
            querySelector(selector) {
                const [first, ...rest] = selector.split(' ');
                for (const child of this.children) {
                    if (matches(child, first)) {
                        const match = rest.length ? child.querySelector(rest.join(' ')) : child;
                        if (match) return match;
                    }
                    const nested = child.querySelector(selector);
                    if (nested) return nested;
                }
                return null;
            },
            addEventListener() {},
            showModal() { this.open = true; },
            close() { this.open = false; },
            append(...children) { this.children.push(...children); },
            appendChild(child) { this.children.push(child); },
        };
        node.classList = {
            contains: name => node.className.split(' ').includes(name),
            add: name => { node.className += ` ${name}`; },
        };
        return node;
    }
    function node(id) {
        if (!nodes.has(id)) nodes.set(id, element());
        return nodes.get(id);
    }
    const errors = [];
    const calls = [];
    const listeners = new Map();
    const context = vm.createContext({
        console: { error: (...args) => errors.push(args) },
        document: {
            querySelector: (selector) => node(selector.replace(/^#/, '')),
            getElementById: node, createElement: element,
            addEventListener(type, handler) { listeners.set(type, handler); },
        },
        fetch: async (url) => {
            calls.push(url);
            return { ok: true, json: async () => ({ reports: [], report: {
                task_description: 'Case detail', team_id: 'a', status: 'success',
                logs: [{ timestamp: '', message: '<script>literal log</script>' }],
            } }) };
        },
    });
    vm.runInContext(source, context);
    const run = (code) => vm.runInContext(code, context);
    run(`escapeHtml = escapeAttr;
        teams = [{team_id: 'a', name: 'Alpha'}, {team_id: 'b', name: 'Beta'}];
        fixtures = [
            {report_id: '1', team_id: 'a', task_description: 'Alpha case', status: 'success'},
            {report_id: '2', team_id: 'b', task_description: 'Beta case', status: 'failed'},
            {report_id: '3', team_id: 'deleted', task_description: 'Old case', status: 'cancelled', total_cost_usd: 0.000043}
        ];
        renderReports(fixtures);`);
    return { run, node, errors, calls, listeners };
}

test('clicking outside closes TEAM filter while inside clicks preserve it and selection', () => {
    const h = harness();
    const filter = h.node('reportTeamFilter');
    const inside = {};
    filter.contains = (target) => target === inside;
    h.run(`selectedReportTeamIds = new Set(['a']); initReportTeamFilterOutsideClick()`);
    filter.open = true;
    h.listeners.get('click')({ target: inside });
    assert.equal(filter.open, true);
    h.listeners.get('click')({ target: {} });
    assert.equal(filter.open, false);
    assert.equal(h.run("selectedReportTeamIds.has('a')"), true);
    h.listeners.get('click')({ target: {} });
    assert.equal(filter.open, false);
});

test('TEAM filter defaults to all and includes deleted teams safely', () => {
    const h = harness();
    assert.match(h.node('reportsList').innerHTML, /Alpha case/);
    assert.match(h.node('reportsList').innerHTML, /Beta case/);
    assert.match(h.node('reportsList').innerHTML, /\$0\.000043/);
    assert.match(h.node('reportTeamOptions').innerHTML, /Unknown team \(deleted\)/);
    assert.equal(h.node('reportAllTeams').checked, true);
    h.run(`teams[0].name = '<img onerror="bad">'; renderReportTeamFilter()`);
    assert.doesNotMatch(h.node('reportTeamOptions').innerHTML, /<img/);
});

test('report rows show the three execution labels without depending on result or cost', () => {
    const h = harness();
    for (const [type, label] of [
        ['full_ai', 'Full AI'], ['cost_saving', 'Cost saving'],
        ['cost_saving_ai', 'Cost saving + AI'], ['unknown', 'Unknown'],
    ]) {
        h.run(`renderReports([{...fixtures[0], status: 'cancelled',
            total_cost_usd: 0, execution_type: ${JSON.stringify(type)}}])`);
        assert.ok(h.node('reportsList').innerHTML.includes(`>${label}</span>`));
    }
    h.run(`renderReports([{...fixtures[0], execution_type: '<img onerror="bad">'}])`);
    assert.doesNotMatch(h.node('reportsList').innerHTML, /<img/);
});

test('report rows show the Test Case ID inline before the task and escape its contents', () => {
    const h = harness();
    for (const id of ['CASE-123', '<img onerror="bad">', '', undefined]) {
        h.run(`renderReports([{...fixtures[0], test_case_id: ${JSON.stringify(id)}}])`);
        const html = h.node('reportsList').innerHTML;
        const expected = id ? h.run(`escapeHtml(${JSON.stringify(id)})`) : '—';
        assert.ok(html.includes(`class="report-test-case-id" title="Test Case ID: ${expected}">${expected}</span>`));
        assert.match(html, /aria-label="Open report for [^"]*">\s*<div class="report-case"><strong[^>]*><span class="report-test-case-id"[^>]*>[^<]*<\/span> Alpha case<\/strong>/);
        assert.doesNotMatch(html, /<img/);
    }
});

test('report detail shows the Test Case ID and marks missing historical IDs', async () => {
    const h = harness();
    for (const id of ['CASE-123', '', undefined]) {
        h.run(`fetch = async () => ({ok: true, json: async () => ({report: {
            ...fixtures[0], logs: [], test_case_id: ${JSON.stringify(id)}
        }})})`);
        await h.run(`openReport('1')`);
        assert.ok(h.node('reportDetailMeta').textContent.startsWith(`Test Case ID: ${id || '—'} · `));
    }
});

test('report detail includes the execution label', async () => {
    const h = harness();
    for (const [type, label] of [
        ['full_ai', 'Full AI'], ['cost_saving', 'Cost saving'],
        ['cost_saving_ai', 'Cost saving + AI'],
    ]) {
        h.run(`fetch = async () => ({ok: true, json: async () => ({report: {
            ...fixtures[0], logs: [], execution_type: ${JSON.stringify(type)}
        }})})`);
        await h.run(`openReport('1')`);
        assert.ok(h.node('reportDetailMeta').textContent.includes(` · ${label} · `));
    }
});

test('image cards accept report URLs and legacy inline images with native lazy loading', () => {
    const h = harness();
    for (const extension of ['png', 'jpeg', 'webp']) {
        for (const url of [
            `/api/reports/${'a'.repeat(32)}/images/${'b'.repeat(64)}.${extension}`,
            `data:image/${extension};base64,aGVsbG8=`,
        ]) {
            const detail = h.run(`createImageLog({image_url: ${JSON.stringify(url)}, iteration: 2})`);
            assert.equal(detail.tag, 'details');
            assert.equal(detail.className, 'ai-image-log');
            assert.equal(detail.open, true);
            const [summary, image] = detail.children;
            assert.equal(summary.tag, 'summary');
            assert.equal(image.src, url);
            assert.equal(image.loading, 'lazy');
            assert.equal(image.alt, summary.textContent);
            assert.match(image.alt, /Execution · Round 2/);
            assert.equal(h.calls.length, 0);
        }
    }
});

test('image cards reject unsafe URLs and malformed report image endpoints', () => {
    const h = harness();
    const url = `/api/reports/${'a'.repeat(32)}/images/${'b'.repeat(64)}.png`;
    for (const invalid of [
        undefined, null, 123, {}, '',
        `https://example.com${url}`, `http://localhost${url}`, `//example.com${url}`,
        `javascript:alert(1)`, `blob:https://example.com/image`,
        'data:text/html;base64,aGVsbG8=', 'data:image/svg+xml;base64,aGVsbG8=',
        'data:image/png;base64,',
        url.slice(1), `/${url}`, url.replace('/api/', '/other/'),
        url.replace('a'.repeat(32), 'a'.repeat(31)),
        url.replace('a'.repeat(32), 'a'.repeat(33)),
        url.replace('a'.repeat(32), 'A'.repeat(32)),
        url.replace('a'.repeat(32), 'g'.repeat(32)),
        url.replace('b'.repeat(64), 'b'.repeat(63)),
        url.replace('b'.repeat(64), 'b'.repeat(65)),
        url.replace('b'.repeat(64), 'B'.repeat(64)),
        url.replace('b'.repeat(64), 'g'.repeat(64)),
        url.replace('.png', '.jpg'), url.replace('.png', '.PNG'),
        `${url}?download=1`, `${url}#image`, `${url}/extra`,
        `${url}\n`, `${url}\r\n`, ` ${url}`, `${url} `,
        url.replace('/images/', '/images/../images/'),
        url.replace('/images/', '\\images\\'), url.replace('/images/', '%2Fimages%2F'),
    ]) {
        assert.equal(h.run(`createImageLog({image_url: ${JSON.stringify(invalid)}})`), null,
            `Rejected image URL: ${String(invalid)}`);
    }
});

test('replay test-step summaries display identically in live conversation and Reports', () => {
    const h = harness();
    const summary = 'FINAL_VERDICT: COMPLETE\nOBSERVED_OUTCOME: Last verified observation: Edge closed\n\n' +
        '**Replay test-step summary — PASS**\n\n| Steps | Test step | Actual result | Status |\n' +
        '|---|---|---|---|\n| 1 | Open browser | Browser opened; URL loaded | PASS |\n' +
        '| 2 | Close browser | Edge closed | PASS |';
    h.run(`selectedWorkerId = 'worker-a'; markConversationActivity = () => {};
        followConversation = () => {}; document.hidden = true;
        summaryFixture = ${JSON.stringify(summary)};
        finalizeLiveActivityStream({worker_id:'worker-a'}, liveAssistantMessages, '📝 AI says: ', [summaryFixture]);`);
    const liveGroup = h.node('logContainer').children[0];
    assert.equal(liveGroup.dataset.category, 'ai');
    const liveBody = liveGroup.querySelector('.activity-entries').children[0].children[1];
    assert.equal(liveBody.activityRawText, `📝 AI says: ${summary}`);
    assert.match(liveBody.innerHTML, /<strong>Replay test-step summary — PASS<\/strong>/);
    assert.match(liveBody.innerHTML, /<table><thead>/);
    assert.equal((liveBody.innerHTML.match(/<td>/g) || []).length, 8);
    h.run(`renderReportLogs([
        {status:'replaying', message:'📡 Replaying cached actions...'},
        {type:'test_step', step_index:2, step_description:'Close browser'},
        {level:'ai', message:'📝 AI says: ' + summaryFixture}
    ])`);
    const reportGroup = h.node('reportLogContainer').lastElementChild.querySelector('.activity-group');
    assert.equal(reportGroup.dataset.category, 'ai');
    const reportBody = reportGroup.querySelector('.activity-entries').children[0].children[1];
    assert.equal(reportBody.activityRawText, liveBody.activityRawText);
    assert.equal(reportBody.innerHTML, liveBody.innerHTML);
});

test('historical first-run summaries render Markdown without rewriting their logs', () => {
    const h = harness();
    const logs = [{message:'AI: **First run — PASS**\n\n| Steps | Actual result | Status |\n|---|---|---|\n| 1 | Ready | PASS |'}];
    const original = JSON.stringify(logs);
    h.run(`historyFixture = ${original}; renderReportLogs(historyFixture)`);
    const body = h.node('reportLogContainer').children[0].querySelector('.activity-entries').children[0].children[1];
    assert.match(body.innerHTML, /<strong>First run — PASS<\/strong>/);
    assert.match(body.innerHTML, /<td>Ready<\/td>/);
    assert.equal(h.run('JSON.stringify(historyFixture)'), original);
});

test('AI input images appear in report logs and live worker conversations', () => {
    const h = harness();
    h.node('logContainer').querySelector = () => null;
    const image = `/api/reports/${'a'.repeat(32)}/images/${'b'.repeat(64)}.png`;
    h.run(`renderReportLogs([
        {message: 'Image sent to AI', image_url: '${image}', phase: 'execution', iteration: 3},
        {message: 'Old text-only log'},
    ])`);
    const rows = h.node('reportLogContainer').children;
    assert.equal(rows.length, 2);
    const detail = rows[0];
    assert.equal(detail.open, true);
    assert.match(detail.children[0].textContent, /Round 3/);
    assert.equal(detail.children[1].src, image);
    assert.equal(rows[1].querySelector('.activity-entries').children[0].children[1].textContent, 'Old text-only log');
    h.run(`selectedWorkerId = 'worker-a'; markConversationActivity = () => {};
        followConversation = () => {};
        addWorkerImageLog({worker_id: 'worker-a', image_url: '${image}', phase: 'replay_verification'})`);
    const live = h.node('logContainer').children[0];
    assert.match(live.children[0].textContent, /Replay verification/);
    assert.equal(live.children[1].src, image);
    assert.equal(h.run(`createImageLog({image_url: 'javascript:alert(1)'})`), null);
});

test('report logs reuse conversation cards and preserve verdicts, timestamps and legacy text safely', () => {
    const h = harness();
    const text = '📝 AI says: FINAL_VERDICT: FAIL\n\n| Steps | Result |\n| 22 | FAIL |\n<script>literal</script>';
    h.run(`renderReportLogs([
        {timestamp: '2026-10-26T10:07:19Z', level: 'ai', message: ${JSON.stringify(text)}},
        {level: 'ai', message: 'AI: ━━━ AI Response (round 38) ━━━'},
        {level: 'reasoning', message: 'Reasoning: Check website'},
        {level: 'success', message: 'Step 25 Succeeded: Close VS'},
        {level: 'ai', message: 'Status: Action 38 completed | tokens: input=100'},
    ])`);
    const groups = h.node('reportLogContainer').children;
    assert.equal(groups[0].className, 'activity-group activity-group-ai');
    const entries = groups[0].querySelector('.activity-entries').children;
    assert.equal(entries[0].children[1].textContent, text);
    assert.equal(entries[0].children[1].children.length, 0);
    assert.equal(entries[0].children[2].textContent, h.run("formatLogTime('2026-10-26T10:07:19Z')"));
    assert.equal(entries[1].children[1].textContent, '━━━ AI Response (round 38) ━━━');
    assert.equal(entries[2].children[1].textContent, '💭 AI thinking: Check website');
    assert.equal(groups[1].dataset.category, 'action');
    assert.equal(groups[1].querySelector('.activity-entries').children[0].children[1].textContent, '✅ Step 25: Close VS');
    assert.equal(groups[2].dataset.category, 'usage');
    assert.equal(h.node('usageContainer').children.length, 0);
    assert.equal(h.node('logContainer').children.length, 0);
    h.run(`renderReportLogs([{message: 'Replacement log'}])`);
    assert.equal(h.node('reportLogContainer').children.length, 1);
});

test('report progress rails preserve optimized steps and original source numbers', () => {
    const h = harness();
    h.run(`renderReportLogs([
        {type:'test_step', step_index:1, step_description:'Open VS', original_step_indices:[1]},
        {message:'📝 AI says: CURRENT_STEP: 1'},
        {image_url:'/api/reports/${'a'.repeat(32)}/images/${'b'.repeat(64)}.png', iteration:1},
        {type:'test_step', step_index:1, step_description:'Open VS', original_step_indices:[1]},
        {message:'Continue opening VS'},
        {type:'test_step', step_index:2, step_description:'Create project', original_step_indices:[2]},
        {message:'📝 AI says: CURRENT_STEP: 2'},
    ])`);
    const sections = h.node('reportLogContainer').children;
    assert.equal(sections.length, 2);
    assert.equal(sections[0].dataset.stepIndex, '1');
    assert.equal(sections[1].dataset.stepIndex, '2');
    assert.equal(sections[1].querySelector('.conversation-step-label').children[1].textContent, 'Create project');
    assert.equal(sections[1].querySelector('.conversation-step-label').children[2].textContent, 'Original step: 2');
    assert.ok(sections[0].querySelector('img'));
    assert.equal(h.node('logContainer').children.length, 0);
});

test('report step transitions begin with the matching screenshot request round', () => {
    const h = harness();
    h.run(`renderReportLogs([
        {type:'test_step', step_index:6, iteration:19},
        {message:'Earlier action'},
        {message:'📤 Sending screenshot to AI for analysis (round 20)...'},
        {phase:'execution', iteration:20, image_url:'data:image/png;base64,aGVsbG8='},
        {type:'test_step', step_index:7, iteration:20, step_description:'Verify project', original_step_indices:[2]},
        {message:'📝 AI says: CURRENT_STEP: 7'},
    ])`);
    const [previous, current] = h.node('reportLogContainer').children;
    assert.equal(previous.dataset.stepIndex, '6');
    assert.equal(current.dataset.stepIndex, '7');
    assert.equal(Boolean(previous.querySelector('img')), false);
    const body = current.querySelector('.conversation-step-body');
    assert.match(body.children[0].querySelector('.activity-entries').children[0].children[1].textContent, /round 20/);
    assert.equal(body.children[1].className, 'ai-image-log');
    assert.equal(body.children[2].dataset.category, 'ai');
});

test('historical reports anchor steps without iteration on test_step events', () => {
    const h = harness();
    h.run(`renderReportLogs([
        {type:'test_step', step_index:6, step_description:'Create project'},
        {message:'Earlier action'},
        {message:'📤 Sending screenshot to AI for analysis (round 20)...'},
        {phase:'execution', iteration:20, image_url:'data:image/png;base64,aGVsbG8='},
        {type:'test_step', step_index:7, step_description:'Verify project', original_step_indices:[2]},
        {message:'📝 AI says: CURRENT_STEP: 7'},
    ])`);
    const [previous, current] = h.node('reportLogContainer').children;
    assert.equal(previous.dataset.stepIndex, '6');
    assert.equal(current.dataset.stepIndex, '7');
    assert.equal(Boolean(previous.querySelector('img')), false);
    assert.match(current.querySelector('.conversation-step-body').children[0]
        .querySelector('.activity-entries').children[0].children[1].textContent, /round 20/);
    assert.ok(current.querySelector('img'));
});

test('reused round numbers in historical reports keep separate step anchors', () => {
    const h = harness();
    h.run(`renderReportLogs([
        {message:'📤 Sending screenshot to AI for analysis (round 1)...'},
        {phase:'execution', iteration:1, image_url:'data:image/png;base64,aGVsbG8='},
        {type:'test_step', step_index:2, iteration:1},
        {message:'Sending test case to AI for analysis'},
        {message:'📤 Sending screenshot to AI for analysis (round 1)...'},
        {phase:'execution', iteration:1, image_url:'data:image/png;base64,aGVsbG8='},
        {type:'test_step', step_index:5, iteration:1},
    ])`);
    const sections = h.node('reportLogContainer').children;
    assert.deepEqual(sections.map(node => node.dataset.stepIndex), ['2', '5']);
    for (const section of sections) assert.ok(section.querySelector('img'));
});

test('older text-only step metadata is mapped back to its screenshot round', () => {
    const h = harness();
    h.run(`renderReportLogs([
        {message:'AI: 📋 Optimised test case:\\n1. Open VS\\n2. Verify VS'},
        {message:'AI: 📝 AI says: CURRENT_STEP: 1'},
        {message:'AI: 📤 Sending screenshot to AI for analysis (round 20)...'},
        {phase:'execution', iteration:20, image_url:'data:image/png;base64,aGVsbG8='},
        {message:'Reasoning: Verify the opened project'},
        {message:'AI: ━━━ AI Response (round 20) ━━━'},
        {message:'AI: 📝 AI says: CURRENT_STEP: 2'},
    ], {task_description:'1. Open VS\\n2. Verify VS'})`);
    const sections = h.node('reportLogContainer').children.filter(node => node.className === 'conversation-step-section');
    assert.equal(sections.length, 2);
    assert.equal(Boolean(sections[0].querySelector('img')), false);
    assert.ok(sections[1].querySelector('img'));
    assert.match(sections[1].querySelector('.conversation-step-body').children[0]
        .querySelector('.activity-entries').children[0].children[1].textContent, /round 20/);
});

test('legacy reports recover CURRENT_STEP without inventing original-step mappings', () => {
    const h = harness();
    h.run(`renderReportLogs([
        {message:'AI: 📋 Optimised test case:\\n1. Open VS\\n2. Verify VS'},
        {message:'Image sent to AI', image_url:'data:image/png;base64,aGVsbG8='},
        {message:'AI: 📝 AI says: CURRENT_STEP: 2'},
    ], {task_description:'1. Open and verify VS'})`);
    const sections = h.node('reportLogContainer').children.filter(node => node.className === 'conversation-step-section');
    assert.equal(sections.length, 1);
    assert.equal(sections[0].dataset.stepIndex, '2');
    assert.ok(sections[0].querySelector('img'));
    assert.equal(sections[0].querySelector('.conversation-step-label').children[2].textContent, 'Original step: —');
});

test('legacy replay checkpoint numbers are not mistaken for optimized test-step numbers', () => {
    const h = harness();
    h.run(`renderReportLogs([
        {message:'Status: replaying'},
        {message:'Step 2 Succeeded: Replay checkpoint'},
        {message:'AI: Sending test case to AI for analysis'},
        {message:'AI: 📋 Optimised test case:\\n1. Open VS\\n2. Verify VS'},
        {message:'Step 2 Succeeded: Verify VS'},
    ])`);
    const sections = h.node('reportLogContainer').children.filter(node => node.className === 'conversation-step-section');
    assert.equal(sections.length, 1);
    assert.equal(sections[0].dataset.stepIndex, '2');
    assert.equal(sections[0].querySelector('.activity-entries').children[0].children[1].textContent, '✅ Step 2: Verify VS');
});

test('loading a case restores or clears the optional external ID', () => {
    const h = harness();
    h.run(`navigateTo = () => {}; addLog = () => {};
        reuseTask('Saved case', 'TC-123')`);
    assert.equal(h.node('taskInput').value, 'Saved case');
    assert.equal(h.node('testCaseIdInput').value, 'TC-123');
    h.run(`reuseTask('Legacy case')`);
    assert.equal(h.node('testCaseIdInput').value, '');
});

test('multiple selected teams are shown, with a distinct empty filtered state', () => {
    const h = harness();
    h.run(`selectedReportTeamIds = new Set(['a', 'deleted']); renderReports()`);
    assert.match(h.node('reportsList').innerHTML, /Alpha case/);
    assert.match(h.node('reportsList').innerHTML, /Old case/);
    assert.doesNotMatch(h.node('reportsList').innerHTML, /Beta case/);
    assert.equal(h.node('reportTeamFilterSummary').textContent, '2 selected');
    assert.equal(h.node('reportAllTeams').indeterminate, true);
    h.run('selectAllReportTeams(false)');
    assert.match(h.node('reportsList').innerHTML, /No reports for the selected teams/);
    h.run('selectAllReportTeams(true)');
    assert.match(h.node('reportsList').innerHTML, /Beta case/);
    h.run('renderReports([])');
    assert.match(h.node('reportsList').innerHTML, /No reports yet/);
});

test('checkbox changes filter records without resetting the open filter menu', () => {
    const h = harness();
    const input = {
        dataset: { teamId: 'b' }, checked: false,
        addEventListener(type, handler) { this.change = handler; },
    };
    h.node('reportTeamOptions').querySelectorAll = () => [input];
    h.node('reportTeamFilter').open = true;
    h.run('renderReportTeamFilter()');
    input.change();
    assert.doesNotMatch(h.node('reportsList').innerHTML, /Beta case/);
    assert.match(h.node('reportsList').innerHTML, /Alpha case/);
    input.checked = true;
    input.change();
    assert.match(h.node('reportsList').innerHTML, /Beta case/);
    assert.equal(h.node('reportTeamFilter').open, true);
});

test('refresh preserves selected teams and does not close the log dialog', async () => {
    const h = harness();
    h.run(`selectedReportTeamIds = new Set(['a']); fetch = async () => ({
        ok: true, json: async () => ({reports: fixtures})
    });`);
    h.node('reportDetail').open = true;
    await h.run('loadReports()');
    assert.match(h.node('reportsList').innerHTML, /Alpha case/);
    assert.doesNotMatch(h.node('reportsList').innerHTML, /Beta case/);
    assert.equal(h.node('reportDetail').open, true);
});

test('opening a report shows a modal immediately and renders logs as text', async () => {
    const h = harness();
    const pending = h.run(`openReport('report/a')`);
    assert.equal(h.node('reportDetail').open, true);
    assert.equal(h.node('reportDetailTitle').textContent, 'Loading execution log...');
    await pending;
    assert.deepEqual(h.calls, ['/api/reports/report%2Fa']);
    assert.equal(h.node('reportDetailTitle').textContent, 'Case detail');
    assert.equal(h.node('reportLogContainer').children[0].querySelector('.activity-entries').children[0].children[1].textContent, '<script>literal log</script>');
    assert.equal(h.node('reportLogContainer').scrollTop, 0);
    h.run('closeReportDetail()');
    assert.equal(h.node('reportDetail').open, false);
});

test('older requests cannot overwrite a newer report or a closed dialog', async () => {
    const h = harness();
    h.run('requests = []; fetch = () => new Promise(resolve => requests.push(resolve))');
    const old = h.run(`openReport('old')`);
    const newer = h.run(`openReport('new')`);
    h.run(`requests[1]({ok: true, json: async () => ({report: {
        task_description: 'New report', status: 'success', logs: []
    }})})`);
    await newer;
    h.run(`requests[0]({ok: true, json: async () => ({report: {
        task_description: 'Old report', status: 'success', logs: []
    }})})`);
    await old;
    assert.equal(h.node('reportDetailTitle').textContent, 'New report');
    const closed = h.run(`openReport('closed')`);
    h.run(`closeReportDetail(); requests[2]({ok: false, json: async () => ({detail: 'Late error'})})`);
    await closed;
    assert.equal(h.node('reportDetail').open, false);
    assert.equal(h.node('reportDetailTitle').textContent, 'Loading execution log...');
});

test('report API failures surface errors instead of rendering success', async () => {
    const h = harness();
    h.run(`fetch = async () => ({ok: false, json: async () => ({detail: 'Unavailable'})})`);
    await h.run('loadReports()');
    assert.match(h.node('reportsList').innerHTML, /Unable to load reports/);
    await h.run(`openReport('broken')`);
    assert.equal(h.node('reportDetailTitle').textContent, 'Unable to load execution log');
    assert.equal(h.node('reportDetail').open, true);
    assert.equal(h.errors.length, 2);
});

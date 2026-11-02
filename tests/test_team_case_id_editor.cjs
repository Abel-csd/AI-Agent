const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../frontend/js/app.js'), 'utf8');

function harness() {
    const nodes = new Map();
    const node = id => {
        if (!nodes.has(id)) nodes.set(id, {
            value: '', innerHTML: '', textContent: '', hidden: true,
            focus() {}, querySelectorAll() { return []; },
        });
        return nodes.get(id);
    };
    const calls = [];
    const errors = [];
    const context = vm.createContext({
        console, document: {
            querySelector: selector => node(selector.replace(/^#/, '')),
            getElementById: node, addEventListener() {},
        },
        alert: message => errors.push(message),
        fetch: async (url, options) => {
            calls.push({url, options});
            return {ok: true, json: async () => ({})};
        },
    });
    vm.runInContext(source, context);
    const run = code => vm.runInContext(code, context);
    run(`loadTeamTasks = loadSavedTasks = async () => {};
        escapeHtml = escapeAttr;
        selectedTeamId = 'team-a';
        fixture = {task_id:'task/a', team_id:'team-a', task_description:'Open settings', test_case_id:'TC-OLD', steps:[]};`);
    return {run, node, calls, errors};
}

test('Teams cards display escaped IDs and keep absent IDs empty', () => {
    const h = harness();
    h.run(`renderTeamTasks([
        {...fixture, test_case_id:'<img onerror="bad">'},
        {...fixture, task_id:'legacy', test_case_id:undefined}
    ])`);
    const html = h.node('teamTasksList').innerHTML;
    assert.match(html, /Test Case ID: <span>&lt;img onerror=&quot;bad&quot;&gt;<\/span>/);
    assert.match(html, /Test Case ID: <span><\/span>/);
    assert.doesNotMatch(html, /<img/);
    assert.match(html, /class="testcase-id"[^]*?<\/span>\s*<\/span>\s*<span class="testcase-title">Open settings<\/span>/);
});

test('case ID typography matches the execution steps heading', () => {
    const css = fs.readFileSync(path.join(__dirname, '../frontend/css/teams.css'), 'utf8');
    assert.match(css, /\.testcase-id,\s*\.testcase-step-details > summary\s*\{\s*color: var\(--text-secondary\);\s*font-size: 0\.76rem;\s*font-weight: 600;\s*\}/);
});

test('editor restores an ID and clears the field for legacy cases', () => {
    const h = harness();
    h.run('editTestCase(fixture)');
    assert.equal(h.node('editTestCaseId').value, 'TC-OLD');
    assert.equal(h.node('testCaseEditor').hidden, false);
    h.run('editTestCase({...fixture, test_case_id:undefined})');
    assert.equal(h.node('editTestCaseId').value, '');
});

test('ID-only edits submit a trimmed ID and refresh saved cases', async () => {
    const h = harness();
    h.run('editTestCase(fixture); selectedTeamId = "another-team"');
    h.node('editTestCaseId').value = ' TC-NEW ';
    await h.run('saveTestCaseEdit({preventDefault() {}})');
    assert.equal(h.calls.length, 1);
    assert.equal(h.calls[0].url, '/api/teams/team-a/tasks/task%2Fa');
    assert.equal(h.calls[0].options.method, 'PATCH');
    assert.deepEqual(JSON.parse(h.calls[0].options.body), {task_description:'Open settings', test_case_id:'TC-NEW'});
    assert.equal(h.node('testCaseEditor').hidden, true);
});

test('clearing an ID is submitted instead of treated as an unchanged draft', async () => {
    const h = harness();
    h.run('editTestCase(fixture)');
    h.node('editTestCaseId').value = '   ';
    await h.run('saveTestCaseEdit({preventDefault() {}})');
    assert.equal(JSON.parse(h.calls[0].options.body).test_case_id, '');
});

test('unchanged draft closes without a request', async () => {
    const h = harness();
    h.run('editTestCase(fixture)');
    await h.run('saveTestCaseEdit({preventDefault() {}})');
    assert.equal(h.calls.length, 0);
    assert.equal(h.node('testCaseEditor').hidden, true);
});

test('duplicate ID errors preserve the draft for correction', async () => {
    const h = harness();
    h.run(`editTestCase(fixture);
        fetch = async () => ({ok:false, json:async () => ({detail:'This team already has the same Test Case ID'})})`);
    h.node('editTestCaseId').value = 'TC-TAKEN';
    await h.run('saveTestCaseEdit({preventDefault() {}})');
    assert.equal(h.node('testCaseEditor').hidden, false);
    assert.equal(h.node('editTestCaseId').value, 'TC-TAKEN');
    assert.match(h.errors[0], /same Test Case ID/);
});

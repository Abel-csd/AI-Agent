const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');
const source = fs.readFileSync(path.join(__dirname, '../frontend/js/app.js'), 'utf8');

function harness() {
    const elements = new Map();
    const buttons = [{ disabled: false }, { disabled: false }];
    const node = (id) => {
        if (!elements.has(id)) elements.set(id, { value: '', textContent: '', hidden: true, focus() {}, querySelectorAll() { return []; } });
        return elements.get(id);
    };
    const calls = [];
    const context = vm.createContext({
        console, Map, Set, Promise, AbortController,
        window: {}, document: {
            querySelector: (selector) => node(selector), getElementById: node,
            querySelectorAll: () => buttons, addEventListener() {},
        },
        fetch: async (url, options) => { calls.push({ url, options }); return { ok: true, json: async () => ({}) }; },
    });
    vm.runInContext(source, context);
    const run = (code) => vm.runInContext(code, context);
    run(`loadTeamTasks = loadSavedTasks = async () => {}; taskFixture = {
        task_id: 'task/a', team_id: 'team/a', revision: 'revision-a', steps: [{
            purpose: 'Original', reason: ['Reason'], action_detail: 'Type text',
            action_raw: {type: 'type', text: 'Full text\\nsecond line'},
            expected_outcome: 'Visible', observed_outcome: 'Historical',
            test_step_description: 'Context', test_step_indices: [1, 2]
        }]
    }; editExecutionStep(taskFixture, 0);`);
    return { run, node, calls, buttons };
}

test('editor loads every editable field and preserves full action text', () => {
    const h = harness();
    assert.equal(h.node('executionStepEditor').hidden, false);
    assert.equal(h.node('editStepPurpose').value, 'Original');
    assert.equal(h.node('editStepObserved').value, 'Historical');
    assert.equal(JSON.parse(h.node('editStepActions').value).text, 'Full text\nsecond line');
    assert.deepEqual(JSON.parse(h.node('editStepReasons').value), ['Reason']);
    assert.equal(h.node('editStepTestIndices').value, '1, 2');
});

test('save uses captured team and revision and submits all fields', async () => {
    const h = harness();
    h.node('editStepPurpose').value = 'Changed\n<script>literal</script>';
    h.run("selectedTeamId = 'other-team'");
    await h.run('saveExecutionStepEdit({preventDefault() {}})');
    assert.equal(h.calls[0].url, '/api/teams/team%2Fa/tasks/task%2Fa/steps/0');
    const payload = JSON.parse(h.calls[0].options.body);
    assert.equal(payload.purpose, 'Changed\n<script>literal</script>');
    assert.equal(payload.revision, 'revision-a');
    assert.deepEqual(payload.test_step_indices, [1, 2]);
    assert.equal(Object.keys(payload).length, 9);
    assert.equal(h.node('executionStepEditor').hidden, true);
    assert.equal(h.buttons.every((button) => !button.disabled), true);
});

test('invalid JSON or indices do not submit or discard draft', async () => {
    for (const [id, value] of [['editStepActions', '{'], ['editStepActions', '[]'], ['editStepReasons', '[1]'], ['editStepTestIndices', '1,,2'], ['editStepTestIndices', '0']]) {
        const h = harness();
        h.node(id).value = value;
        await h.run('saveExecutionStepEdit({preventDefault() {}})');
        assert.equal(h.calls.length, 0);
        assert.equal(h.node('executionStepEditor').hidden, false);
        assert.equal(h.node(id).value, value);
        assert.ok(h.node('executionStepEditorError').textContent);
    }
});

test('API conflict and validation errors keep draft and restore buttons', async () => {
    for (const status of [409, 422]) {
        const h = harness();
        h.node('editStepExpected').value = 'Unsaved criterion';
        h.run(`fetch = async () => ({ok: false, status: ${status}, json: async () => ({detail: [{loc: ['body', 'action_raw'], msg: 'Invalid action'}]})})`);
        await h.run('saveExecutionStepEdit({preventDefault() {}})');
        assert.equal(h.node('executionStepEditor').hidden, false);
        assert.equal(h.node('editStepExpected').value, 'Unsaved criterion');
        assert.match(h.node('executionStepEditorError').textContent, status === 409 ? /changed since/ : /Invalid action/);
        assert.equal(h.buttons.every((button) => !button.disabled), true);
    }
});

test('pending save prevents duplicate submissions and closing', async () => {
    const h = harness();
    h.run('fetch = () => new Promise(resolve => { finishSave = resolve; })');
    const pending = h.run('saveExecutionStepEdit({preventDefault() {}})');
    assert.equal(h.buttons.every((button) => button.disabled), true);
    h.run('closeExecutionStepEditor()');
    assert.equal(h.node('executionStepEditor').hidden, false);
    await h.run('saveExecutionStepEdit({preventDefault() {}})');
    h.run('finishSave({ok: true, json: async () => ({})})');
    await pending;
    assert.equal(h.node('executionStepEditor').hidden, true);
});

test('cancel closes without sending edits', () => {
    const h = harness();
    h.node('editStepPurpose').value = 'Unsaved';
    h.run('closeExecutionStepEditor()');
    assert.equal(h.node('executionStepEditor').hidden, true);
    assert.equal(h.calls.length, 0);
});
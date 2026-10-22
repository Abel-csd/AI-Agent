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
            innerHTML: '', textContent: '', open: false, checked: false, children: [],
            querySelectorAll() { return []; },
            showModal() { this.open = true; },
            close() { this.open = false; },
            append(...children) { this.children.push(...children); },
            appendChild(child) { this.children.push(child); },
        };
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
    assert.equal(h.node('reportLogContainer').children[0].children[1].textContent, '<script>literal log</script>');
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

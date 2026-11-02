const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');

const frontend = path.join(__dirname, '../frontend');
const html = fs.readFileSync(path.join(frontend, 'index.html'), 'utf8');
const modules = [...html.matchAll(/<link rel="stylesheet" href="\/static\/css\/([^"?]+)\?v=\d+" \/>/g)]
    .map(match => match[1]);

test('all stylesheet modules are loaded once in the intended cascade order', () => {
    // Modal field defaults must follow model sizing and precede page-specific dialogs.
    assert.deepEqual(modules, [
        'base.css', 'components.css', 'layout.css', 'agent.css', 'remote-screen.css',
        'conversation.css', 'execution.css', 'model-manager.css', 'dialogs.css',
        'teams.css', 'reports.css',
    ]);
    const files = fs.readdirSync(path.join(frontend, 'css')).filter(name => name.endsWith('.css'));
    assert.deepEqual([...modules].sort(), files.sort());
});

test('live image cards share the centered width and margins of activity cards', () => {
    const source = fs.readFileSync(path.join(frontend, 'css/conversation.css'), 'utf8');
    assert.match(source, /\.activity-group,\s*\.conversation-transcript > \.ai-image-log\s*\{\s*max-width: 820px;\s*margin: 0 auto 12px;\s*\}/);
    assert.doesNotMatch(source, /\.report-log-container[^{}]*\.ai-image-log/);
});

test('report images use the conversation alignment and center the screenshot itself', () => {
    assert.match(html, /id="reportLogContainer" class="report-log-container conversation-transcript"/);
    const base = fs.readFileSync(path.join(frontend, 'css/base.css'), 'utf8');
    assert.match(base, /\.ai-image-log img\s*\{[^}]*margin: 8px auto 0;/);
});

test('messages outside numbered steps reserve the same rail without double-indenting step bodies', () => {
    const source = fs.readFileSync(path.join(frontend, 'css/conversation.css'), 'utf8');
    assert.match(source, /\.conversation-transcript\s*\{\s*--step-rail-width: 132px;\s*--step-rail-gap: 16px;\s*--step-section-width: 968px;/);
    for (const kind of ['activity-group', 'ai-image-log', 'cost-saving-card']) {
        assert.ok(source.includes(`.conversation-transcript:not(.conversation-step-body) > .${kind}`));
    }
    assert.match(source, /width: calc\(100% - var\(--step-rail-width\) - var\(--step-rail-gap\)\);/);
    assert.match(source, /grid-template-columns: var\(--step-rail-width\) minmax\(0, 820px\);/);
    assert.match(source, /@media \(max-width: 640px\)\s*\{\s*\.conversation-transcript\s*\{\s*--step-rail-width: 80px;\s*--step-rail-gap: 10px;/);
});

test('empty step sections stay hidden until their execution content arrives', () => {
    const source = fs.readFileSync(path.join(frontend, 'css/conversation.css'), 'utf8');
    assert.match(source, /\.conversation-step-section:has\(> \.conversation-step-body:empty\)\s*\{\s*display: none;\s*\}/);
});

test('Markdown tables have readable cells and contained horizontal scrolling', () => {
    const source = fs.readFileSync(path.join(frontend, 'css/conversation.css'), 'utf8');
    assert.match(source, /\.activity-entry > span\.activity-markdown\s*\{[^}]*white-space: normal;/);
    assert.match(source, /\.markdown-table-scroll\s*\{[^}]*max-width: 100%;[^}]*overflow-x: auto;/);
    assert.match(source, /\.activity-markdown table\s*\{[^}]*width: 100%;[^}]*border-collapse: collapse;/);
    assert.match(source, /\.activity-markdown td\s*\{[^}]*border: 1px solid var\(--border-color\);/);
    assert.ok(source.includes('#logContainer .activity-markdown strong'));
    assert.match(source, /\.activity-markdown th\s*\{[^}]*white-space: nowrap;[^}]*overflow-wrap: normal;/);
});

test('stylesheets remain directly loadable and use expanded rule formatting', () => {
    for (const name of modules) {
        const source = fs.readFileSync(path.join(frontend, 'css', name), 'utf8');
        assert.doesNotMatch(source, /@import\b/, `${name} must not add a chained stylesheet request`);
        assert.doesNotMatch(source, /\{[^\n]*\S[^\n]*\}/, `${name} contains a compressed rule`);
        assert.match(source, /^\/\*/, `${name} needs a module responsibility comment`);
    }
});

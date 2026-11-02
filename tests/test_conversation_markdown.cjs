const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../frontend/js/app.js'), 'utf8');
const context = vm.createContext({
    document: { querySelector() { return null; }, getElementById() { return null; }, addEventListener() {} },
});
vm.runInContext(source, context);
const render = message => vm.runInContext(`renderConversationMarkdown(${JSON.stringify(message)})`, context);
const cells = line => JSON.parse(vm.runInContext(`JSON.stringify(markdownTableCells(${JSON.stringify(line)}))`, context));

test('replay summaries render bold titles and semantic four-column tables', () => {
    const html = render('📝 AI says: FINAL_VERDICT: COMPLETE\nOBSERVED_OUTCOME: Desktop visible\n\n' +
        '**Replay test-step summary — PASS**\n\n| Steps | Test step | Actual result | Status |\n' +
        '|---|---|---|---|\n| 1 | Open VS | Start menu opened; VS loaded | PASS |\n' +
        '| 2 | Close VS | Desktop visible | PASS |');
    assert.match(html, /<strong>Replay test-step summary — PASS<\/strong>/);
    assert.match(html, /<th scope="col">Actual result<\/th>/);
    assert.match(html, /<div class="markdown-table-scroll"><table>/);
    assert.equal((html.match(/<th scope=/g) || []).length, 4);
    assert.equal((html.match(/<td>/g) || []).length, 8);
    assert.doesNotMatch(html, /\|---|\*\*Replay/);
});

test('first-run summaries render three-column tables and preserve quoted results', () => {
    const html = render('📝 AI says: FINAL_VERDICT: COMPLETE\n\n**Joy of Bubble Popping — PASS**\n\n' +
        '| Steps | Actual result | Status |\n|---|---|---|\n' +
        '| 1–2 | Opened Edge and loaded URL | PASS |\n' +
        '| 8 | Entered exactly `Nina Test` | PASS |');
    assert.match(html, /<strong>Joy of Bubble Popping — PASS<\/strong>/);
    assert.match(html, /<td>1–2<\/td>/);
    assert.match(html, /<code>Nina Test<\/code>/);
    assert.equal((html.match(/<th scope=/g) || []).length, 3);
    assert.equal((html.match(/<td>/g) || []).length, 6);
});

test('escaped pipes and code pipes stay within the correct table cells', () => {
    assert.deepEqual(cells('| 1 | Nina \\| Test | `a|b` | PASS |'), ['1', 'Nina | Test', '`a|b`', 'PASS']);
    const html = render('| Step | Actual | Status |\n|:---|---:|:---:|\n' +
        '| 1 | C:\\Users\\admin and `a|b` plus Nina \\| Test | PASS |');
    assert.match(html, /C:\\Users\\admin/);
    assert.match(html, /<code>a\|b<\/code>/);
    assert.equal((html.match(/<td>/g) || []).length, 3);
});

test('headings, lists and fenced code render without interpreting code as Markdown', () => {
    const html = render('# Results\n\n- **Passed**\n- `Verified`\n\n3. Next\n4. Finish\n\n' +
        '```html\n<script>alert(1)</script>\n**literal code**\n```');
    assert.match(html, /<h1>Results<\/h1>/);
    assert.match(html, /<ul><li><strong>Passed<\/strong><\/li>/);
    assert.match(html, /<ol start="3"><li>Next<\/li>/);
    assert.match(html, /<pre><code>&lt;script&gt;alert\(1\)&lt;\/script&gt;\n\*\*literal code\*\*<\/code><\/pre>/);
});

test('model HTML and executable links are always literal text', () => {
    const html = render('**Results**\n<img src=x onerror="alert(1)">\n' +
        '[click](javascript:alert(1))\n\n| Step | Actual |\n|---|---|\n' +
        '| 1 | <script>window.hacked=true</script> |');
    assert.match(html, /&lt;img src=x onerror=&quot;alert\(1\)&quot;&gt;/);
    assert.match(html, /&lt;script&gt;window.hacked=true&lt;\/script&gt;/);
    assert.doesNotMatch(html, /<script|<img|<a\b|onerror="|href=/);
});

test('malformed table rows remain readable without discarding their text', () => {
    const html = render('| Step | Actual |\n|---|---|\n| 1 | Ready |\n| malformed | extra | cells |\nAfter table');
    assert.match(html, /<td>Ready<\/td>/);
    assert.match(html, /<p>\| malformed \| extra \| cells \|<br>After table<\/p>/);
});

test('plain messages are not changed or treated as HTML', () => {
    assert.equal(render('Current desktop ready <script>literal</script>'), null);
    assert.equal(render('📝 AI says: CURRENT_STEP: 1'), null);
    assert.equal(render(''), null);
});

// F1 Reopening a saved report must display the server's review and counts.
// F2 A delayed review of A must not mark B, or show a success message on B.
// F3 A successful review of the active report must update both fields.
// F4 Switching to batch results must invalidate the previous single-report view.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require.resolve('../ui.js'), 'utf8').replace(/boot\(\);\s*$/, '');
const saved = {
  reviews: { R26: {status: 'accepted'} },
  review_coverage: {reviewed: 1, total: 3, covered: false},
};

function screen(fetch) {
  const ctx = vm.createContext({
    window: {ScheduleCandidate: require('../schedule-candidate.js')},
    location: {search: ''}, URLSearchParams, encodeURIComponent,
    document: {getElementById: () => ({})},
  });
  vm.runInContext(source + '\nglobalThis.uiState = state;', ctx);
  ctx.jsonFetch = fetch;
  ctx.renderReportHistory = () => {};
  ctx.renderReport = data => { ctx.uiState.currentReportData = data; };
  ctx.toast = () => { ctx.notified = true; };
  return ctx;
}

test('F1 reload uses current reviews rather than the original audit snapshot', async () => {
  const page = screen(async () => ({id: 'A', result: {reviews: {}, review_coverage: {}}, ...saved}));
  await page.loadReport('A');
  const current = page.uiState.currentReportData;
  assert.equal(current.report_id, 'A');
  assert.equal(current.reviews.R26?.status, 'accepted');
  assert.equal(current.review_coverage.reviewed, 1);
});

test('F2 switching reports while saving leaves the new report untouched', async () => {
  const page = screen(async () => saved);
  page.uiState.currentReportData = {report_id: 'A'};
  const pending = page.reviewFinding('A', 'R26', 'accepted');
  page.uiState.currentReportData = {report_id: 'B'};
  await pending;
  assert.deepEqual(page.uiState.currentReportData, {report_id: 'B'});
  assert.ok(!page.notified);
});

test('F3 saved decisions and coverage are visible on the active report', async () => {
  const page = screen(async () => saved);
  page.uiState.currentReportData = {report_id: 'A'};
  await page.reviewFinding('A', 'R26', 'accepted');
  assert.deepEqual(page.uiState.currentReportData, {report_id: 'A', ...saved});
  assert.ok(page.notified);
});

test('F4 a late review cannot replace batch results with the previous report', async () => {
  const page = screen(async () => saved);
  const result = {classList: {add() {}, remove() {}}};
  page.document.getElementById = () => result;
  page.renderReport = () => assert.fail('batch view replaced by a stale single report');
  page.uiState.currentReportData = {report_id: 'A'};
  const pending = page.reviewFinding('A', 'R26', 'accepted');
  page.renderReportBatch({batch_id: 'B', items: []});
  await pending;
  assert.match(result.innerHTML, /批量审核/);
  assert.equal(page.uiState.currentReportData, null);
  assert.ok(!page.notified);
});

test('F4 a slow history request cannot replace the latest selection', async () => {
  let release;
  const page = screen(url => url.endsWith('/B') ? {id: 'B'} : new Promise(resolve => { release = resolve; }));
  const slow = page.loadReport('A');
  await page.loadReport('B');
  release({id: 'A'});
  await slow;
  assert.equal(page.uiState.currentReportData.report_id, 'B');
});

test('F3 a cancelled task ignores an older poll and exposes a retry', async () => {
  const id = 'task_20261220000000_1234abcd';
  const task = {id, kind: 'report_audit', created_by: 'self', file_name: 'A.docx'};
  let release;
  const slow = new Promise(resolve => { release = resolve; });
  const results = [slow, {}, {...task, status: 'cancelled'}];
  const page = screen(() => results.shift());
  page.uiState.me = {username: 'self'};
  const nodes = {};
  page.document.getElementById = key => nodes[key] ??= {classList: {remove() {}}};
  const pending = page.watchReportJob(id, 0);
  await page.watchReportJob(id, 0, 'cancel');
  release({...task, status: 'succeeded', result: {report_id: 'old'}});
  await pending;
  assert.equal(nodes.reportJobAction.textContent, '重试审核');
  assert.equal(nodes.auditBtn.disabled, false);
  assert.ok(!page.uiState.currentReportData);
});

test('F2 permission loss clears the resume marker and hides the old job', async () => {
  const page = screen(async () => { throw Object.assign(new Error(), {statusCode: 404}); });
  page.uiState.me = {username: 'self'};
  const markers = new Map();
  page.sessionStorage = {setItem: (k, v) => markers.set(k, v), removeItem: k => markers.delete(k)};
  const hidden = new Set();
  const nodes = {};
  page.document.getElementById = key => nodes[key] ??= {classList: {
    remove() {}, add: cls => { if (cls === 'hidden') hidden.add(key); },
  }};
  await page.watchReportJob('task_20261220000000_1234abcd', 0);
  assert.equal(markers.size, 0);
  assert.ok(hidden.has('reportJob'));
  assert.equal(nodes.auditBtn.disabled, false);
});

test('F1 a paused poll keeps submission locked until the job is resolved', async () => {
  const page = screen(async () => { throw new Error('offline'); });
  page.uiState.me = {username: 'self'};
  const nodes = {};
  page.document.getElementById = key => nodes[key] ??= {classList: {remove() {}}};
  await page.watchReportJob('task_20261220000000_1234abcd', 0);
  assert.equal(nodes.reportJobAction.textContent, '恢复进度');
  assert.equal(nodes.auditBtn.disabled, true);
});

test('F3 previous job refresh cannot restore the list after permission loss', async () => {
  let resolve;
  const data = new Promise(done => { resolve = done; });
  const page = screen(() => data);
  page.uiState.me = {username: 'self'};
  const nodes = {};
  page.document.getElementById = key => nodes[key] ??= {value: 'all', replaceChildren() {}};
  const first = page.refreshAuditJobs();
  page.jsonFetch = async () => { throw Object.assign(new Error(), {statusCode: 403}); };
  await page.refreshAuditJobs();
  resolve({tasks: []});
  await first;
  assert.equal(nodes.auditJobNotice.textContent, '无权查看任务');
});

test('F3 another task cannot replace an active submission', () => {
  const page = screen(() => assert.fail('unexpected request'));
  const nodes = {auditBtn: {disabled: true}, auditJobNotice: {}};
  page.document.getElementById = id => nodes[id];
  page.watchReportJob = () => assert.fail('stole a pending submission');
  for (const status of ['queued', 'running', 'failed', 'cancelled']) page.openAuditJob({status});
  assert.match(nodes.auditJobNotice.textContent, /当前审核/);
});

test('F5 a truncated semantic review is labelled incomplete', () => {
  const page = screen();
  const html = page.renderStage2Strip({semantic: {status: 'ok', truncated: true, submitted_chars: 12, total_chars: 36}});
  assert.match(html, /语义部分覆盖/);
  assert.match(html, /12\/36/);
  assert.doesNotMatch(html, /语义已运行/);
});

test('F3 a noncontiguous selection remains partial in the workbench', () => {
  const html = screen().renderStage2Strip({semantic: {
    status: 'ok', truncated: true, excerpted: true, submitted_chars: 44, total_chars: 812,
  }});
  assert.match(html, /已摘录送审 44\/812 字符，请复核其余内容/);
  assert.match(html, /部分覆盖/);
});

test('segmented review flags cross-section checks and interrupted calls', () => {
  const render = screen().renderStage2Strip;
  const data = {status: 'ok', segments: 3, submitted_chars: 300, total_chars: 300};
  assert.match(render({semantic: data}), /3 段.*跨段/);
  assert.match(render({semantic: {...data, truncated: true, reason: 'segment_failed'}}), /分段失败.*300\/300/);
});

test('verified negative carries a review reminder without a false defect', () => {
  const html = screen().renderStage2Strip({semantic: {status: 'ok', verified_negative: true}});
  assert.match(html, /原判定一致/);
  assert.match(html, /复核/);
  assert.match(html, /pill warn/);
});

// F10 Review edits must use row-specific selectors, never a CSS selector as an ID.
test('quote confirmation reads the edited row, preserving source and excluding price', () => {
  const page = screen();
  page.document.getElementById = () => null;
  const rows = [{quantity: ' 3 ', item_name: '振动'}, {quantity: '2', item_name: '冲击试验'}];
  page.document.querySelector = selector => {
    const [, index, field] = selector.match(/^#quoteParseReview \[data-parse-index="(\d+)"\]\[data-parse-field="(\w+)"\]$/);
    return {value: rows[index][field] ?? '件'};
  };
  vm.runInContext('parsedQuoteReview = {lines:[{source_row:2},{source_row:5,unit_price:777}]}', page);
  const edits = page.collectQuoteParseEdits();
  assert.equal(edits[0].quantity, 3);
  assert.equal(edits[1].quantity, 2);
  assert.equal(edits[1].source_row, 5);
  assert.equal(edits[1].item_name, '冲击试验');
  assert.ok(!('unit_price' in edits[1]));
  rows[1].quantity = '0';
  assert.throws(() => page.collectQuoteParseEdits(), /第 2 行数量/);
  rows[1].quantity = '';
  assert.equal(page.collectQuoteParseEdits()[1].quantity, null);
});

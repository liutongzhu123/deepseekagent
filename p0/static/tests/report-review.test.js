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

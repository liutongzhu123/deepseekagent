const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require.resolve('../ui.js'), 'utf8').replace(/boot\(\);\s*$/, '');

const html = fs.readFileSync(require.resolve('../index.html'), 'utf8');

function workbench(permissions) {
  const elements = {};
  function get(id) {
    const classes = new Set();
    return elements[id] ??= { id, classList: {
      toggle: (key, on) => on ? classes.add(key) : classes.delete(key),
      remove: key => classes.delete(key),
      contains: key => classes.has(key),
    }};
  }
  const tabs = ['report', 'quote'].map(tab => Object.assign(get(tab), {dataset: {tab}}));
  const selectors = {'.nav-item': tabs, '.panel': tabs.map(t => get('panel-' + t.id))};
  const calls = [];
  const context = vm.createContext({
    window: {ScheduleCandidate: require('../schedule-candidate.js')},
    history: {replaceState() {}}, location: {search: '', pathname: '/p0/'}, URLSearchParams,
    document: {
      getElementById(id) {
        assert.ok(html.includes('id="' + id + '"'), 'missing element ' + id);
        return get(id);
      },
      querySelectorAll: key => selectors[key] || [],
    },
    permissions, calls,
  });
  vm.runInContext(source + `
    state.me = {permissions};
    loadModuleConfig = () => calls.push('config');
    loadReports = loadReportInputs = loadQuotes = loadMyQuoteInquiries = async () => calls.push('business');
    applyRoleUi();
    applyNavigationPermissions();
  `, context);
  return {calls, open: context.switchTab, hidden: id => get(id).classList.contains('hidden')};
}

// F1: managers lose both navigation and deep links if visibility requires operating rights.
test('configuration-only users reach both modules without reading business records', () => {
  const ui = workbench(['config:manage:report', 'config:manage:quote', 'config:read', 'rules:read', 'user:manage']);
  for (const tab of ['report', 'quote']) {
    assert.equal(ui.hidden(tab), false, tab);
    ui.open(tab);
    assert.equal(ui.hidden('panel-' + tab), false, tab);
    assert.equal(ui.hidden(tab + 'RoleNotice'), false);
  }
  for (const card of ['reportWorkArea', 'reportInputsCard', 'reportHistoryCard', 'reportUploadCard', 'quoteUploadCard', 'quoteHistoryCard']) {
    assert.equal(ui.hidden(card), true, card);
  }
  assert.deepEqual(ui.calls, ['config', 'config']);
});

// F2: access to one configuration must never imply access to the other module.
test('module grants are independent and generic readers get neither entry', () => {
  for (const tab of ['report', 'quote']) {
    const ui = workbench(['config:manage:' + tab]);
    assert.equal(ui.hidden(tab), false);
    assert.equal(ui.hidden(tab === 'report' ? 'quote' : 'report'), true);
    assert.equal(workbench(['config:read']).hidden(tab), true);
  }
});

test('business operators keep their tools and read-only users cannot upload', () => {
  const ui = workbench(['report:audit', 'report:read', 'quote:generate']);
  for (const tab of ['report', 'quote']) {
    assert.equal(ui.hidden(tab), false);
    assert.equal(ui.hidden(tab + 'UploadCard'), false);
    ui.open(tab);
  }
  assert.equal(ui.calls.filter(call => call === 'business').length, 4);
  const reader = workbench(['report:read']);
  assert.equal(reader.hidden('reportInputsCard'), false);
  assert.equal(reader.hidden('reportUploadCard'), true);
});

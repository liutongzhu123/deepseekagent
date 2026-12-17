const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require.resolve('../ui.js'), 'utf8').replace(/boot\(\);\s*$/, '');
const html = fs.readFileSync(require.resolve('../index.html'), 'utf8');
const views = Array.from(html.matchAll(/data-admin-view="([^"]+)"/g), m => m[1]);

function workspace(permissions) {
  const context = vm.createContext({
    window: {ScheduleCandidate: require('../schedule-candidate.js')},
    location: {search: ''}, URLSearchParams, permissions,
  });
  vm.runInContext(source + '\nstate.me = {permissions};', context);
  return context;
}

// F1: regrouping must not drop an entry or leave two paths to the same view.
test('workspace keeps eleven unique tools in three labelled groups', () => {
  const groups = [...html.matchAll(/role="group" aria-label="([^"]+)" data-workspace-group([\s\S]*?)<\/section>/g)];
  assert.deepEqual(groups.map(m => [m[1], (m[2].match(/data-admin-view=/g) || []).length]),
    [['客户业务', 4], ['基础资料', 4], ['系统管理', 3]]);
  assert.equal(new Set(views).size, 11);
  assert.match(html, /id="workspacePicker"/);
});

// F2: a broad account-management permission must not enable manager-only queues.
test('administrators can review registrations but not take business-manager work', () => {
  const ui = workspace(['user:manage','audit:read','config:read','crm:base:manage','customer-service:registration:review']);
  assert.deepEqual(views.filter(v => !ui.canOpenWorkspaceView(v)), ['quote-inquiries','orders','conversations']);
  assert.equal(ui.resolveWorkspaceView('orders'), 'users');
  assert.equal(ui.resolveWorkspaceView('registrations'), 'registrations');
});

// F3: refresh or a return from another tab must respect permitted non-default views.
test('restores authorized service queues, falls back safely for invalid links', () => {
  const ui = workspace(['crm:prices:manage','customer-service:order:review',
    'customer-service:conversation:manage','customer-service:quote:manage']);
  for (const view of ['orders','conversations','quote-inquiries','crm-prices']) {
    assert.equal(ui.resolveWorkspaceView(view), view);
  }
  for (const view of ['config','users','audit','toString','unknown',null]) {
    assert.equal(ui.resolveWorkspaceView(view), 'orders');
  }
  assert.equal(workspace(['schedule:manage']).resolveWorkspaceView('users'), 'crm-schedules');
  assert.equal(workspace([]).resolveWorkspaceView('config'), undefined);
});

// F4: disabled queues must not be opened via deep links, or grant access when enabled.
test('manager skips disabled queues and uses an available tool instead', () => {
  const ui = workspace(['crm:prices:manage','customer-service:order:review','customer-service:quote:manage']);
  vm.runInContext("state.workspaceQueues = {orders:false, 'quote-inquiries':false, registrations:true}", ui);
  assert.equal(ui.resolveWorkspaceView('orders'), 'crm-prices');
  assert.equal(ui.resolveWorkspaceView('registrations'), 'crm-prices');
  assert.equal(ui.workspaceAccess('orders').reason, '当前环境未启用此演示');
  vm.runInContext("state.workspaceQueues['quote-inquiries'] = true", ui);
  assert.equal(ui.resolveWorkspaceView('orders'), 'quote-inquiries');
  assert.equal(ui.workspaceAccess('quote-inquiries').reason, '');
});

test('queue status and role locks are distinct and never hide unrelated tools', () => {
  const ui = workspace(['user:manage','customer-service:registration:review']);
  vm.runInContext('state.workspaceQueues = {registrations:false, orders:true}', ui);
  assert.equal(ui.workspaceAccess('orders').reason, '需使用业务经理账号');
  assert.equal(ui.workspaceAccess('registrations').visible, true);
  assert.equal(ui.resolveWorkspaceView('registrations'), 'users');
  assert.equal(ui.workspaceAccess('crm-prices').visible, false);
});

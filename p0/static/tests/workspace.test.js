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

// F1: an order confirmation must never be selectable on a registration.
// Each queue needs exactly the states it can display, including registration drafts.
for (const [id, labels] of Object.entries({
  registration: 'REGISTRATION', order: 'ORDER', conversation: 'CONVERSATION', quoteInquiry: 'QUOTE_INQUIRY',
})) {
  test(id + ' filter includes precisely its own queue states', () => {
    const options = html.split('id="' + id + 'StatusFilter"')[1].split('</select>')[0];
    const values = Array.from(options.matchAll(/<option value="([^"]*)"/g), m => m[1]);
    const states = vm.runInContext('Object.keys(' + labels + '_STATUS_LABELS)', workspace([]));
    assert.deepEqual(values.sort(), ['', ...states].sort());
    if (id === 'order') assert.match(options, /value="approved">待客户确认/);
  });
}

// F2: the assignee dialog must match the server's role and project checks.
test('conversation and inquiry transfers request an eligible manager', async () => {
  const ui = workspace([]);
  ui.sessionStorage = {getItem: () => null};
  vm.runInContext("state.me.username = 'demo-manager'", ui);
  const prompts = [];
  ui.window.prompt = message => {
    prompts.push(message);
    return message.includes('原因') ? '演示转交' : null;
  };
  await ui.handleCustomerConversationAction({dataset:{conversationId:'demo',conversationAction:'assign'}});
  assert.match(prompts.at(-1), /启用中的业务经理账号/);
  prompts.length = 0;
  await ui.handleCustomerQuoteInquiryAction({dataset:{inquiryId:'demo',inquiryAction:'assign'}});
  assert.match(prompts.at(-1), /项目授权.*业务经理账号/);
});

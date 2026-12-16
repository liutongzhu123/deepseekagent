const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const page = fs.readFileSync(require.resolve('../login.html'), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

async function login(next) {
  let submit, result;
  const field = {value: '', addEventListener: (_, handler) => { submit = handler; }};
  const location = {search: '?next=' + encodeURIComponent(next), replace: url => { result = url; }};
  vm.runInNewContext(script, {
    location, window: {location}, URLSearchParams,
    document: {getElementById: () => field},
    fetch: async () => ({ok: true, json: async () => ({})}),
  });
  await submit({preventDefault() {}});
  return result;
}

test('F1: password login returns to the selected module under the current mount', async () => {
  for (const tab of ['report', 'quote', 'standards', 'knowledge', 'admin']) {
    assert.equal(await login('/?tab=' + tab), './?tab=' + tab);
  }
});

test('F2: return navigation never copies arbitrary paths or additional parameters', async () => {
  for (const next of ['/', '/?tab=other', 'https://example.org/', '/?tab=report&other=value', '/other']) {
    assert.equal(await login(next), './');
  }
});

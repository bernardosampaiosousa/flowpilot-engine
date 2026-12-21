const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

function dashboard() {
  const nodes = new Map();
  const get = id => {
    if (!nodes.has(id)) nodes.set(id, { textContent: '', value: '', addEventListener() {}, replaceChildren() {} });
    return nodes.get(id);
  };
  const context = vm.createContext({
    document: { getElementById: get },
    URLSearchParams,
    AbortSignal,
    fetch: () => new Promise(() => {}),
    setInterval() {},
  });
  vm.runInContext(fs.readFileSync('flowpilot/dashboard/app.js', 'utf8'), context);
  return { context, get };
}

test('usage renders small costs and partial coverage', () => {
  const { context, get } = dashboard();
  vm.runInContext('renderUsage({attempts: 3, attempts_with_tokens: 2, attempts_with_cost: 1, input_tokens: 1200, output_tokens: 40, estimated_cost_nanos: 90000})', context);
  assert.equal(get('usage-input').textContent, '1,200');
  assert.equal(get('usage-cost').textContent, '$0.00009');
  assert.match(get('usage-coverage').textContent, /2\/3 attempts/);
});

test('unknown values are not displayed as zero and clearing removes old data', () => {
  const { context, get } = dashboard();
  vm.runInContext('renderUsage({attempts: 0, input_tokens: null, output_tokens: null, estimated_cost_nanos: null})', context);
  assert.equal(get('usage-attempts').textContent, '0');
  assert.equal(get('usage-cost').textContent, '—');
  assert.match(get('usage-coverage').textContent, /No recorded model attempts/);
  vm.runInContext('clearData()', context);
  assert.equal(get('usage-attempts').textContent, '—');
  assert.equal(get('usage-coverage').textContent, 'Usage not loaded.');
});

test('account sign-in uses a bearer token and sign-out clears private data', async () => {
  const nodes = new Map();
  const handlers = new Map();
  const requests = [];
  const get = id => {
    if (!nodes.has(id)) nodes.set(id, {
      textContent: '', value: '', hidden: true,
      addEventListener(name, fn) { handlers.set(id + ':' + name, fn); },
      replaceChildren() {}
    });
    return nodes.get(id);
  };
  const context = vm.createContext({
    document: {getElementById: get},
    URLSearchParams, AbortSignal, setInterval() {},
    async fetch(path, options) {
      requests.push({path, options});
      if (path === '/v1/auth-mode') return {ok: true, json: async () => ({mode: 'accounts', sharedKeyRequired: false})};
      if (path === '/auth/login') return {ok: true, json: async () => ({access_token: 'test-token'})};
      if (path === '/auth/logout') return {ok: true, status: 204};
      if (path.startsWith('/v1/overview')) return {ok: true, json: async () => ({
        total: 1, counts: {queued: 1, running: 0, succeeded: 0, failed: 0}, jobs: []
      })};
      return {ok: true, json: async () => ({attempts: 0, input_tokens: null, output_tokens: null, estimated_cost_nanos: null})};
    },
  });
  vm.runInContext(fs.readFileSync('flowpilot/dashboard/app.js', 'utf8'), context);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(get('account-access').hidden, false);
  assert.equal(get('shared-access').hidden, true);
  get('email').value = 'demo@example.com';
  get('password').value = 'synthetic-password';
  await handlers.get('account-access:submit')({preventDefault() {}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(get('password').value, '');
  assert.equal(get('total').textContent, 1);
  assert.equal(requests.find(r => r.path.startsWith('/v1/overview')).options.headers.Authorization, 'Bearer test-token');
  await handlers.get('sign-out:click')();
  assert.equal(requests.find(r => r.path === '/auth/logout').options.headers.Authorization, 'Bearer test-token');
  assert.equal(get('total').textContent, '—');
  assert.equal(get('account-access').hidden, false);
  assert.equal(vm.runInContext('token', context), '');
});

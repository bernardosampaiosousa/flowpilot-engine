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

'use strict';

const byId = id => document.getElementById(id);
const states = ['queued', 'running', 'succeeded', 'failed'];
let key = '';
let token = '';
let mode = null;
let revision = 0;
let pending = false;
let rerun = false;

const integerFormat = new Intl.NumberFormat('en-US');
const costFormat = new Intl.NumberFormat('en-US', {
  style: 'currency', currency: 'USD', minimumFractionDigits: 2, maximumFractionDigits: 9
});

function clearUsage(message = 'Usage not loaded.') {
  for (const name of ['attempts', 'input', 'output', 'cost']) {
    byId('usage-' + name).textContent = '—';
  }
  byId('usage-coverage').textContent = message;
}

function renderUsage(data) {
  byId('usage-attempts').textContent = integerFormat.format(data.attempts);
  const tokens = value => value == null ? '—' : integerFormat.format(value);
  byId('usage-input').textContent = tokens(data.input_tokens);
  byId('usage-output').textContent = tokens(data.output_tokens);
  byId('usage-cost').textContent = data.estimated_cost_nanos == null
    ? '—' : costFormat.format(data.estimated_cost_nanos / 1e9);
  byId('usage-coverage').textContent = data.attempts === 0
    ? 'No recorded model attempts. Local rules do not consume API tokens.'
    : `Complete token counts: ${data.attempts_with_tokens}/${data.attempts} attempts. Cost estimates: ${data.attempts_with_cost}/${data.attempts}. Totals include known values only; not a provider invoice.`;
}

function clearData() {
  clearUsage();
  for (const name of ['total', ...states]) byId(name).textContent = '—';
  byId('jobs').replaceChildren();
  byId('empty').hidden = true;
}

function render(data) {
  byId('total').textContent = data.total;
  for (const name of states) byId(name).textContent = data.counts[name];
  const rows = data.jobs.map(job => {
    const row = document.createElement('tr');
    for (const [index, value] of [job.id, job.status, job.attempts, job.queue, job.mode].entries()) {
      const cell = document.createElement('td');
      if (index === 1) {
        const badge = document.createElement('span');
        badge.className = 'state';
        if (states.includes(value)) badge.classList.add(value);
        badge.textContent = value;
        cell.append(badge);
      } else {
        cell.textContent = value ?? '—';
      }
      row.append(cell);
    }
    return row;
  });
  byId('jobs').replaceChildren(...rows);
  byId('empty').hidden = rows.length !== 0;
}

async function refresh() {
  if (mode === null || (mode === "accounts" && !token)) return;
  if (pending) { rerun = true; return; }
  pending = true;
  const current = revision;
  const query = new URLSearchParams({limit: '25'});
  if (byId('filter').value) query.set('status', byId('filter').value);
  try {
    const request = path => fetch(path, {
      headers: token ? {Authorization: 'Bearer ' + token} : key ? {'X-API-Key': key} : {},
      cache: 'no-store',
      signal: AbortSignal.timeout(8000)
    });
    const [overview, usage] = await Promise.allSettled([
      request('/v1/overview?' + query),
      request('/v1/usage')
    ]);
    if (current !== revision) return;
    if ([overview, usage].some(item => item.status === 'fulfilled' && item.value.status === 401)) {
      clearData();
      if (mode === 'accounts') {
        showSession('', '');
        byId('notice').textContent = 'Session expired. Please sign in again.';
      } else {
        byId('notice').textContent = 'Enter a valid API key to view jobs.';
      }
      return;
    }
    if (overview.status !== 'fulfilled' || !overview.value.ok) throw new Error('Request failed');
    const data = await overview.value.json();
    let usageData = null;
    if (usage.status === 'fulfilled' && usage.value.ok) {
      try { usageData = await usage.value.json(); } catch { /* Queue data is still useful. */ }
    }
    if (current !== revision) return;
    render(data);
    if (usageData) renderUsage(usageData);
    else clearUsage('Model usage unavailable. Try refreshing.');
    byId('notice').textContent = 'Last refreshed: ' + new Date().toLocaleTimeString();
  } catch {
    if (current === revision) {
      clearData();
      byId('notice').textContent = 'Queue unavailable. Check the API and try again.';
    }
  } finally {
    pending = false;
    if (rerun) { rerun = false; void refresh(); }
  }
}

function showSession(nextToken, email) {
  token = nextToken;
  revision++;
  clearData();
  byId('account-access').hidden = Boolean(token);
  byId('account-session').hidden = !token;
  byId('account-email').textContent = email;
}

byId('account-access').addEventListener('submit', async event => {
  event.preventDefault();
  const email = byId('email').value.trim();
  const password = byId('password').value;
  byId('password').value = '';
  byId('sign-in').disabled = true;
  byId('notice').textContent = 'Signing in…';
  try {
    const response = await fetch('/auth/login', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({email, password}),
      cache: 'no-store',
      signal: AbortSignal.timeout(8000)
    });
    if (!response.ok) throw new Error('Sign-in failed');
    const data = await response.json();
    showSession(data.access_token, email);
    void refresh();
  } catch {
    byId('notice').textContent = 'Unable to sign in. Check your credentials and try again.';
  } finally {
    byId('sign-in').disabled = false;
  }
});

byId('sign-out').addEventListener('click', async () => {
  const previous = token;
  showSession('', '');
  const signedOutRevision = revision;
  byId('notice').textContent = 'Signed out.';
  try {
    const response = await fetch('/auth/logout', {
      method: 'POST', headers: {Authorization: 'Bearer ' + previous},
      cache: 'no-store', signal: AbortSignal.timeout(8000)
    });
    if (!response.ok) throw new Error('Logout failed');
  } catch {
    if (revision === signedOutRevision) {
      byId('notice').textContent = 'Signed out locally. Server revocation could not be confirmed.';
    }
  }
});

async function initialize() {
  try {
    const response = await fetch('/v1/auth-mode', {cache: 'no-store', signal: AbortSignal.timeout(8000)});
    if (!response.ok) throw new Error('Mode unavailable');
    const config = await response.json();
    mode = config.mode;
    byId('shared-access').hidden = mode !== 'local' || !config.sharedKeyRequired;
    byId('account-access').hidden = mode !== 'accounts';
    if (mode === 'accounts') byId('notice').textContent = 'Sign in to view your jobs.';
    else void refresh();
  } catch {
    byId('notice').textContent = 'Unable to load authentication settings. Reload to try again.';
  }
}

byId('connect').addEventListener('click', () => {
  key = byId('key').value;
  byId('key').value = '';
  revision++;
  clearData();
  void refresh();
});
byId('filter').addEventListener('change', () => {
  revision++;
  clearData();
  void refresh();
});
byId('refresh').addEventListener('click', () => void refresh());
void initialize();
setInterval(() => { if (!document.hidden) void refresh(); }, 5000);

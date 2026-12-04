'use strict';

const byId = id => document.getElementById(id);
const states = ['queued', 'running', 'succeeded', 'failed'];
let key = '';
let revision = 0;
let pending = false;
let rerun = false;

function clearData() {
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
  if (pending) { rerun = true; return; }
  pending = true;
  const current = revision;
  const query = new URLSearchParams({limit: '25'});
  if (byId('filter').value) query.set('status', byId('filter').value);
  try {
    const response = await fetch('/v1/overview?' + query, {
      headers: key ? {'X-API-Key': key} : {},
      cache: 'no-store',
      signal: AbortSignal.timeout(8000)
    });
    if (current !== revision) return;
    if (response.status === 401) {
      clearData();
      byId('notice').textContent = 'Enter a valid API key to view jobs.';
      return;
    }
    if (!response.ok) throw new Error('Request failed');
    const data = await response.json();
    if (current !== revision) return;
    render(data);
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
void refresh();
setInterval(() => { if (!document.hidden) void refresh(); }, 5000);

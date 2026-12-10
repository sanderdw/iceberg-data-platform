'use strict';
// The Maintenance page over the REST API: table health of your teams' databases, their Apache Polaris policies
// and runs.
// Agents do the same through the MCP server; the server checks every permission again.
// Getting started, in the account menu: this extension's page in the platform's documentation.
const GUIDE = 'https://sanderdw.github.io/iceberg-data-platform/maintenance/';
const $ = selector => document.querySelector(selector);
const ENVIRONMENTS = ['development', 'acceptance', 'production'];
const LABELS = {development: 'Development', acceptance: 'Acceptance', production: 'Production'};
const WRITERS = ['writer', 'admin', 'bucket-admin'];
const ADMINS = ['admin', 'bucket-admin'];
const ACTIVE = new Set(['queued', 'running']);
// Every run status of the platform's extensions; Maintenance itself never reports incomplete.
const RUN_STATUSES = new Set(['queued', 'running', 'success', 'incomplete', 'partial', 'failed', 'error', 'cancelled']);
// The most table health one request returns; the response's total says how many there are.
const TABLE_LIMIT = 5000;
const STATES = {healthy: 'Healthy', attention: 'Needs attention', failed: 'Failed', 'no-policy': 'No policy', excluded: 'Excluded'};
const STATE_CLASS = {healthy: 'healthy', attention: 'attention', failed: 'failed', 'no-policy': 'idle', excluded: 'idle'};
const MODES = {inspect: 'Health check', 'dry-run': 'Dry run', maintain: 'Maintenance'};
const OPERATIONS = {
  compaction: 'Compact data files', danglingDeletes: 'Remove dangling deletes', rewriteManifests: 'Rewrite manifests',
  orphanFiles: 'Remove orphan files', expireSnapshots: 'Expire snapshots', deadline: 'Time limit',
};
// The four Polaris system policy types, in the order a run applies them.
const TYPES = {
  dataCompaction: 'Compact data files', metadataCompaction: 'Rewrite manifests', orphanFileRemoval: 'Remove orphan files',
  snapshotExpiry: 'Expire snapshots',
};
const POLARIS_TYPES = {dataCompaction: 'system.data-compaction', metadataCompaction: 'system.metadata-compaction',
  orphanFileRemoval: 'system.orphan-file-removal', snapshotExpiry: 'system.snapshot-expiry'};
const ATTACHED = {catalog: 'the database', namespace: 'its namespace', table: 'the table'};
const MB = 1048576;
const ACTION_CLASS = {done: 'done', planned: 'planned', skipped: 'idle', off: 'idle', failed: 'failed'};
const SEEN_BY = {inspect: 'health check', 'dry run': 'dry run', maintain: 'maintenance'};
const BUCKETS = ['<1 MB', '1–4', '4–16', '16–64', '64–128', '128–256', '>256 MB'];
const CRON_PRESETS = [['Nightly 02:00', '0 2 * * *'], ['Every 6 hours', '0 */6 * * *'], ['Sundays 03:00', '0 3 * * 0']];
const number = new Intl.NumberFormat();
let me = null, route = {}, poller = null, flash = null, renderToken = 0;
// What a page redraws after an environment is enabled or disabled from a notice; by default the whole page.
let environmentChanged = null;
// Polling: whether this render is a poll, whether a poll waits for a hidden tab, whether a form on the page was edited,
// the last run status seen, and whether the page has been drawn once.
let polling = false, pollDue = false, edited = false, watched = {}, arrived = false;

function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key === 'value') node.value = value;
    // The page's CSP refuses style attributes; CSSOM properties are allowed.
    else if (key === 'style') for (const rule of value.split(';')) { const [k, ...v] = rule.split(':'); if (k.trim()) node.style.setProperty(k.trim(), v.join(':').trim()); }
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat()) if (child !== null && child !== undefined && child !== false) node.append(child);
  return node;
}
// replaceChildren would print "null" for skipped optional parts.
function fill(parent, ...children) { parent.replaceChildren(...children.flat().filter(c => c !== null && c !== undefined && c !== false)); }

async function api(path, options = {}) {
  const write = options.method && options.method !== 'GET';
  const response = await fetch(`/api/v1${path}`, {
    ...options, credentials: 'same-origin',
    headers: {...(options.body ? {'Content-Type': 'application/json'} : {}), ...(write ? {'X-Iceberg-Maintenance': '1'} : {})},
  });
  const body = response.headers.get('content-type')?.includes('json') ? await response.json() : {};
  if (response.status === 401) { showSignin(); throw Object.assign(new Error(body.error || 'Sign in to continue.'), {signin: true}); }
  if (!response.ok) throw Object.assign(new Error(body.error || `Request failed (${response.status}).`), {code: body.code, detail: body.detail});
  return body;
}
const send = (path, method, body) => api(path, {method, body: body === undefined ? undefined : JSON.stringify(body)});

// Formatting. The API's times are RFC 3339 strings in UTC, such as 2026-11-24T09:15:02.123Z.
function when(value) {
  if (!value) return '—';
  const date = new Date(value), diff = (Date.now() - date) / 1000, ahead = diff < 0, d = Math.abs(diff);
  const text = d < 60 ? (ahead ? 'in a moment' : 'just now') : d < 3600 ? `${Math.round(d / 60)} min` : d < 86400 ? `${Math.round(d / 3600)} h` : null;
  if (!text) return date.toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'});
  return d < 60 ? text : ahead ? `in ${text}` : `${text} ago`;
}
function time(value) {
  return h('time', {datetime: value || null,
                    title: value ? new Date(value).toLocaleString(undefined, {dateStyle: 'full', timeStyle: 'long'}) : null,
                    text: when(value)});
}
function age(ms) {
  if (!ms) return '—';
  const hours = (Date.now() - ms) / 3600000;
  return hours < 1 ? `${Math.max(1, Math.round(hours * 60))} min` : hours < 48 ? `${Math.round(hours)} h` : `${Math.round(hours / 24)} d`;
}
function duration(run) {
  if (!run.startedAt) return '—';
  const s = Math.max(0, Math.round(((run.finishedAt ? Date.parse(run.finishedAt) : Date.now()) - Date.parse(run.startedAt)) / 1000));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${s % 60} s`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
}
function bytes(b) {
  if (!b) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.min(units.length - 1, Math.floor(Math.log(b) / Math.log(1024)));
  return `${(b / 1024 ** i).toFixed(i ? 1 : 0)} ${units[i]}`;
}
function days(value) { return value === 1 ? '1 day' : `${value} days`; }
// A status colours its dot and its words (design-system.css): success, warning, fail, or grey for the rest.
const TONES = {success: 'success', done: 'success', healthy: 'success', queued: 'warning', running: 'warning', attention: 'warning',
  partial: 'warning', incomplete: 'warning', failed: 'fail', error: 'fail'};
const STATUS_LABELS = {success: 'Succeeded', cancelled: 'Stopped'};
function statusLabel(status) { return STATUS_LABELS[status] || (status ? status[0].toUpperCase() + status.slice(1) : ''); }
function chip(status, label) {
  const tone = TONES[status] || 'idle';
  return h('span', {class: `chip ${tone}`}, h('i', {class: `status-dot ${tone}`, 'aria-hidden': 'true'}), label || statusLabel(status));
}
function runChip(status) { return chip(RUN_STATUSES.has(status) ? status : 'idle', statusLabel(status)); }
function stateChip(state) { return chip(STATE_CLASS[state] || 'idle', STATES[state] || state); }
function teamName(id) { return (me?.memberships.find(m => m.team === id) || {}).teamName || id; }
function membership(team) { return me.memberships.find(m => m.team === team); }
const isAdmin = role => ADMINS.includes(role);
const isWriter = role => WRITERS.includes(role);
function roleIn(team) { return (me?.memberships.find(m => m.team === team) || {}).role; }
function enabledIn(team) { return (me?.enabledEnvironments.find(e => e.team === team) || {}).environments || []; }
function deleteFiles(health) { return (health?.positionDeleteFiles || 0) + (health?.equalityDeleteFiles || 0) + (health?.deletionVectors || 0); }
function tableHref(t) { return `#/databases/${t.database}/tables/${encodeURIComponent(t.name)}`; }

function notice(message, kind = 'ok') {
  const n = $('#notice'); n.hidden = !message; n.textContent = message || '';
  n.classList.toggle('error', kind === 'error'); n.classList.toggle('ok', kind === 'ok');
}
function failure(error) { if (!error.signin) notice(error.message + (error.detail?.field ? ` (${error.detail.field})` : ''), 'error'); }
// An error shown beside the form it belongs to (role="alert"), with the field it names marked invalid and focused.
// fields maps an error's detail.field, or its code, to the control.
function formError(box, error, fields = {}) {
  if (error.signin) return;
  const name = error.detail?.field, control = fields[name] || fields[error.code];
  for (const c of Object.values(fields)) c.removeAttribute('aria-invalid');
  fill(box, h('p', {class: 'error-text', text: error.message + (name && !control ? ` (${name})` : '')}));
  if (!control) return;
  control.setAttribute('aria-invalid', 'true');
  control.addEventListener('input', () => control.removeAttribute('aria-invalid'), {once: true});
  control.focus();
}
// Says a run's new status once, in a polite live region; the status seen first is on the page already.
function watchStatus(run, text) {
  if (run && watched.id === run.id && watched.status !== run.status) $('#run-status').textContent = text;
  watched = run ? {id: run.id, status: run.status} : {};
}

// Screens and routes
function show(section) { for (const id of ['loading', 'signin', 'page']) $(`#${id}`).hidden = id !== section; }
function showSignin() {
  show('signin'); IcebergAccount.mount($('#account'));
  $('#signin-link').href = `/auth/login?return_to=${encodeURIComponent('/' + location.hash)}`;
}
function parseRoute() {
  const [path, query = ''] = location.hash.replace(/^#/, '').split('?');
  const parts = path.split('/').filter(Boolean), params = new URLSearchParams(query);
  if (parts[0] === 'databases' && parts[1] && parts[2] === 'policy') return {page: 'policy', id: parts[1]};
  if (parts[0] === 'databases' && parts[1] && parts[2] === 'tables' && parts[3]) return {page: 'table', id: parts[1], table: decodeURIComponent(parts[3])};
  if (parts[0] === 'databases' && parts[1]) return {page: 'database', id: parts[1]};
  if (parts[0] === 'runs' && parts[1]) return {page: 'run', id: parts[1]};
  if (parts[0] === 'settings') return {page: 'settings', section: parts[1] || '', team: params.get('team') || ''};
  return {page: 'home', team: params.get('team') || '', environment: ENVIRONMENTS.includes(params.get('environment')) ? params.get('environment') : '',
          attention: params.get('attention') === '1'};
}
function crumbs(...items) {
  fill($('#crumbs'), h('a', {href: '#/', text: 'Table health'}),
       items.flatMap(([text, href]) => [' / ', href ? h('a', {href, text}) : h('span', {text, 'aria-current': 'page'})]));
}
function heading(eyebrow, title, text, ...actions) {
  return h('section', {class: 'page-heading'},
    h('div', {}, h('p', {class: 'eyebrow', text: eyebrow}), title, text && h('p', {text})),
    live('actions', actions.filter(Boolean).length ? h('div', {class: 'actions'}, actions) : null));
}
// Phones stack a table's rows; each cell then shows its column's name (td::before).
function labelCells(table) {
  const names = [...table.tHead.rows[0].cells].map(th => th.textContent);
  for (const row of table.tBodies[0].rows) [...row.cells].forEach((td, i) => { if (names[i]) td.dataset.label = names[i]; });
  return table;
}

// Polling. A poll redraws only the parts of a page marked live(): forms, focus, selections and scroll positions stay.
// The whole page is drawn again only when its runs have ended and nothing on it is being worked on.
function live(name, node) {
  const element = node || h('div', {hidden: true});
  element.dataset.live = name;
  return element;
}
function holds(node) {
  const selection = getSelection();
  return node.contains(document.activeElement) || Boolean(selection && !selection.isCollapsed && node.contains(selection.anchorNode));
}
function busy() {
  const content = $('#content'), focus = document.activeElement, selection = getSelection();
  return edited || (content.contains(focus) && focus.tagName !== 'H1')
    || Boolean(selection && !selection.isCollapsed && content.contains(selection.anchorNode));
}
function paint(active, ...children) {
  const content = $('#content');
  if (!polling || (!active && !busy())) {
    const heading = polling && document.activeElement?.tagName === 'H1' && content.contains(document.activeElement);
    fill(content, ...children);
    edited = false;
    if (heading) focusHeading();
    return;
  }
  const next = h('div', {}, ...children);
  for (const part of next.querySelectorAll('[data-live]')) {
    const old = content.querySelector(`[data-live="${part.dataset.live}"]`);
    if (old && !holds(old)) old.replaceWith(part);
  }
}
// A hidden tab doesn't poll; it catches up when it is shown again.
function schedulePoll(ms) {
  clearTimeout(poller);
  poller = setTimeout(() => { if (document.hidden) pollDue = true; else render(true, true); }, ms);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden && pollDue) { pollDue = false; render(true, true); } });
$('#content').addEventListener('input', () => { edited = true; });

function focusHeading() {
  const title = $('#content h1');
  if (title) { title.tabIndex = -1; title.focus({preventScroll: true}); }
}
// After a page is drawn: the tab's title names it, and a new page (or one whose focused control is gone) moves
// focus to its heading, as a page load would.
function arrive(keep) {
  const title = $('#content h1');
  const name = title ? title.textContent.replace(/\.$/, '').trim() : '';
  document.title = name && name !== 'Maintenance' ? `${name} · Maintenance` : 'Maintenance · Iceberg Data Platform';
  if (arrived && (!keep || document.activeElement === document.body)) focusHeading();
  if (!keep) window.scrollTo(0, 0);
  arrived = true;
}

async function render(keep = false, poll = false) {
  clearTimeout(poller);
  pollDue = false;
  polling = poll;
  if (!poll) { environmentChanged = null; watched = {}; }
  route = parseRoute();
  const token = ++renderToken;
  try {
    if (!me) {
      const session = await (await fetch('/api/session', {credentials: 'same-origin'})).json();
      if (!session.authenticated) return showSignin();
      // Who is signed in, with Sign out, before /me: an account /me refuses (not linked to a portal user, or
      // someone else's Keycloak session) must still be able to sign out and sign in as someone else.
      IcebergAccount.mount($('#account'), {name: session.user || '', guide: GUIDE, signOut});
      me = await api('/me');
      IcebergAccount.mount($('#account'), {name: me.user.name, details: IcebergAccount.teams(me.memberships), guide: GUIDE, signOut});
      // Read-only: the read role in every team, so nothing here can be changed.
      $('#read-only').hidden = me.memberships.some((m) => ['writer', 'admin', 'bucket-admin'].includes(m.role));
      IcebergApps.mount($('#apps'), {...me.apps, current: me.extension});
      IcebergSettings.configure({
        title: 'Maintenance', request: (method, path) => send(path, method),
        enables: 'Its runs check the team\'s databases of this environment and, by their policies, rewrite and delete files as the team\'s service account. Nothing is maintained until a policy is saved.',
        disables: 'Maintenance can no longer run here or read the databases\' policies, and their schedules stop. The policies, table health and past runs stay.',
        onChange: async () => { me = await api('/me'); if (environmentChanged) environmentChanged(); else render(true); }});
      IcebergSettings.link($('#settings-link'));
    }
    show('page');
    // A poll leaves the notice alone.
    if (!poll) { if (flash) { notice(...flash); flash = null; } else notice(''); }
    const pages = {home: renderHome, database: renderDatabase, policy: renderPolicy, table: renderTable, run: renderRun,
                   settings: renderSettings};
    await pages[route.page](token);
    if (token === renderToken && !poll) arrive(keep);
  } catch (error) {
    if (error.signin) return;
    if (!me) { show('loading'); Object.assign($('#loading p'), {className: 'alert error', textContent: error.message}); return; }
    show('page'); failure(error);
  }
}
function go(hash, message) { if (message) flash = message; if (location.hash === hash) render(true); else location.hash = hash; }

async function startRun(policy, mode, tables) {
  if (mode === 'maintain' && !await confirmDialog(`Run maintenance on ${policy.databaseName}?`,
    `Applies the policy now in ${LABELS[database.environment]}, as ${teamName(database.team)}'s service account. Expired snapshots can no longer be used for time travel.`,
    'Run maintenance', true)) return;
  try {
    const run = await send(`/databases/${policy.database}/runs`, 'POST', {mode, tables: tables || null});
    go(`#/runs/${run.id}`, [`${MODES[mode]} started.`]);
  } catch (error) { failure(error); }
}

// Table health of every database you can see
async function renderHome(token) {
  crumbs();
  const query = new URLSearchParams();
  if (route.team) query.set('team', route.team);
  if (route.environment) query.set('environment', route.environment);
  const tableQuery = new URLSearchParams([...query, ['limit', TABLE_LIMIT]]);
  const [{policies}, {tables, total}] = await Promise.all([api(`/policies?${query}`), api(`/tables?${tableQuery}`)]);
  if (token !== renderToken) return;
  const setFilter = changes => {
    const next = new URLSearchParams({team: route.team, environment: route.environment, attention: route.attention ? '1' : '', ...changes});
    for (const [k, v] of [...next]) if (!v) next.delete(k);
    location.hash = `#/?${next}`;
  };
  const needs = tables.filter(t => ['attention', 'failed'].includes(t.state));
  const shown = route.attention ? needs : tables;
  const runsBusy = policies.some(d => ACTIVE.has(d.lastRun?.status));
  const filters = h('div', {class: 'filters'},
    me.memberships.length > 1 && h('select', {class: 'pill', 'aria-label': 'Team', onchange: e => setFilter({team: e.target.value})},
      h('option', {value: '', text: 'All teams'}),
      me.memberships.map(m => h('option', {value: m.team, text: m.teamName, selected: m.team === route.team}))),
    h('div', {class: 'segmented', role: 'group', 'aria-label': 'Environment'},
      [['', 'All'], ...ENVIRONMENTS.map(e => [e, LABELS[e]])].map(([value, label]) =>
        h('button', {type: 'button', 'aria-pressed': String(route.environment === value), text: label, onclick: () => setFilter({environment: value})}))),
    h('div', {class: 'segmented', role: 'group', 'aria-label': 'Health'},
      h('button', {type: 'button', 'aria-pressed': String(!route.attention), onclick: () => setFilter({attention: ''})}, 'All ', h('span', {class: 'count', text: number.format(total)})),
      h('button', {type: 'button', 'aria-pressed': String(route.attention), onclick: () => setFilter({attention: '1'})}, 'Needs attention ', h('span', {class: 'count', text: number.format(needs.length)}))));
  paint(runsBusy,
    heading('Maintenance', h('h1', {text: 'Table health'}),
      'Snapshots, small files and delete files in your teams\' Iceberg databases, and the policies that keep them in check. Runs act as each team\'s service account.'),
    live('filters', filters), live('stats', statsRow(policies, total, needs)),
    live('limit', total > tables.length && h('div', {class: 'alert', text: `Showing the first ${number.format(tables.length)} of ${number.format(total)} tables. Choose a team or an environment, or open a database, to see the rest.`})),
    live('tables', tables.length ? tableList(shown) : emptyState(policies)),
    live('databases', databasesCard(policies)),
    h('div', {class: 'spaced-top'}, agentCard()));
  if (runsBusy) schedulePoll(4000);
}

function statsRow(policies, total, needs) {
  const runs = policies.map(d => d.lastRun).filter(Boolean);
  const expired = runs.reduce((sum, r) => sum + (r.summary?.totals?.snapshotsExpired || 0), 0);
  const compacted = runs.reduce((sum, r) => sum + (r.summary?.totals?.filesCompacted || 0), 0);
  const withPolicy = policies.filter(d => d.exists).length;
  return h('div', {class: 'stats'},
    h('div', {class: 'stat'}, h('span', {class: 'label', text: 'Tables'}), h('span', {class: 'value', text: number.format(total)}),
      h('span', {class: 'sub', text: `${policies.length} databases · ${withPolicy} with a policy`})),
    h('div', {class: 'stat'}, h('span', {class: 'label'}, needs.length ? h('i', {class: 'status-dot warning', 'aria-hidden': 'true'}) : null, 'Needs attention'), h('span', {class: 'value', text: number.format(needs.length)}),
      h('span', {class: 'sub', text: needs.length ? 'Small files, snapshots or deletes' : 'All tables are in shape'})),
    h('div', {class: 'stat'}, h('span', {class: 'label', text: 'Expired in the last runs'}), h('span', {class: 'value', text: number.format(expired)}),
      h('span', {class: 'sub', text: 'Snapshots'})),
    h('div', {class: 'stat'}, h('span', {class: 'label', text: 'Compacted in the last runs'}), h('span', {class: 'value', text: number.format(compacted)}),
      h('span', {class: 'sub', text: 'Data files rewritten'})));
}

function smallMeter(health) {
  if (!health || !health.dataFiles) return h('span', {class: 'muted small', text: health ? 'No data files' : '—'});
  const ratio = health.smallFiles / health.dataFiles;
  return h('div', {class: 'meter'}, h('div', {class: 'bar'}, h('i', {class: ratio >= 0.5 ? 'warn' : ratio < 0.1 ? 'success' : '', style: `width:${Math.round(ratio * 100)}%`})),
    h('span', {text: `${number.format(health.smallFiles)} of ${number.format(health.dataFiles)} · avg ${bytes(health.dataBytes / health.dataFiles)}`}));
}

function lastRunCell(t) {
  if (!t.lastRun) return h('span', {class: 'muted small', text: 'Never'});
  return h('div', {class: 'run-cell'}, h('a', {href: `#/runs/${t.lastRun}`, class: 'plain-link'}, chip(t.lastStatus || 'idle', t.lastStatus ? statusLabel(t.lastStatus) : 'Run')),
    h('span', {class: 'small-print'}, SEEN_BY[t.inspectedBy] || t.inspectedBy, ' · ', time(t.inspectedAt)));
}

function tableList(tables, withDatabase = true) {
  if (!tables.length) return h('section', {class: 'card'}, h('p', {class: 'small', text: 'No tables need attention.'}));
  return h('div', {class: 'card table-scroll'}, labelCells(h('table', {class: 'responsive'},
    h('thead', {}, h('tr', {}, ['Table', 'Health', 'Snapshots', 'Small files', 'Delete files', 'Last run'].map((t, i) =>
      h('th', {scope: 'col', class: [2, 4].includes(i) ? 'number' : null, text: t})))),
    h('tbody', {}, tables.map(t => h('tr', {},
      h('td', {class: 'name-cell wide'}, h('a', {href: tableHref(t), text: withDatabase ? `${t.databaseName} · ${t.name}` : t.name}),
        h('p', {}, `${teamName(t.team)} · ${LABELS[t.environment]}`, t.health?.producer && h('span', {class: 'agent', text: `Produced by ${t.health.producer}`}))),
      h('td', {class: 'wide'}, stateChip(t.state), t.reasons.length ? h('div', {class: 'reasons', text: t.reasons.join(' · ')}) : null),
      h('td', {class: 'number'}, number.format(t.health?.snapshots || 0), h('div', {class: 'small-print', text: `oldest ${age(t.health?.oldestSnapshotMs)}`})),
      h('td', {class: 'wide'}, smallMeter(t.health)),
      h('td', {class: 'number', text: number.format(deleteFiles(t.health))}),
      h('td', {class: 'wide'}, lastRunCell(t))))))));
}

function emptyState(policies) {
  const first = policies.find(d => isWriter(d.role) && enabledIn(d.team).includes(d.environment));
  return h('section', {class: 'card empty-state'},
    h('h2', {text: 'No table health yet: check your tables first'}),
    h('p', {text: 'A health check reads every table\'s snapshots, files and delete files from the catalog, and changes nothing. Then a team administrator sets a policy per database: how long history stays, how big files should be and when maintenance runs.'}),
    h('ol', {class: 'how'},
      h('li', {}, h('span', {text: '1'}), 'Enable an environment'),
      h('li', {}, h('span', {text: '2'}), 'Check a database\'s health'),
      h('li', {}, h('span', {text: '3'}), 'Set a policy and a schedule')),
    first ? h('div', {class: 'actions'}, h('button', {type: 'button', class: 'button primary', text: `Check ${first.databaseName}`, onclick: () => startRun(first, 'inspect')}))
      : policies.length ? h('p', {class: 'small-print'}, 'Enable Maintenance for an environment in ', h('a', {href: IcebergSettings.href(), text: 'Settings'}), ' to check its databases.')
      : h('p', {class: 'small-print', text: 'Your teams have no databases yet.'}));
}

function databasesCard(policies) {
  if (!policies.length) return null;
  return h('section', {class: 'card table-scroll spaced-top'},
    h('div', {class: 'section-title'}, h('h2', {text: 'Databases'}), h('span', {class: 'small-print', text: 'Policies live in Apache Polaris'})),
    labelCells(h('table', {class: 'responsive'},
      h('thead', {}, h('tr', {}, ['Database', 'Policy', 'Schedule (UTC)', 'Tables', 'Last run'].map((t, i) => h('th', {scope: 'col', class: i === 3 ? 'number' : null, text: t})))),
      h('tbody', {}, policies.map(d => h('tr', {},
        h('td', {class: 'name-cell wide'}, h('a', {href: `#/databases/${d.database}`, text: d.databaseName}), h('p', {text: `${d.teamName} · ${LABELS[d.environment]}`})),
        h('td', {}, d.exists ? chip('success', 'Policy') : d.exists === false ? chip('idle', 'No policy') : h('span', {class: 'muted small', title: 'Maintenance is not enabled here, so it cannot read the policies.', text: '—'})),
        h('td', {class: 'mono'}, d.schedule ? (d.schedule.enabled ? d.schedule.cron : `${d.schedule.cron} (paused)`) : h('span', {class: 'muted', text: '—'})),
        h('td', {class: 'number'}, number.format(d.tables), d.attention ? h('div', {class: 'reasons', text: `${d.attention} need attention`}) : null),
        h('td', {class: 'wide'}, d.lastRun ? h('div', {class: 'run-cell'}, h('a', {href: `#/runs/${d.lastRun.id}`}, runChip(d.lastRun.status)),
          h('span', {class: 'small-print'}, MODES[d.lastRun.mode], ' · ', time(d.lastRun.createdAt))) : h('span', {class: 'muted small', text: 'Never'}))))))));
}

// Where Maintenance is enabled, with Enable and Disable for team administrators (Settings › Environments, the page every extension shares).
function renderSettings() {
  crumbs(['Settings']);
  environmentChanged = () => {};
  IcebergSettings.mount($('#content'), me.memberships, {team: route.team, section: route.section});
}

function agentCard() {
  return h('section', {class: 'card agent-hint'},
    h('h2', {text: 'With an AI agent'}),
    h('p', {class: 'small', text: 'Every action here is also an MCP tool and a REST operation, with your permissions. Ask your agent which tables need attention, or to dry-run a policy.'}),
    h('pre', {text: `Address    ${location.origin}/mcp\nClient ID  iceberg-maintenance-mcp`}),
    h('p', {class: 'small-print'}, h('a', {href: 'https://sanderdw.github.io/iceberg-data-platform/ai-agents/', target: '_blank', rel: 'noopener', text: 'How to connect your agent'}), ' · API reference: ', h('a', {href: '/api/v1/openapi.json', text: '/api/v1/openapi.json'})));
}

// One database: its tables, policy and runs
async function renderDatabase(token) {
  const [{policies}, {tables, total}, policy, {runs}] = await Promise.all([api('/policies'), api(`/tables?database=${route.id}&limit=${TABLE_LIMIT}`),
    readPolicy(route.id), api(`/databases/${route.id}/runs?limit=10`)]);
  if (token !== renderToken) return;
  const d = policies.find(x => x.database === route.id);
  if (!d) throw new Error('No such database in your teams.');
  crumbs([`${d.teamName} · ${d.databaseName}`]);
  const active = runs.find(r => ACTIVE.has(r.status));
  const enabled = enabledIn(d.team).includes(d.environment);
  const blocked = !enabled ? 'Not enabled in this environment.' : active ? 'A run is in progress.' : '';
  const writer = isWriter(d.role);
  // Why the run buttons are off, in words beside them.
  const noPolicy = writer && !policy?.exists ? 'Run maintenance needs a policy: set one first.' : '';
  const button = (mode, label, cls) => {
    const why = blocked || (mode === 'maintain' ? noPolicy : '');
    return writer && h('button', {type: 'button', class: cls, text: label, disabled: Boolean(why), 'aria-describedby': why ? 'blocked-reason' : null,
      onclick: () => startRun(d, mode)});
  };
  watchStatus(runs[0], runs[0] && `${MODES[runs[0].mode]}: ${runs[0].status}.`);
  paint(Boolean(active),
    heading(`${d.teamName} · ${LABELS[d.environment]}`, h('h1', {text: d.databaseName}), null,
      h('a', {class: 'button', href: `#/databases/${d.database}/policy`, text: isAdmin(d.role) ? 'Edit policy' : 'Policy'}),
      button('inspect', 'Check health', 'button'), button('dry-run', 'Dry run', 'button'), button('maintain', 'Run maintenance', 'button primary')),
    enabled ? null : IcebergSettings.notice(membership(d.team), d.environment),
    live('status', h('div', {class: 'status-line spaced'}, policy?.exists ? chip('success', 'Policy') : chip('idle', policy ? 'No policy' : 'Policies unknown'),
      policy?.schedule && h('span', {class: 'chip', text: policy.schedule.enabled ? `Every ${policy.schedule.cron} UTC` : 'Schedule paused'}),
      (blocked || noPolicy) && h('span', {id: 'blocked-reason', class: 'small-print', text: blocked || noPolicy}))),
    live('limit', total > tables.length && h('div', {class: 'alert', text: `Showing the first ${number.format(tables.length)} of ${number.format(total)} tables.`})),
    live('tables', tables.length ? tableList(tables, false) : h('section', {class: 'card'},
      h('h2', {text: 'Tables'}), h('p', {class: 'small', text: 'No health yet. Check health reads every table and changes nothing.'}))),
    h('div', {class: 'columns spaced-top'},
      h('div', {class: 'stack'},
        h('section', {class: 'card'}, h('div', {class: 'section-title'}, h('h2', {text: 'Runs'}), h('span', {class: 'small-print', text: 'Newest first'})), live('runs', runsTable(runs)))),
      h('div', {class: 'stack'}, policySummary(policy, d), policy && scheduleCard(policy, d))));
  if (active) schedulePoll(3000);
}

function runsTable(runs) {
  if (!runs.length) return h('p', {class: 'muted small', text: 'No runs yet.'});
  return h('div', {class: 'table-scroll'}, labelCells(h('table', {class: 'responsive'},
    h('thead', {}, h('tr', {}, ['Status', 'Kind', 'Started', 'Duration', 'By'].map(t => h('th', {scope: 'col', text: t})))),
    h('tbody', {}, runs.map(r => h('tr', {class: 'run-row', onclick: event => { if (!event.target.closest('a')) location.hash = `#/runs/${r.id}`; }},
      h('td', {}, h('a', {href: `#/runs/${r.id}`, 'aria-label': `Run ${r.status}, ${when(r.createdAt)}`}, runChip(r.status))),
      h('td', {class: 'small', text: MODES[r.mode] + (r.tables.length ? ` · ${r.tables.length} tables` : '')}),
      h('td', {class: 'nowrap'}, time(r.startedAt || r.createdAt)),
      h('td', {class: 'nowrap mono', text: duration(r)}),
      h('td', {class: 'wide small'}, r.scheduled ? 'Schedule' : r.triggeredBy, r.agent && h('span', {class: 'agent', text: 'Agent'}))))))));
}

// A database's policies are read as the team's service account: without one (Maintenance not enabled), null.
function readPolicy(id) {
  return api(`/databases/${id}/policy`).catch(error => { if (error.code === 'environment_not_enabled') return null; throw error; });
}

function describe(key, s) {
  if (!s.enabled) return 'off';
  if (key === 'snapshotExpiry') return `older than ${days(s.maxSnapshotAgeDays)} · keep last ${s.minSnapshotsToKeep}`;
  if (key === 'dataCompaction') return `${bytes(s.targetFileSizeBytes)} files · ≥ ${s.minInputFiles} inputs · ${bytes(s.maxInputBytesPerRun)} per table and run${s.removeDanglingDeletes ? ' · dangling deletes removed' : ''}`;
  if (key === 'metadataCompaction') return `merged above ${s.minCountToMerge} manifests`;
  return `older than ${days(s.maxOrphanFileAgeInDays)}`;
}

function policyFacts(settings) {
  return h('dl', {class: 'facts'}, Object.entries(TYPES).flatMap(([key, title]) => [h('dt', {text: title}), h('dd', {text: describe(key, settings[key])})]));
}

// What Polaris resolved for one table at its last run: per type the settings and where its policy is attached.
function appliedFacts(policies) {
  return h('dl', {class: 'facts'}, Object.entries(TYPES).flatMap(([key, title]) => {
    const p = policies[key];
    return [h('dt', {text: title}), h('dd', {},
      p.policy ? describe(key, p.settings) : 'no policy',
      p.policy && h('div', {class: 'small-print', text: `${p.policy.namespace}.${p.policy.name}, on ${ATTACHED[p.policy.appliedAt]}`}),
      p.problem && h('div', {class: 'error-text', text: `Not applied: ${p.problem}`}))];
  }));
}

function exclusionText(e) {
  const all = e.types.length === Object.keys(TYPES).length;
  return `${e.target}${e.level === 'namespace' ? ' (namespace)' : ''}${all ? '' : `: ${e.types.map(t => TYPES[t].toLowerCase()).join(', ')}`}`;
}

function policySummary(policy, d) {
  if (!policy) return h('section', {class: 'card'}, h('h2', {text: 'Policy'}),
    h('p', {class: 'small', text: 'Maintenance is not enabled in this environment, so it cannot read the database\'s policies.'}));
  const foreign = Object.values(policy.policies).filter(p => p && !p.managed);
  return h('section', {class: 'card'},
    h('div', {class: 'section-title'}, h('h2', {text: 'Policy'}), policy.exists ? h('span', {class: 'small-print', text: 'Apache Polaris'}) : chip('idle', 'Defaults')),
    policyFacts(policy.settings),
    policy.exclusions.length ? h('p', {class: 'small-print', text: `Excluded: ${policy.exclusions.map(exclusionText).join(', ')}`}) : null,
    foreign.length ? h('p', {class: 'small-print', text: `Set by another tool: ${foreign.map(p => `${p.namespace}.${p.name}`).join(', ')}`}) : null,
    !policy.exists && h('p', {class: 'small-print', text: 'No policy yet. These are the defaults a new policy starts with; a type without a policy is not maintained.'}),
    h('a', {class: 'button small', href: `#/databases/${d.database}/policy`, text: isAdmin(d.role) ? (policy.exists ? 'Edit policy' : 'Create policy') : 'Open policy'}));
}

// A database's schedule: one per database, set and removed on its own (PUT and DELETE …/schedule). It applies the
// policy, so it needs one.
function scheduleFacts(s) {
  return h('dl', {class: 'facts'},
    h('dt', {text: 'Cron (UTC)'}), h('dd', {text: s.cron + (s.enabled ? '' : ' · paused')}),
    h('dt', {text: 'Next run'}), h('dd', {}, s.enabled ? time(s.nextRunAt) : '—'),
    s.lastRun && h('dt', {text: 'Last scheduled run'}), s.lastRun && h('dd', {}, h('a', {href: `#/runs/${s.lastRun}`, text: 'Open'})));
}

function scheduleCard(policy, d) {
  const admin = isAdmin(d.role), s = policy.schedule;
  const cron = h('input', {class: 'input', value: s?.cron || '0 2 * * *', placeholder: '0 2 * * *', required: true, maxlength: '100',
    'aria-label': 'Cron expression in UTC', autocomplete: 'off', spellcheck: 'false'});
  const enabled = sw(s ? s.enabled : true, null, false, () => { edited = true; });
  const result = h('div', {class: 'result', role: 'alert'});
  const save = async event => {
    event.preventDefault();
    try { await send(`/databases/${d.database}/schedule`, 'PUT', {cron: cron.value.trim(), enabled: enabled.getAttribute('aria-checked') === 'true'}); go(location.hash, ['Schedule saved.']); }
    catch (error) { formError(result, error, {invalid_cron: cron}); }
  };
  const remove = async () => {
    try { await send(`/databases/${d.database}/schedule`, 'DELETE'); go(location.hash, ['Schedule removed.']); } catch (error) { formError(result, error); }
  };
  return h('section', {class: 'card'}, h('h2', {text: 'Schedule'}),
    s ? scheduleFacts(s) : h('p', {class: 'small', text: 'Not scheduled. Maintenance runs only when someone starts it.'}),
    admin && policy.exists && h('form', {class: 'stack', onsubmit: save},
      h('div', {class: 'presets', role: 'group', 'aria-label': 'Presets'}, CRON_PRESETS.map(([label, value]) =>
        h('button', {type: 'button', class: 'button quiet small', text: label, onclick: () => { cron.value = value; cron.focus(); }}))),
      h('div', {class: 'cron-row'}, cron, h('label', {class: 'check'}, enabled, 'Enabled')),
      h('p', {class: 'small-print', text: 'Five fields in UTC, at most once an hour.'}),
      h('div', {class: 'actions'}, h('button', {type: 'submit', class: 'button small', text: s ? 'Save schedule' : 'Schedule'}),
        s && h('button', {type: 'button', class: 'button ghost small', text: 'Remove', onclick: remove})), result),
    !policy.exists && h('p', {class: 'small-print', text: admin ? 'A schedule applies the policy: create the policy first.' : 'A schedule needs a policy, which a team administrator creates.'}),
    policy.exists && !admin && h('p', {class: 'small-print', text: 'A team administrator sets the schedule.'}),
    h('p', {class: 'small-print', text: 'A scheduled run applies the policies that apply to each table when it starts, and is skipped while another run of the database is in progress.'}));
}

// The policy editor. Controls inside a field() are named by its visible label, so they carry no aria-label.
function sw(checked, label, disabled, onchange) {
  return h('button', {type: 'button', class: 'switch', role: 'switch', 'aria-checked': String(checked), 'aria-label': label, disabled,
    onclick: event => { const next = event.currentTarget.getAttribute('aria-checked') !== 'true'; event.currentTarget.setAttribute('aria-checked', String(next)); onchange(next); }});
}
function select(value, options, disabled, onchange) {
  const values = options.some(([v]) => v === value) ? options : [[value, String(value)], ...options];
  return h('select', {disabled, onchange: e => onchange(Number(e.target.value))},
    values.map(([v, text]) => h('option', {value: String(v), text, selected: v === value})));
}
function numberInput(value, min, max, disabled, onchange) {
  return h('input', {type: 'number', value: String(value), min: String(min), max: String(max), step: '1', inputmode: 'numeric', required: true, disabled,
    oninput: e => onchange(Number(e.target.value))});
}
function field(label, control, help) { return h('label', {class: 'field'}, h('span', {text: label}), control, help && h('span', {class: 'help', text: help})); }

async function renderPolicy(token) {
  const [{policies}, {tables}, policy] = await Promise.all([api('/policies'), api(`/tables?database=${route.id}&limit=${TABLE_LIMIT}`), readPolicy(route.id)]);
  if (token !== renderToken) return;
  const d = policies.find(x => x.database === route.id);
  if (!d) throw new Error('No such database in your teams.');
  crumbs([`${d.teamName} · ${d.databaseName}`, `#/databases/${d.database}`], ['Policy']);
  if (!policy) {
    fill($('#content'), heading(`${d.teamName} · ${LABELS[d.environment]}`, h('h1', {text: `Policy of ${d.databaseName}`}), null),
      IcebergSettings.notice(membership(d.team), d.environment),
      h('section', {class: 'card'}, h('p', {class: 'small', text: 'Its policies are Apache Polaris policies that Maintenance reads and writes as the team\'s service account, so Maintenance is enabled here first.'})));
    return;
  }
  const admin = isAdmin(d.role), locked = !admin;
  const s = structuredClone(policy.settings);
  let exclusions = policy.exclusions.map(({target, level, types}) => ({target, level, types: [...types]}));
  const source = key => {
    const p = policy.policies[key];
    if (!p) return h('p', {class: 'small-print', text: `No ${POLARIS_TYPES[key]} policy yet: saving creates one and attaches it to the database.`});
    return h('p', {class: 'small-print'}, p.managed ? `Polaris policy ${p.name}, version ${p.version}.`
      : `Set by another tool: ${p.namespace}.${p.name}, version ${p.version}. Saving updates it in place and keeps its other settings.`,
      p.problem ? h('span', {class: 'error-text', text: ` Not applied: ${p.problem}`}) : null);
  };
  const op = (key, text, fields) => {
    // A switched-off type's settings are out of reach (inert) and out of the form's checks (disabled), not only faded.
    const off = !s[key].enabled;
    const grid = fields && h('fieldset', {class: 'form-grid', disabled: off, inert: off}, h('legend', {class: 'visually-hidden', text: TYPES[key]}), fields);
    const section = h('div', {class: `op ${off ? 'off' : ''}`},
      h('div', {class: 'op-head'}, h('div', {}, h('h3', {text: TYPES[key]}), h('p', {text}), source(key)),
        sw(s[key].enabled, TYPES[key], locked, on => {
          s[key].enabled = on; section.classList.toggle('off', !on);
          if (grid) { grid.disabled = !on; grid.inert = !on; }
          update();
        })),
      grid);
    return section;
  };
  const set = (key, name) => value => { s[key][name] = value; update(); };
  const sizes = mb => mb.map(m => [m * MB, m >= 1024 ? `${m / 1024} GB` : `${m} MB`]);
  const sections = [
    op('dataCompaction', 'Rewrites small files, and files with many deleted rows, into fewer, larger ones per partition. Sorted when the table has a sort order. Rows don\'t change; the old files leave with snapshot expiry.', [
      field('Target file size', select(s.dataCompaction.targetFileSizeBytes, sizes([64, 128, 256, 512]), locked, set('dataCompaction', 'targetFileSizeBytes')), 'files below 75% of it count as small'),
      field('At least', numberInput(s.dataCompaction.minInputFiles, 1, 1000, locked, set('dataCompaction', 'minInputFiles')), 'input files per group'),
      field('Deleted rows', select(Math.round(s.dataCompaction.deleteRatioThreshold * 100), [[10, '10%'], [20, '20%'], [30, '30%'], [50, '50%']], locked, v => { s.dataCompaction.deleteRatioThreshold = v / 100; update(); }), 'rewrites a file whose deletes reach this'),
      field('Per table and run', select(s.dataCompaction.maxInputBytesPerRun, sizes([512, 1024, 2048, 8192]), locked, set('dataCompaction', 'maxInputBytesPerRun')), 'the rest waits for the next run'),
      field('Dangling deletes', sw(s.dataCompaction.removeDanglingDeletes, null, locked, set('dataCompaction', 'removeDanglingDeletes')), 'drops delete files no data file needs any more')]),
    op('metadataCompaction', 'Merges small manifests so planning a query reads less metadata.', [
      field('When more than', numberInput(s.metadataCompaction.minCountToMerge, 2, 100000, locked, set('metadataCompaction', 'minCountToMerge')), 'manifests in the current snapshot')]),
    op('orphanFileRemoval', 'Deletes files under a table\'s location that no snapshot references: leftovers of failed writes and the files of expired snapshots. Runs before expiry, so what one run expires stays until the next run.', [
      field('Older than', select(s.orphanFileRemoval.maxOrphanFileAgeInDays, [[1, '1 day'], [3, '3 days'], [7, '7 days'], [14, '14 days']], locked, set('orphanFileRemoval', 'maxOrphanFileAgeInDays')), 'never younger than a day, so running writes are safe')]),
    op('snapshotExpiry', 'Removes old snapshots from each table\'s history. Time travel to an expired snapshot stops working. Branch and tag heads, their own retention and the table properties history.expire.* always win.', [
      field('Older than', select(s.snapshotExpiry.maxSnapshotAgeDays, [[1, '1 day'], [2, '2 days'], [5, '5 days'], [7, '7 days'], [30, '30 days'], [90, '90 days']], locked, set('snapshotExpiry', 'maxSnapshotAgeDays')), 'the time travel window'),
      field('Always keep the last', numberInput(s.snapshotExpiry.minSnapshotsToKeep, 1, 10000, locked, set('snapshotExpiry', 'minSnapshotsToKeep')), 'snapshots, however old')]),
  ];
  // Exclusions: a disabled policy per type, attached to a namespace or a table, which overrides the database's.
  const known = tables.map(t => t.name);
  const namespaces = [...new Set(known.map(n => n.split('.').slice(0, -1).join('.')))].sort();
  const rows = h('div', {class: 'chips'});
  const drawRows = () => fill(rows, exclusions.length ? exclusions.map(e => h('span', {class: 'chip'}, exclusionText(e),
    !locked && h('button', {type: 'button', 'aria-label': `Stop excluding ${e.target}`, text: '×', onclick: () => { exclusions = exclusions.filter(x => x !== e); drawRows(); update(); }})))
    : h('span', {class: 'small-print', text: 'Nothing is excluded.'}));
  drawRows();
  const addInput = h('input', {class: 'input', list: 'known-targets', placeholder: 'namespace or namespace.table', 'aria-label': 'Namespace or table to exclude', disabled: locked});
  const checks = Object.entries(TYPES).map(([key, title]) => h('label', {class: 'check'}, h('input', {type: 'checkbox', value: key, checked: true, disabled: locked}), title));
  const excludeSection = h('div', {class: 'op'}, h('h3', {text: 'Exclusions'}),
    h('p', {class: 'small', text: `Switch policy types off for a namespace or a table. Maintenance still reads their health. ${known.length} tables were seen in the last run.`}), rows,
    !locked && h('form', {class: 'stack', onsubmit: event => {
      event.preventDefault();
      const target = addInput.value.trim();
      const types = checks.map(c => c.querySelector('input')).filter(i => i.checked).map(i => i.value);
      if (!target || !types.length) return;
      const level = known.includes(target) ? 'table' : namespaces.includes(target) || !target.includes('.') ? 'namespace' : 'table';
      exclusions = [...exclusions.filter(e => !(e.target === target && e.level === level)), {target, level, types}]
        .sort((a, b) => a.target.localeCompare(b.target));
      addInput.value = '';
      drawRows(); update();
    }}, h('div', {class: 'cron-row'}, addInput, h('button', {type: 'submit', class: 'button small', text: 'Exclude'})),
      h('div', {class: 'presets', role: 'group', 'aria-label': 'Policy types to switch off'}, checks)),
    h('datalist', {id: 'known-targets'}, [...namespaces, ...known].map(n => h('option', {value: n}))));
  // Estimate from the last inspection
  const estimate = h('ul', {});
  function update() {
    const excluded = name => exclusions.some(e => e.types.length === Object.keys(TYPES).length && (e.target === name || name.startsWith(`${e.target}.`)));
    const live = tables.filter(t => !excluded(t.name) && t.health);
    const sum = key => live.reduce((n, t) => n + (t.health[key] || 0), 0);
    const c = s.dataCompaction, small = c.targetFileSizeBytes * 0.75;
    let files = 0, inputBytes = 0;
    for (const t of live) {
      // Small files only: a rough view; the dry run plans exactly.
      const smallFiles = t.health.smallFiles || 0;
      if (smallFiles >= c.minInputFiles) { files += smallFiles; inputBytes += Math.min(smallFiles * small, c.maxInputBytesPerRun); }
    }
    const row = (label, value, on) => h('li', {}, h('span', {text: label}), on ? h('b', {text: value}) : h('span', {class: 'muted', text: 'off'}));
    fill(estimate,
      row('Compact', files ? `${number.format(files)} small files · ${bytes(inputBytes)}` : 'nothing yet', c.enabled),
      row('Delete files', number.format(sum('positionDeleteFiles') + sum('equalityDeleteFiles') + sum('deletionVectors')), c.enabled),
      row('Manifests above threshold', `${live.filter(t => t.health.manifests > s.metadataCompaction.minCountToMerge).length} tables`, s.metadataCompaction.enabled),
      row('Orphan files', `older than ${days(s.orphanFileRemoval.maxOrphanFileAgeInDays)}`, s.orphanFileRemoval.enabled),
      row('Expire snapshots', `${number.format(sum('expirableSnapshots'))} at the last check`, s.snapshotExpiry.enabled));
  }
  update();
  // Errors of Save and Remove, beside the buttons at the top.
  const result = h('div', {class: 'result', role: 'alert'});
  const save = async event => {
    event.preventDefault();
    // The versions read: Polaris refuses a type someone changed since. The schedule is set on the database's page.
    const expectedVersions = Object.fromEntries(Object.entries(policy.policies).map(([key, p]) => [key, p ? p.version : null]));
    try {
      await send(`/databases/${d.database}/policy`, 'PATCH', {settings: s, exclusions, expectedVersions});
      go(`#/databases/${d.database}`, [policy.exists ? 'Policy saved.' : 'Policy created. Set a schedule to maintain this database regularly.']);
    } catch (error) {
      formError(result, error.code === 'revision_conflict' ? Object.assign(error, {message: `${error.message} Reload the page to see the changes.`}) : error);
    }
  };
  const remove = async () => {
    if (!await confirmDialog(`Remove the policy of ${d.databaseName}?`, 'Its Polaris policies are detached from the database, the ones Maintenance created are deleted with its exclusions, and the schedule goes too. Policies other tools attached to namespaces or tables stay. Table health and past runs stay.', 'Remove policy', true)) return;
    try { await send(`/databases/${d.database}/policy`, 'DELETE'); go(`#/databases/${d.database}`, ['Policy removed.']); } catch (error) { formError(result, error); }
  };
  const enabled = enabledIn(d.team).includes(d.environment);
  // Save submits the settings' form, so the browser checks each number's bounds first.
  const form = h('form', {id: 'policy-form', class: 'policy-form', onsubmit: save}, sections);
  fill($('#content'),
    heading(`${d.teamName} · ${LABELS[d.environment]}`, h('h1', {text: `Policy of ${d.databaseName}`}),
      admin ? 'Applies to every table in the database, except where an exclusion or a policy on a namespace or table overrides it.' : 'Only a team administrator changes the policy.',
      isWriter(d.role) && h('button', {type: 'button', class: 'button', text: 'Dry run', disabled: !enabled, title: enabled ? 'Plans the saved policies' : 'Not enabled in this environment.', onclick: () => startRun(d, 'dry-run')}),
      admin && policy.exists && h('button', {type: 'button', class: 'button danger', text: 'Remove', onclick: remove}),
      admin && h('button', {type: 'submit', class: 'button primary', form: 'policy-form', text: policy.exists ? 'Save policy' : 'Create policy'})),
    result,
    enabled ? null : IcebergSettings.notice(membership(d.team), d.environment),
    !policy.exists && h('div', {class: 'alert', text: 'No policy yet. These are the defaults, as in Apache Iceberg and Amazon S3 Tables. Saving creates one Apache Polaris policy per type and attaches it to the database.'}),
    h('div', {class: 'columns'},
      h('section', {class: 'card'}, form, excludeSection),
      h('div', {class: 'stack'},
        h('section', {class: 'card'}, h('h2', {text: 'Schedule'}),
          policy.schedule ? scheduleFacts(policy.schedule) : h('p', {class: 'small', text: 'Not scheduled. Maintenance runs only when someone starts it.'}),
          h('a', {class: 'button small', href: `#/databases/${d.database}`, text: !admin || !policy.exists ? 'Back to database' : policy.schedule ? 'Change the schedule' : 'Set the schedule'})),
        h('section', {class: 'card estimate'}, h('div', {class: 'section-title'}, h('h2', {text: 'From the last check'}),
          h('span', {class: 'small-print', text: tables.length ? 'Estimated' : 'No health yet'})), estimate,
          h('p', {class: 'small-print', text: 'A dry run plans the saved policies exactly and changes nothing.'})),
        h('section', {class: 'card agent-hint'}, h('h2', {text: 'How a run behaves'}),
          h('ul', {class: 'plain'},
            h('li', {text: `Runs as ${d.teamName}'s ${LABELS[d.environment]} service account, in its own container`}),
            h('li', {text: 'Asks Polaris which policies apply to each table, so policies other tools attached count too'}),
            h('li', {text: 'Order: compaction, dangling deletes, manifests, orphan files, then snapshot expiry'}),
            h('li', {text: 'Never expires branch or tag heads; tables with gc.enabled=false keep their history'}),
            h('li', {text: 'Files of expired snapshots are deleted by orphan cleanup in a later run'}),
            h('li', {text: 'A commit that conflicts with a writer is planned and tried again; if it keeps conflicting, that table fails and the next run tries again'}),
            h('li', {text: 'Ends 15 minutes before its catalog token expires'}))))));
}

// One table
async function renderTable(token) {
  const t = await api(`/databases/${route.id}/tables/${encodeURIComponent(route.table)}`);
  if (token !== renderToken) return;
  crumbs([`${teamName(t.team)} · ${t.databaseName}`, `#/databases/${t.database}`], [t.name]);
  const health = t.health || {}, d = {database: t.database, databaseName: t.databaseName, team: t.team, environment: t.environment};
  const writer = isWriter(t.role), enabled = enabledIn(t.team).includes(t.environment);
  const [namespace, ...rest] = t.name.split('.');
  fill($('#content'),
    heading(`${t.databaseName} · ${namespace} · ${LABELS[t.environment]}`, h('h1', {text: rest.join('.') || t.name}),
      health.producer ? `Produced by ${health.producer}.` : null,
      writer && h('button', {type: 'button', class: 'button', text: 'Check health', disabled: !enabled, onclick: () => startRun(d, 'inspect', [t.name])}),
      writer && h('button', {type: 'button', class: 'button', text: 'Dry run', disabled: !enabled, onclick: () => startRun(d, 'dry-run', [t.name])}),
      writer && t.state !== 'no-policy' && h('button', {type: 'button', class: 'button primary', text: 'Maintain table', disabled: !enabled || t.state === 'excluded', onclick: () => startRun(d, 'maintain', [t.name])})),
    enabled ? null : IcebergSettings.notice(membership(t.team), t.environment),
    h('div', {class: 'status-line spaced'}, stateChip(t.state), h('span', {class: 'small-print'}, 'Seen ', time(t.inspectedAt), ` by a ${SEEN_BY[t.inspectedBy] || t.inspectedBy}`)),
    t.reasons.length ? h('div', {class: 'alert', text: `Needs attention: ${t.reasons.join(', ')}.`}) : null,
    t.lastError ? h('div', {class: 'alert error', text: t.lastError}) : null,
    h('div', {class: 'columns'},
      h('div', {class: 'stack'}, sizesCard(health), snapshotsCard(health), lastActionsCard(t),
        h('section', {class: 'card'}, h('h2', {text: 'Recent runs'}), runsTable(t.recentRuns))),
      h('div', {class: 'stack'}, tableFacts(health),
        h('section', {class: 'card'}, h('div', {class: 'section-title'}, h('h2', {text: 'Policies that applied'}),
          t.state === 'excluded' ? chip('idle', 'Excluded') : t.state === 'no-policy' ? chip('idle', 'None') : h('span', {class: 'small-print', text: 'At the last run'})),
          appliedFacts(t.policies),
          h('p', {class: 'small-print', text: 'Polaris resolves them per table: a policy on the table wins over its namespace\'s, which wins over the database\'s.'}),
          Object.keys(health.expiryOverrides || {}).length ? h('p', {class: 'small-print', text: `Table properties override the expiry: ${Object.entries(health.expiryOverrides).map(([k, v]) => `${k}=${v}`).join(', ')}`}) : null,
          h('a', {class: 'button small', href: `#/databases/${t.database}/policy`, text: 'Open policy'})))));
}

// "Show the data": the numbers behind a chart, as a table.
function chartData(columns, rows) {
  return h('details', {class: 'chart-data'}, h('summary', {class: 'text-button', text: 'Show the data'}),
    h('div', {class: 'table-scroll'}, h('table', {},
      h('thead', {}, h('tr', {}, columns.map((c, i) => h('th', {class: i ? 'number' : null, scope: 'col', text: c})))),
      h('tbody', {}, rows.map(r => h('tr', {}, r.map((v, i) => h('td', {class: i ? 'number' : null, text: v}))))))));
}

function sizesCard(health) {
  const counts = health.sizeHistogram || [];
  const max = Math.max(1, ...counts);
  const threshold = health.smallFileThreshold || 0;
  const bounds = [1, 4, 16, 64, 128, 256].map(m => m * 1048576);
  return h('section', {class: 'card'},
    h('div', {class: 'section-title'}, h('h2', {text: 'File sizes'}), h('span', {class: 'small-print', text: `${number.format(health.dataFiles || 0)} data files · ${bytes(health.dataBytes || 0)}`})),
    h('div', {class: 'hist', role: 'img', 'aria-label': `Data files per size: ${BUCKETS.map((b, i) => `${b}: ${counts[i] || 0}`).join(', ')}`},
      BUCKETS.map((label, i) => h('div', {title: `${counts[i] || 0} files`},
        h('i', {class: (i === 0 ? 0 : bounds[i - 1]) < threshold ? 'small' : '', style: `height:${Math.round(((counts[i] || 0) / max) * 100)}%`}),
        h('span', {text: label})))),
    h('div', {class: 'legend'}, h('span', {}, h('i', {class: 'small'}), `Below the small-file size (${bytes(threshold)})`),
      h('span', {}, h('i', {}), 'A good size')),
    chartData(['File size', 'Data files'], BUCKETS.map((b, i) => [b, number.format(counts[i] || 0)])),
    health.compactableFiles ? h('p', {class: 'small-print', text: `Compaction would rewrite ${number.format(health.compactableFiles)} files (${bytes(health.compactableBytes)}) into about ${number.format(health.estimatedFilesAfter)}.`}) : null);
}

function snapshotsCard(health) {
  const days = health.snapshotDays || [];
  const max = Math.max(1, ...days);
  return h('section', {class: 'card'},
    h('div', {class: 'section-title'}, h('h2', {text: 'Snapshots'}), h('span', {class: 'small-print', text: `${number.format(health.snapshots || 0)} snapshots · oldest ${age(health.oldestSnapshotMs)}`})),
    h('div', {class: 'timeline', role: 'img', 'aria-label': `Snapshots per day over the last 14 days: ${days.join(', ')}`},
      days.map((n, i) => h('i', {class: n ? 'on' : null, title: `${n} snapshots, ${13 - i} days ago`, style: `height:${Math.round((n / max) * 100)}%`}))),
    h('div', {class: 'legend'}, h('span', {text: '14 days ago'}), h('span', {class: 'end', text: 'Today'})),
    chartData(['Day', 'Snapshots'], days.map((n, i) => [13 - i === 0 ? 'Today' : 13 - i === 1 ? 'Yesterday' : `${13 - i} days ago`, number.format(n)])),
    h('dl', {class: 'facts'},
      h('dt', {text: 'To expire'}), h('dd', {text: number.format(health.expirableSnapshots || 0)}),
      h('dt', {text: 'Branches'}), h('dd', {text: number.format(health.branches || 0)}),
      h('dt', {text: 'Tags'}), h('dd', {text: (health.tags || []).join(', ') || '—'})),
    h('p', {class: 'small-print', text: 'Branch and tag heads are never expired. They stay until a team member removes the branch or tag.'}));
}

function actionsList(actions) {
  if (!actions?.length) return h('p', {class: 'small muted', text: 'No actions.'});
  return h('ul', {class: 'actions-list'}, actions.map(a => h('li', {},
    h('span', {text: OPERATIONS[a.operation] || a.operation}), chip(ACTION_CLASS[a.status] || 'idle', statusLabel(a.status)),
    a.detail ? h('p', {text: a.detail}) : null,
    a.policy ? h('p', {class: 'small-print', text: `Policy ${a.policy.namespace}.${a.policy.name} (version ${a.policy.version}), on ${ATTACHED[a.policy.appliedAt]}`}) : null)));
}

function lastActionsCard(t) {
  return h('section', {class: 'card'}, h('div', {class: 'section-title'}, h('h2', {text: 'Last run on this table'}),
    t.lastRun && h('a', {class: 'small-print', href: `#/runs/${t.lastRun}`, text: 'Open run'})),
    t.lastActions.length ? actionsList(t.lastActions) : h('p', {class: 'small muted', text: 'Health checks read the table only. A dry run or maintenance lists its actions here.'}),
    t.lastMaintainedAt ? h('p', {class: 'small-print'}, 'Last maintained ', time(t.lastMaintainedAt)) : null);
}

function tableFacts(health) {
  return h('section', {class: 'card'}, h('h2', {text: 'Table'}), h('dl', {class: 'facts'},
    h('dt', {text: 'Format'}), h('dd', {text: `Iceberg v${health.formatVersion || '?'}`}),
    h('dt', {text: 'Partition fields'}), h('dd', {text: String(health.partitionFields ?? '—')}),
    h('dt', {text: 'Sort order'}), h('dd', {text: health.sortOrder ? 'yes: compaction sorts' : 'none: compaction bin-packs'}),
    h('dt', {text: 'Rows'}), h('dd', {text: number.format(health.records || 0)}),
    h('dt', {text: 'Current snapshot'}), h('dd', {text: health.currentSnapshotMs ? `${age(health.currentSnapshotMs)} ago` : '—'}),
    h('dt', {text: 'Manifests'}), h('dd', {text: number.format(health.manifests || 0)}),
    h('dt', {text: 'Delete files'}), h('dd', {text: `${number.format(health.positionDeleteFiles || 0)} position · ${number.format(health.equalityDeleteFiles || 0)} equality · ${number.format(health.deletionVectors || 0)} vectors`}),
    h('dt', {text: 'gc.enabled'}), h('dd', {text: health.gcEnabled === false ? 'false: history is kept' : 'true'}),
    h('dt', {text: 'Location'}), h('dd', {class: 'mono', text: health.location || '—'})));
}

// One run
async function renderRun(token) {
  const run = await api(`/runs/${route.id}`);
  const logs = await api(`/runs/${run.id}/logs?limit=2000`);
  if (token !== renderToken) return;
  crumbs([`${teamName(run.team)} · ${run.databaseName}`, `#/databases/${run.database}`], ['Run']);
  const active = ACTIVE.has(run.status), totals = run.summary?.totals || {};
  const previous = $('#run-log');
  const stick = !previous || previous.scrollTop + previous.clientHeight >= previous.scrollHeight - 24;
  const text = logs.lines.length ? logs.lines.join('\n') : active ? 'Waiting for output…' : 'No log for this run.';
  const log = h('pre', {id: 'run-log', class: 'log', tabindex: '0', 'aria-label': 'Run log', text});
  const stat = (label, value, sub) => h('div', {class: 'stat'}, h('span', {class: 'label', text: label}), h('span', {class: 'value', text: value}), sub && h('span', {class: 'sub', text: sub}));
  const maintain = run.mode !== 'inspect';
  const results = run.results || [];
  if (run.mode === 'dry-run') {
    // A dry run commits nothing, so its totals are what the planned actions would do.
    const planned = (operation, metric) => results.reduce((n, r) => n + r.actions.filter(a => a.operation === operation && a.status === 'planned')
      .reduce((m, a) => m + (Number(a.metrics?.[metric]) || 0), 0), 0);
    Object.assign(totals, {snapshotsExpired: planned('expireSnapshots', 'snapshots'), filesCompacted: planned('compaction', 'inputFiles'),
      filesWritten: planned('compaction', 'estimatedOutputFiles'), deleteFilesRemoved: planned('danglingDeletes', 'deleteFiles'),
      orphanFiles: planned('orphanFiles', 'files'), orphanBytes: planned('orphanFiles', 'bytes')});
  }
  watchStatus(run, `${MODES[run.mode]}: ${run.status}.`);
  paint(active,
    heading(`${run.databaseName} · ${LABELS[run.environment]} · ${run.scheduled ? 'scheduled' : run.triggeredBy}`, h('h1', {text: MODES[run.mode]}), null,
      h('a', {class: 'button ghost', href: `#/databases/${run.database}`, text: 'Back to database'}),
      active && isWriter(run.role) && h('button', {type: 'button', class: 'button danger', text: 'Stop run', onclick: async event => {
        event.target.disabled = true;
        try { await send(`/runs/${run.id}/cancel`, 'POST'); go(location.hash, ['Stopping the run…']); } catch (error) { failure(error); }
      }})),
    live('status', h('div', {class: 'status-line spaced'}, runChip(run.status), run.mode === 'dry-run' && h('span', {class: 'chip', text: 'Nothing changed'}),
      h('span', {class: 'small-print', text: `${duration(run)}${run.tables.length ? ` · ${run.tables.join(', ')}` : ''}`}))),
    live('error', run.error && h('div', {class: 'alert error', text: run.error})),
    live('stats', maintain && !active && h('div', {class: 'stats'},
      stat(run.mode === 'dry-run' ? 'Would expire' : 'Snapshots expired', number.format(totals.snapshotsExpired || 0)),
      stat(run.mode === 'dry-run' ? 'Would compact' : 'Files compacted', number.format(totals.filesCompacted || 0), totals.filesWritten ? `into ${number.format(totals.filesWritten)} files` : null),
      stat(run.mode === 'dry-run' ? 'Would remove' : 'Delete files removed', number.format(totals.deleteFilesRemoved || 0)),
      stat('Orphan files', number.format(totals.orphanFiles || 0), totals.orphanBytes ? bytes(totals.orphanBytes) : null))),
    h('div', {class: 'columns'},
      h('div', {class: 'stack'},
        live('results', h('section', {class: 'card table-scroll'}, h('div', {class: 'section-title'}, h('h2', {text: 'Per table'}),
          h('span', {class: 'small-print', text: `${number.format(totals.tables || results.length)} tables${totals.failed ? ` · ${totals.failed} failed` : ''}`})),
          results.length ? labelCells(h('table', {class: 'responsive'},
            h('thead', {}, h('tr', {}, h('th', {scope: 'col', text: 'Table'}), h('th', {scope: 'col', text: 'Status'}), h('th', {scope: 'col', text: maintain ? 'Actions' : 'Health'}))),
            h('tbody', {}, results.map(r => h('tr', {},
              h('td', {class: 'name-cell wide'}, h('a', {href: tableHref({database: run.database, name: r.name}), text: r.name}), r.error && h('p', {class: 'error-text', text: r.error})),
              h('td', {}, chip(r.status === 'success' ? 'success' : r.status === 'skipped' ? 'idle' : 'failed', statusLabel(r.status))),
              h('td', {class: 'wide'}, maintain ? actionsList(r.actions.filter(a => a.status !== 'off')) : h('span', {class: 'small muted', text: 'Health read'})))))))
            : h('p', {class: 'small muted', text: active ? 'Tables appear when the run finishes.' : 'No tables.'}))),
        h('section', {class: 'card'}, h('div', {class: 'section-title'}, h('h2', {text: 'Log'}),
          live('log-note', h('span', {class: 'small-print', text: active ? 'Updates every 2 seconds' : `Runner ${run.summary?.runnerVersion || '—'} · iceberg-go ${run.summary?.icebergGo || '—'}`}))), log)),
      h('div', {class: 'stack'},
        live('facts', h('section', {class: 'card'}, h('dl', {class: 'facts'},
          h('dt', {text: 'Kind'}), h('dd', {text: MODES[run.mode]}),
          h('dt', {text: 'Queued'}), h('dd', {}, time(run.createdAt)),
          h('dt', {text: 'Started'}), h('dd', {}, time(run.startedAt)),
          h('dt', {text: 'Finished'}), h('dd', {}, active ? '—' : time(run.finishedAt)),
          h('dt', {text: 'Started by'}), h('dd', {}, run.scheduled ? 'Schedule' : run.triggeredBy, run.agent && h('span', {class: 'agent', text: run.agent})),
          run.exitCode !== null && run.exitCode !== undefined && h('dt', {text: 'Exit code'}),
          run.exitCode !== null && run.exitCode !== undefined && h('dd', {text: String(run.exitCode)})))),
        h('section', {class: 'card'}, h('h2', {text: 'What a run changes'}),
          h('p', {class: 'small', text: run.mode === 'maintain' ? 'Compaction and manifest rewrites add snapshots that keep every row. Expiry removes snapshots older than the policy\'s age; their files go with a later orphan cleanup. A commit that conflicts with another writer is planned and tried again.' : 'Nothing: health checks and dry runs only read the catalog and storage, with a read-only token.'})))));
  // A poll keeps the log on the page and adds its new lines; it follows them only for a reader already at the bottom.
  const shown = $('#run-log') || log;
  if (shown !== log) appendLog(shown, text);
  else if (previous && !stick) log.scrollTop = previous.scrollTop;
  if (stick) shown.scrollTop = shown.scrollHeight;
  if (active) schedulePoll(2000);
}

// New lines are appended, so a reader's selection stays; a log that changed otherwise is replaced.
function appendLog(log, text) {
  const old = log.textContent;
  if (!text.startsWith(old)) log.textContent = text;
  else if (text.length > old.length) log.append(text.slice(old.length));
}

// Dialog
function confirmDialog(title, text, action, danger = false, extra = null, valid = null) {
  const dialog = $('#dialog');
  return new Promise(resolve => {
    const confirm = h('button', {type: 'submit', class: danger ? 'button danger primary' : 'button primary', text: action, disabled: valid ? !valid() : false});
    if (extra && valid) extra.addEventListener('input', () => { confirm.disabled = !valid(); });
    fill(dialog, h('form', {method: 'dialog', class: 'stack', onsubmit: event => { event.preventDefault(); dialog.close('ok'); }},
      h('h2', {id: 'dialog-title', text: title}), h('p', {text}), extra,
      h('div', {class: 'dialog-actions'}, h('button', {type: 'button', class: 'button ghost', text: 'Cancel', onclick: () => dialog.close('cancel')}), confirm)));
    dialog.onclose = () => resolve(dialog.returnValue === 'ok');
    dialog.returnValue = '';
    dialog.showModal();
    (extra || confirm).focus();
  });
}

// Sign out of the extension and of Keycloak.
async function signOut() {
  const result = await (await fetch('/auth/logout', {method: 'POST', headers: {'X-Iceberg-Maintenance': '1'}, credentials: 'same-origin'})).json();
  location.href = result.logoutUrl || '/';
}
window.addEventListener('hashchange', () => render());
IcebergAccount.mount($('#account'));
render();

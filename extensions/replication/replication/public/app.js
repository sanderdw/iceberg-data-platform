'use strict';
// The Replication page over the REST API: replications of your teams, their secrets, schedules and runs.
// Agents do the same through the MCP server; the server checks every permission again.
// Getting started, in the account menu: this extension's page in the platform's documentation.
const GUIDE = 'https://sanderdw.github.io/iceberg-data-platform/replication/';
const $ = selector => document.querySelector(selector);
const ENVIRONMENTS = ['development', 'acceptance', 'production'];
const LABELS = {development: 'Development', acceptance: 'Acceptance', production: 'Production'};
const SOURCE_LABELS = {postgres: 'PostgreSQL'};
// Shown so people see what comes; only PostgreSQL is available in this release.
const LATER = ['MySQL', 'MongoDB', 'SQL Server', 'Oracle'];
const WRITERS = ['writer', 'admin', 'bucket-admin'];
const ADMINS = ['admin', 'bucket-admin'];
const ACTIVE = new Set(['queued', 'running']);
const MODES = {cdc: 'Changes (CDC)', incremental: 'Incremental', full_refresh: 'Full copy'};
const DELETE_MODES = {
  pos: ['Positional deletes', 'Iceberg v2. Read correctly by DuckDB, PyIceberg and Polars in notebooks, Conversational BI and data shares.'],
  dv: ['Deletion vectors', 'Iceberg v3. Smaller delete files; every platform engine reads them, external readers need Iceberg v3 support.'],
};
const TLS = ['verify-full', 'verify-ca', 'require', 'disable'];
const CRON_PRESETS = [['Every 5 min', '*/5 * * * *'], ['Every 15 min', '*/15 * * * *'], ['Hourly', '0 * * * *'], ['Daily 02:00', '0 2 * * *']];
const BLANK = {host: 'db.example.com', port: 5432, database: 'app', username: 'olake_reader', password: '$secret:password',
               tls: 'verify-full', slot: 'iceberg_app', publication: 'iceberg_app'};
const number = new Intl.NumberFormat();
let me = null, templates = null, route = {}, poller = null, flash = null, renderToken = 0;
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
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat(Infinity)) if (child !== null && child !== undefined && child !== false) node.append(child);
  return node;
}
// replaceChildren would print "null" for skipped optional parts.
function fill(parent, ...children) { parent.replaceChildren(...children.flat(Infinity).filter(c => c !== null && c !== undefined && c !== false)); }

async function api(path, options = {}) {
  const write = options.method && options.method !== 'GET';
  const response = await fetch(`/api/v1${path}`, {
    ...options, credentials: 'same-origin',
    headers: {...(options.body ? {'Content-Type': 'application/json'} : {}), ...(write ? {'X-Iceberg-Replication': '1'} : {})},
  });
  const body = response.headers.get('content-type')?.includes('json') ? await response.json() : {};
  if (response.status === 401) { showSignin(); throw Object.assign(new Error(body.error || 'Sign in to continue.'), {signin: true}); }
  if (!response.ok) throw Object.assign(new Error(body.error || `Request failed (${response.status}).`), {code: body.code, detail: body.detail});
  return body;
}
const send = (path, method, body) => api(path, {method, body: body === undefined ? undefined : JSON.stringify(body)});

// Formatting. The API gives every time as an RFC 3339 string in UTC, or null.
function when(timestamp) {
  if (!timestamp) return '—';
  const date = new Date(timestamp), diff = (Date.now() - date) / 1000, ahead = diff < 0, d = Math.abs(diff);
  const text = d < 60 ? (ahead ? 'in a moment' : 'just now') : d < 3600 ? `${Math.round(d / 60)} min` : d < 86400 ? `${Math.round(d / 3600)} h` : null;
  if (!text) return date.toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'});
  return d < 60 ? text : ahead ? `in ${text}` : `${text} ago`;
}
function time(timestamp) {
  return h('time', {datetime: timestamp || null,
                    title: timestamp ? new Date(timestamp).toLocaleString(undefined, {dateStyle: 'full', timeStyle: 'long'}) : null,
                    text: when(timestamp)});
}
function duration(run) {
  if (!run.startedAt) return '—';
  const s = Math.max(0, Math.round(((run.finishedAt ? new Date(run.finishedAt) : Date.now()) - new Date(run.startedAt)) / 1000));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${s % 60} s`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
}
// A status colours its dot and its words (design-system.css): success, warning, fail, or grey for the rest.
const TONES = {success: 'success', set: 'success', queued: 'warning', running: 'warning', incomplete: 'warning', partial: 'warning',
  missing: 'warning', warning: 'warning', failed: 'fail', error: 'fail', fail: 'fail'};
const RUN_LABELS = {success: 'Succeeded', cancelled: 'Stopped'};
function statusLabel(status) { return RUN_LABELS[status] || (status ? status[0].toUpperCase() + status.slice(1) : ''); }
function chip(status, label) {
  const tone = TONES[status] || 'idle';
  return h('span', {class: `chip ${tone}`}, h('i', {class: `status-dot ${tone}`, 'aria-hidden': 'true'}), label || statusLabel(status));
}
// An on/off setting is a switch: a button with role="switch", named by the label around it.
function sw(checked) {
  return h('button', {type: 'button', class: 'switch', role: 'switch', 'aria-checked': String(checked),
    onclick: event => { const next = event.currentTarget.getAttribute('aria-checked') !== 'true'; event.currentTarget.setAttribute('aria-checked', String(next)); edited = true; }});
}
const switchedOn = control => control.getAttribute('aria-checked') === 'true';
function typeChip(type) { return h('span', {class: 'chip type', text: SOURCE_LABELS[type] || type}); }
const STATUS_LABELS = {incomplete: 'continues next run'};
function target(p) {
  return h('span', {class: 'target'}, p.databaseName || p.database, h('span', {class: 'sep', 'aria-hidden': 'true', text: '›'}),
           h('span', {class: 'visually-hidden', text: ' namespace '}), p.namespace);
}
function teamName(id) { return (me?.memberships.find(m => m.team === id) || {}).teamName || id; }
function membership(team) { return me.memberships.find(m => m.team === team); }
const isAdmin = role => ADMINS.includes(role);
const isWriter = role => WRITERS.includes(role);
function enabledIn(team) { return (me?.enabledEnvironments.find(e => e.team === team) || {}).environments || []; }
function written(run) { return run?.summary?.recordsWritten !== undefined ? number.format(run.summary.recordsWritten) : '—'; }
function source(p) { return `${p.source.host}:${p.source.port}/${p.source.database}`; }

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
  if (parts[0] === 'new') return {page: 'new', template: params.get('template')};
  if (parts[0] === 'replications' && parts[1]) return {page: parts[2] === 'edit' ? 'edit' : 'replication', id: parts[1]};
  if (parts[0] === 'runs' && parts[1]) return {page: 'run', id: parts[1]};
  if (parts[0] === 'settings') return {page: 'settings', section: parts[1] || '', team: params.get('team') || ''};
  return {page: 'list', team: params.get('team') || '', environment: ENVIRONMENTS.includes(params.get('environment')) ? params.get('environment') : ''};
}
function crumbs(...items) {
  fill($('#crumbs'), h('a', {href: '#/', text: 'Replications'}),
       items.flatMap(([text, href]) => [' / ', href ? h('a', {href, text}) : h('span', {text, 'aria-current': 'page'})]));
}
function heading(eyebrow, title, text, ...actions) {
  return h('section', {class: 'page-heading'},
    h('div', {}, eyebrow && h('p', {class: 'eyebrow', text: eyebrow}), title, text && h('p', {text})),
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
  document.title = name && name !== 'Replication' ? `${name} · Replication` : 'Replication · Iceberg Data Platform';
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
        title: 'Replication', request: (method, path) => send(path, method),
        enables: 'Its replications write data into the team\'s databases of this environment as the team\'s service account.',
        disables: 'Replications can no longer run here and their schedules stop. Replications, their runs and the tables they wrote stay.',
        onChange: async () => { me = await api('/me'); if (environmentChanged) environmentChanged(); else render(true); }});
      IcebergSettings.link($('#settings-link'));
    }
    show('page');
    // A poll leaves the notice alone.
    if (!poll) { if (flash) { notice(...flash); flash = null; } else notice(''); }
    const pages = {list: renderList, new: renderEditor, edit: renderEditor, replication: renderReplication, run: renderRun,
                   settings: renderSettings};
    await pages[route.page](token);
    if (token === renderToken && !poll) arrive(keep);
  } catch (error) {
    if (error.signin) return;
    if (!me) { show('loading'); Object.assign($('#loading p'), {className: 'notice error', textContent: error.message}); return; }
    show('page'); failure(error);
  }
}
function go(hash, message) { if (message) flash = message; if (location.hash === hash) render(true); else location.hash = hash; }

// Replications
async function renderList(token) {
  crumbs();
  const query = new URLSearchParams();
  if (route.team) query.set('team', route.team);
  if (route.environment) query.set('environment', route.environment);
  const {replications} = await api(`/replications?${query}`);
  if (token !== renderToken) return;
  const adminTeams = me.memberships.filter(m => isAdmin(m.role));
  const setFilter = changes => {
    const next = new URLSearchParams({team: route.team, environment: route.environment, ...changes});
    for (const [k, v] of [...next]) if (!v) next.delete(k);
    location.hash = `#/?${next}`;
  };
  const filters = h('div', {class: 'filters'},
    me.memberships.length > 1 && h('label', {class: 'field-inline'}, h('span', {class: 'visually-hidden', text: 'Team'}),
      h('select', {class: 'pill', onchange: e => setFilter({team: e.target.value})},
        h('option', {value: '', text: 'All teams'}),
        me.memberships.map(m => h('option', {value: m.team, text: m.teamName, selected: m.team === route.team})))),
    h('div', {class: 'segmented', role: 'group', 'aria-label': 'Environment'},
      [['', 'All'], ...ENVIRONMENTS.map(e => [e, LABELS[e]])].map(([value, label]) =>
        h('button', {type: 'button', 'aria-pressed': String(route.environment === value), text: label, onclick: () => setFilter({environment: value})}))));
  const body = replications.length ? replicationTable(replications) : emptyState(adminTeams.length > 0);
  const active = replications.some(p => ACTIVE.has(p.lastRun?.status));
  paint(active,
    heading(null, h('h1', {text: 'Replication'}),
      'Keep operational databases in step with your teams\' Iceberg databases. Each run reads the changes since the last one, writes them as the team\'s service account and stops. For APIs, files and one-time loads, use Ingestion (dlt).',
      adminTeams.length && replications.length ? h('a', {class: 'button primary', href: '#/new', text: 'New replication'}) : null),
    live('filters', filters), live('list', body), h('div', {class: 'columns even'}, deletedRowsCard(), agentCard()));
  if (active) schedulePoll(4000);
}

function lastRunCell(run) {
  if (!run) return h('span', {class: 'muted small', text: 'Never run'});
  const detail = run.status === 'incomplete' ? 'first copy continues next run' : run.error ? run.error
    : `${written(run)} rows written`;
  return h('div', {class: 'run-cell'},
    h('a', {href: `#/runs/${run.id}`, class: 'plain-link'}, chip(run.status)),
    h('span', {class: `small-print ${run.error ? 'error-text' : ''}`}, `${detail} · `, time(run.createdAt)));
}

function replicationTable(replications) {
  return h('div', {class: 'card table-scroll'}, labelCells(h('table', {class: 'responsive'},
    h('thead', {}, h('tr', {}, ['Replication', 'Source', 'Into', 'Read up to', 'Schedule', 'Last run'].map(t => h('th', {scope: 'col', text: t})))),
    h('tbody', {}, replications.map(p => h('tr', {},
      h('td', {class: 'name-cell wide'}, h('a', {href: `#/replications/${p.id}`, text: p.name}),
        h('p', {text: `${teamName(p.team)} · ${LABELS[p.environment]} · ${Object.keys(p.tables).length} tables`}),
        p.secretsMissing.length ? h('p', {class: 'error-text', text: 'Needs its password'})
          : !Object.keys(p.tables).length ? h('p', {class: 'error-text', text: 'Check the source and choose tables'}) : null),
      h('td', {}, typeChip(p.sourceType), h('p', {class: 'small-print mono', text: source(p)})),
      h('td', {}, target(p)),
      h('td', {class: 'mono nowrap', text: p.lastRun?.summary?.readUpTo || '—'}),
      h('td', {class: 'mono nowrap'}, p.schedule ? h('span', {title: p.schedule.nextRunAt ? `Next run ${new Date(p.schedule.nextRunAt).toLocaleString()}` : null},
        p.schedule.enabled ? p.schedule.cron : `${p.schedule.cron} (paused)`) : h('span', {class: 'muted', text: '—'})),
      h('td', {class: 'wide'}, lastRunCell(p.lastRun))))))));
}

function emptyState(admin) {
  return h('section', {class: 'card empty-state'},
    h('h2', {text: 'No replications yet: keep a database in step, without code'}),
    h('p', {text: 'A replication connects to an operational database and follows its changes: inserts, updates and deletes from PostgreSQL\'s write-ahead log, or rows whose cursor column grew. Runs happen in an isolated container as the team\'s service account, now or on a schedule.'}),
    h('ol', {class: 'how'},
      h('li', {}, h('span', {text: '1'}), 'Connect a source and set its password'),
      h('li', {}, h('span', {text: '2'}), 'Check the source and choose tables'),
      h('li', {}, h('span', {text: '3'}), 'Run it every few minutes')),
    admin ? h('div', {class: 'actions'}, h('a', {class: 'button primary', href: '#/new', text: 'New replication'}))
      : h('p', {class: 'small-print', text: 'A team administrator creates replications. You can follow their runs here.'}));
}

function deletedRowsCard() {
  return h('section', {class: 'card agent-hint'},
    h('h2', {text: 'How deleted rows look'}),
    h('p', {class: 'small'}, 'A row deleted in the source stays in the Iceberg table with ', h('code', {text: "_op_type = 'd'"}),
      '. Filter on ', h('code', {text: "_op_type <> 'd'"}), ' for the current rows, in a semantic model, a dbt model or a data share.'),
    h('p', {class: 'small-print', text: 'OLake adds _olake_id, _olake_timestamp, _op_type, _cdc_lsn and _cdc_timestamp to every table.'}));
}

// Where Replication is enabled, with Enable and Disable for team administrators (Settings › Environments, the page every extension shares).
function renderSettings() {
  crumbs(['Settings']);
  environmentChanged = () => {};
  IcebergSettings.mount($('#content'), me.memberships, {team: route.team, section: route.section});
}

function agentCard() {
  return h('section', {class: 'card agent-hint'},
    h('h2', {text: 'Connect an AI agent'}),
    h('p', {class: 'small', text: 'Every action here is also an MCP tool and a REST operation, with your permissions. The replication skill guides an agent from a source check to a first sync.'}),
    h('pre', {text: `Address    ${location.origin}/mcp\nClient ID  iceberg-replication-mcp`}),
    h('p', {class: 'small-print'}, h('a', {href: 'https://sanderdw.github.io/iceberg-data-platform/ai-agents/', target: '_blank', rel: 'noopener', text: 'How to connect your agent'}), ' · API reference: ', h('a', {href: '/api/v1/openapi.json', text: '/api/v1/openapi.json'})));
}

// New and edit: where it connects and where it writes. Tables are chosen after a source check.
async function renderEditor(token) {
  const editing = route.page === 'edit';
  const existing = editing ? await api(`/replications/${route.id}`) : null;
  templates = templates || (await api('/templates')).templates;
  if (token !== renderToken) return;
  const adminTeams = me.memberships.filter(m => isAdmin(m.role));
  if (!editing && !adminTeams.length) {
    crumbs(['New replication']);
    return fill($('#content'), heading('New replication', h('h1', {text: 'Only team administrators create replications'}),
      'Ask an administrator of your team, or follow existing replications.', h('a', {class: 'button', href: '#/', text: 'Back to replications'})));
  }
  crumbs(...(editing ? [[`${teamName(existing.team)} · ${existing.name}`, `#/replications/${existing.id}`], ['Edit']] : [['New replication']]));
  const template = !editing ? templates.find(t => t.id === (route.template || 'postgres-cdc')) : null;
  const start = editing ? existing : {
    team: route.team || adminTeams[0].team, environment: 'development', name: '', description: '',
    namespace: template?.namespace || 'raw_app', source: {...BLANK, ...(template?.source || {})},
    options: template?.options || {deleteMode: 'pos', firstRun: 'copy'}};
  const state = {team: editing ? existing.team : (adminTeams.find(m => m.team === start.team) || adminTeams[0]).team,
                 environment: start.environment};
  const src = start.source;

  const teamSelect = h('select', {id: 'f-team', disabled: editing, onchange: e => { state.team = e.target.value; refreshDatabases(); }},
    (editing ? me.memberships.filter(m => m.team === existing.team) : adminTeams).map(m => h('option', {value: m.team, text: m.teamName, selected: m.team === state.team})));
  const envSelect = h('select', {id: 'f-env', disabled: editing, onchange: e => { state.environment = e.target.value; refreshDatabases(); }},
    ENVIRONMENTS.map(env => h('option', {value: env, text: LABELS[env], selected: env === state.environment})));
  const dbSelect = h('select', {id: 'f-db'});
  const envNotice = h('div');
  function refreshDatabases() {
    const dbs = me.databases.filter(d => d.team === state.team && d.environment === state.environment);
    const current = dbSelect.value || (editing ? existing.database : '');
    fill(dbSelect, dbs.length ? dbs.map(d => h('option', {value: d.id, text: d.name, selected: d.id === current})) : h('option', {value: '', text: 'No databases in this environment'}));
    dbSelect.disabled = !dbs.length;
    fill(envNotice, enabledIn(state.team).includes(state.environment) ? null : IcebergSettings.notice(membership(state.team), state.environment));
  }
  const input = (id, value, extra = {}) => h('input', {id, value: value ?? '', autocomplete: 'off', spellcheck: 'false', ...extra});
  const f = {
    name: input('f-name', start.name, {maxlength: 64, required: true, placeholder: 'crm-orders'}),
    description: input('f-desc', start.description, {maxlength: 500, placeholder: 'What it keeps in step and why'}),
    namespace: input('f-ns', start.namespace, {maxlength: 64, pattern: '[a-z_][a-z0-9_]*'}),
    host: input('f-host', src.host, {maxlength: 253}),
    port: input('f-port', src.port, {type: 'number', min: 1, max: 65535}),
    database: input('f-database', src.database, {maxlength: 63}),
    username: input('f-user', src.username, {maxlength: 128}),
    tls: h('select', {id: 'f-tls', onchange: () => { caField.hidden = !f.tls.value.startsWith('verify'); }},
      TLS.map(v => h('option', {value: v, text: v, selected: (src.tls || 'verify-full') === v}))),
    ca: h('textarea', {id: 'f-ca', rows: 4, spellcheck: 'false', placeholder: '-----BEGIN CERTIFICATE-----'}),
    slot: input('f-slot', src.slot, {maxlength: 63, placeholder: 'iceberg_app'}),
    publication: input('f-pub', src.publication, {maxlength: 63, placeholder: 'iceberg_app'}),
    firstRun: h('select', {id: 'f-first'},
      h('option', {value: 'copy', text: 'Copy rows, then changes', selected: start.options.firstRun !== 'changes'}),
      h('option', {value: 'changes', text: 'Only new changes', selected: start.options.firstRun === 'changes'})),
  };
  const modes = Object.entries(DELETE_MODES).map(([value, [title, text]]) => h('label', {class: 'mode'},
    h('input', {type: 'radio', name: 'delete-mode', value, checked: (start.options.deleteMode || 'pos') === value}),
    h('span', {}, h('span', {class: 'title'}, h('strong', {text: title}), value === 'pos' && h('span', {class: 'chip', text: 'Recommended'})), h('small', {text}))));
  modes.push(h('label', {class: 'mode off'}, h('input', {type: 'radio', name: 'delete-mode', disabled: true}),
    h('span', {}, h('span', {class: 'title'}, h('strong', {text: 'Equality deletes'}), h('span', {class: 'chip', text: 'Not offered'})),
      h('small', {text: 'PyIceberg and Polars refuse tables with equality deletes, so notebooks and semantic models would fail.'}))));
  const result = h('div', {class: 'result', role: 'alert'});
  const field = (label, control, help) => h('label', {class: 'field'}, h('span', {text: label}), control, help && h('span', {class: 'help', text: help}));
  f.ca.value = src.caCertificate || '';
  const caField = field('CA certificate (optional)', f.ca,
    'For verify-full and verify-ca. Empty: the public certificate authorities. Managed databases such as Amazon RDS need their provider\'s CA certificate in PEM.');
  caField.hidden = !(src.tls || 'verify-full').startsWith('verify');

  function body() {
    const deleteMode = document.querySelector('input[name="delete-mode"]:checked')?.value || 'pos';
    const sourceValue = {host: f.host.value.trim(), port: Number(f.port.value) || 5432, database: f.database.value.trim(),
      username: f.username.value.trim(), password: '$secret:password', tls: f.tls.value};
    if (f.tls.value.startsWith('verify') && f.ca.value.trim()) sourceValue.caCertificate = f.ca.value.trim();
    if (f.slot.value.trim()) sourceValue.slot = f.slot.value.trim();
    if (f.publication.value.trim()) sourceValue.publication = f.publication.value.trim();
    return {source: sourceValue, options: {deleteMode, firstRun: f.firstRun.value}, name: f.name.value.trim(),
            description: f.description.value.trim(), namespace: f.namespace.value.trim(), database: dbSelect.value};
  }
  // The controls an error's detail.field names.
  const fields = {name: f.name, description: f.description, namespace: f.namespace, database: dbSelect,
    'source.host': f.host, 'source.port': f.port, 'source.database': f.database, 'source.username': f.username,
    'source.tls': f.tls, 'source.caCertificate': f.ca, 'source.slot': f.slot, 'source.publication': f.publication};
  async function save(event) {
    event.preventDefault();
    const data = body();
    if (!data.name) return formError(result, {message: 'Give the replication a name.', detail: {field: 'name'}}, fields);
    const button = event.submitter; if (button) button.disabled = true;
    try {
      if (editing) {
        const changed = await send(`/replications/${existing.id}`, 'PATCH', {...data, expectedRevision: existing.revision});
        go(`#/replications/${existing.id}`, [changed.hint || 'Saved. The next run uses the new settings.']);
      } else {
        const created = await send('/replications', 'POST', {...data, team: state.team, environment: state.environment, sourceType: 'postgres'});
        go(`#/replications/${created.id}`, ['Created. Set the password, then check the source.']);
      }
    } catch (error) {
      formError(result, error, fields);
    } finally { if (button) button.disabled = false; }
  }
  const form = h('form', {class: 'stack', onsubmit: save, novalidate: true},
    h('div', {class: 'columns'},
      h('div', {class: 'stack'},
        h('section', {class: 'card'},
          h('div', {class: 'field'}, h('span', {text: 'Source type'}),
            h('div', {class: 'segmented wrap', role: 'group', 'aria-label': 'Source type'},
              h('button', {type: 'button', 'aria-pressed': 'true', text: 'PostgreSQL'}),
              LATER.map(name => h('button', {type: 'button', disabled: true, title: 'Coming later'}, name, h('span', {class: 'off', text: ' · later'}))))),
          h('div', {class: 'form-grid'},
            field('Host', f.host), field('Port', f.port), field('Database', f.database),
            field('User', f.username), field('Password', h('input', {type: 'password', disabled: true, placeholder: 'Set after saving'}),
              'Write-only. Stored encrypted; never shown again.'),
            field('TLS', f.tls)),
          caField,
          h('h3', {text: 'Change data capture'}),
          h('div', {class: 'form-grid'}, field('Replication slot', f.slot), field('Publication', f.publication)),
          h('p', {class: 'small-print', text: 'Leave both empty for incremental and full copies only. The slot keeps change log on the source until a run has stored it; delete the slot when you delete the replication.'})),
        h('section', {class: 'card'},
          h('h2', {text: 'Where it writes'}),
          h('div', {class: 'form-grid'},
            field('Name', f.name), field('Team', teamSelect), h('label', {class: 'field'}, h('span', {text: 'Environment'}), envSelect),
            field('Database', dbSelect), field('Namespace', f.namespace, 'Lowercase, such as raw_crm.'), field('First run', f.firstRun)),
          field('Description', f.description))),
      h('div', {class: 'stack'},
        h('fieldset', {class: 'card modes'}, h('legend', {text: 'How updates and deletes are written'}), modes),
        template && h('section', {class: 'card'}, h('h2', {text: 'Set up the source'}),
          h('p', {class: 'small', text: 'The database owner runs this once. The replication page shows it again for the tables you choose.'}),
          h('pre', {class: 'code', text: template.setupSql})))),
    result,
    h('div', {class: 'actions'},
      h('button', {type: 'submit', class: 'button primary', text: editing ? 'Save changes' : 'Create replication'}),
      h('a', {class: 'button ghost', href: editing ? `#/replications/${existing.id}` : '#/', text: 'Cancel'})));
  refreshDatabases();
  environmentChanged = refreshDatabases;
  fill($('#content'), heading(editing ? 'Edit replication' : 'New replication',
    h('h1', {text: editing ? existing.name : 'Connect a source'}),
    editing ? 'Changes apply from the next run. A new host or user removes the password; a new source, slot, database or namespace copies everything again.'
      : 'Where the replication connects and where it writes. Then set the password, check the source and choose its tables.'), envNotice, form);
}

// One replication
async function renderReplication(token) {
  const p = await api(`/replications/${route.id}`);
  // The tables a run wrote are its results, which only the run itself carries.
  const last = p.lastRun ? await api(`/runs/${p.lastRun.id}`) : null;
  if (token !== renderToken) return;
  crumbs([`${teamName(p.team)} · ${p.name}`]);
  const writer = isWriter(p.role), admin = isAdmin(p.role);
  const active = p.recentRuns.find(r => ACTIVE.has(r.status));
  const enabled = enabledIn(p.team).includes(p.environment);
  const hasTables = Object.keys(p.tables).length > 0;
  const blocked = p.secretsMissing.length ? 'Set the password first.' : !enabled ? 'Not enabled in this environment.'
    : active ? 'A run is in progress.' : '';
  const start = async (event, path, body, message) => {
    event.target.disabled = true;
    try { await send(`/replications/${p.id}/${path}`, 'POST', body); go(location.hash, [message]); }
    catch (error) { failure(error); event.target.disabled = false; }
  };
  // Why Run now is off, in words beside the buttons.
  const noTables = writer && !hasTables ? 'Choose tables first: check the source, then pick them under Tables.' : '';
  const runButton = writer && h('button', {type: 'button', class: 'button primary', text: active?.kind === 'sync' ? 'Running…' : 'Run now',
    disabled: Boolean(blocked || noTables), 'aria-describedby': blocked || noTables ? 'blocked-reason' : null,
    onclick: e => start(e, 'runs', {}, 'Run started.')});
  const checkButton = writer && h('button', {type: 'button', class: 'button', text: active?.kind === 'check' ? 'Checking…' : 'Check source',
    disabled: Boolean(blocked), 'aria-describedby': blocked ? 'blocked-reason' : null, onclick: e => start(e, 'check', undefined, 'Checking the source…')});
  watchStatus(p.recentRuns[0], p.recentRuns[0] && `${p.recentRuns[0].kind === 'check' ? 'Source check' : 'Run'}: ${p.recentRuns[0].status}.`);
  paint(Boolean(active),
    heading(`${teamName(p.team)} · ${LABELS[p.environment]}`,
      h('h1', {text: p.name}), p.description,
      admin && h('a', {class: 'button', href: `#/replications/${p.id}/edit`, text: 'Edit'}), checkButton, runButton),
    enabled ? null : IcebergSettings.notice(membership(p.team), p.environment),
    live('status', h('div', {class: 'status-line spaced'}, p.lastRun ? chip(p.lastRun.status, `Last run: ${statusLabel(p.lastRun.status).toLowerCase()}`) : chip('idle', 'Never run'),
      typeChip(p.sourceType), h('span', {class: 'chip', text: p.options.deleteMode === 'dv' ? 'Deletion vectors' : 'Positional deletes'}),
      p.schedule && h('span', {class: 'chip', text: p.schedule.enabled ? `${p.schedule.cron} UTC` : 'Schedule paused'}),
      (blocked || noTables) && h('span', {id: 'blocked-reason', class: 'small-print', text: blocked || noTables}))),
    // Advice about the source, not an error: a grey note.
    live('warnings', p.warnings.length && h('div', {class: 'notice'}, h('ul', {class: 'plain'}, p.warnings.map(w => h('li', {text: w}))))),
    h('div', {class: 'columns'},
      h('div', {class: 'stack'},
        live('last', hasTables && lastRunCard(p, last)),
        tablesCard(p),
        h('section', {class: 'card'}, h('div', {class: 'section-title'}, h('h2', {text: 'Runs'}), h('span', {class: 'small-print', text: 'Newest first'})),
          live('runs', runsTable(p.recentRuns)))),
      h('div', {class: 'stack'}, live('settings', settingsCard(p)), secretsCard(p), live('checks', checkCard(p)), scheduleCard(p), admin && deleteCard(p))));
  if (active) schedulePoll(3000);
}

function stat(label, value) { return h('div', {class: 'stat'}, h('span', {class: 'eyebrow', text: label}), h('b', {text: value})); }

function lastRunCard(p, run) {
  if (!run) return h('section', {class: 'card'}, h('h2', {text: 'Last run'}), h('p', {class: 'small muted', text: 'Not run yet. Run it now, or schedule it.'}));
  const s = run.summary || {}, tables = run.results || [];
  return h('section', {class: 'card'},
    h('div', {class: 'section-title'}, h('h2', {text: 'Last run'}),
      h('span', {class: 'small-print'}, time(run.finishedAt || run.createdAt), ` · ${duration(run)}`)),
    run.error && h('p', {class: 'error-text', text: run.error}),
    run.status === 'incomplete' && h('p', {class: 'small', text: 'The first copy stopped at the time limit; the next run continues where it stopped.'}),
    h('div', {class: 'stats'},
      stat('Changes read', number.format(s.recordsRead || 0)), stat('Rows written', number.format(s.recordsWritten || 0)),
      stat('Replaced or deleted', number.format(tables.reduce((n, t) => n + t.replaced, 0))), stat('Read up to', s.readUpTo || '—')),
    tables.length ? tableCounts(p, tables) : null);
}

function tableCounts(p, tables) {
  return h('div', {class: 'table-scroll'}, labelCells(h('table', {class: 'responsive'},
    h('thead', {}, h('tr', {}, h('th', {scope: 'col', text: 'Iceberg table'}), h('th', {scope: 'col', class: 'number', text: 'Rows written'}),
      h('th', {scope: 'col', class: 'number', text: 'Replaced or deleted'}), h('th', {scope: 'col', class: 'number', text: 'Delete files'}))),
    h('tbody', {}, tables.map(t => h('tr', {},
      h('td', {class: 'mono'}, `${p.namespace}.${t.table}`, h('p', {class: 'small-print', text: `from ${t.name}`})),
      h('td', {class: 'number', text: number.format(t.records)}), h('td', {class: 'number', text: number.format(t.replaced)}),
      h('td', {class: 'number', text: number.format(t.deleteFiles)})))))));
}

// The tables a replication keeps in step, chosen from the last source check.
function tablesCard(p) {
  const admin = isAdmin(p.role), discovered = p.lastCheck?.tables || [];
  const cdc = Boolean(p.source.slot && p.source.publication);
  const names = [...new Set([...discovered.map(t => t.name), ...Object.keys(p.tables)])].sort();
  if (!names.length) {
    return h('section', {class: 'card'}, h('h2', {text: 'Tables'}),
      h('p', {class: 'small', text: p.lastCheck ? 'The last source check found no tables the account can read.' : 'Check the source to list the tables it can replicate.'}));
  }
  // The controls an error's detail.field names: tables.<name> is the row's sync mode.
  const choice = {}, fields = {};
  const rowsFor = names.map(name => {
    const info = discovered.find(t => t.name === name) || {primaryKey: [], cursorFields: [], modes: Object.keys(MODES)};
    const spec = p.tables[name];
    const c = choice[name] = {selected: Boolean(spec), mode: spec?.mode || (cdc ? 'cdc' : 'incremental'), cursor: spec?.cursor || '',
      partition: spec?.partition || '', table: spec?.table || name.split('.')[1].toLowerCase()};
    const modes = Object.keys(MODES).filter(m => (info.modes || []).includes(m) && (m !== 'cdc' || cdc));
    const cursor = h('select', {class: 'input', 'aria-label': `Cursor column of ${name}`, disabled: !admin || c.mode !== 'incremental', onchange: e => { c.cursor = e.target.value; }},
      h('option', {value: '', text: '—'}), (info.cursorFields || []).map(col => h('option', {value: col, text: col, selected: col === c.cursor})));
    const mode = h('select', {class: 'input', 'aria-label': `How ${name} is kept in step`, disabled: !admin, onchange: e => { c.mode = e.target.value; cursor.disabled = c.mode !== 'incremental'; }},
      modes.map(m => h('option', {value: m, text: MODES[m], selected: m === c.mode})));
    const table = h('input', {class: 'input', value: c.table, disabled: !admin, 'aria-label': `Iceberg table for ${name}`, oninput: e => { c.table = e.target.value.trim(); }});
    const partition = h('input', {class: 'input', value: c.partition, disabled: !admin, placeholder: '/{created_at,month}', 'aria-label': `Partition of ${name}`,
      oninput: e => { c.partition = e.target.value.trim(); }});
    Object.assign(fields, {[`tables.${name}`]: mode, [`tables.${name}.mode`]: mode, [`tables.${name}.cursor`]: cursor,
      [`tables.${name}.table`]: table, [`tables.${name}.partition`]: partition});
    return h('tr', {},
      h('td', {}, h('input', {type: 'checkbox', checked: c.selected, disabled: !admin, 'aria-label': `Replicate ${name}`, onchange: e => { c.selected = e.target.checked; }})),
      h('td', {class: 'mono'}, name, !discovered.find(t => t.name === name) && p.lastCheck ? h('p', {class: 'error-text', text: 'Not found in the last check'}) : null),
      h('td', {class: 'mono'}, info.primaryKey?.length ? info.primaryKey.join(', ') : chip('warning', 'No key')),
      h('td', {}, mode), h('td', {}, cursor), h('td', {}, table), h('td', {}, partition));
  });
  const result = h('div', {class: 'result', role: 'alert'});
  async function save(event) {
    event.preventDefault();
    const tables = {};
    for (const [name, c] of Object.entries(choice)) {
      if (!c.selected) continue;
      tables[name] = {mode: c.mode, table: c.table || undefined, ...(c.mode === 'incremental' ? {cursor: c.cursor} : {}),
                      ...(c.partition ? {partition: c.partition} : {})};
    }
    try {
      const changed = await send(`/replications/${p.id}`, 'PATCH', {tables, expectedRevision: p.revision});
      go(location.hash, [changed.hint || `${Object.keys(tables).length} tables chosen.`]);
    } catch (error) { formError(result, error, fields); }
  }
  return h('section', {class: 'card'},
    h('div', {class: 'section-title'}, h('h2', {text: `Tables`}), h('span', {class: 'small-print', text: `${Object.keys(p.tables).length} of ${names.length} chosen`})),
    h('form', {onsubmit: save},
      h('div', {class: 'table-scroll'}, h('table', {class: 'hints'},
        h('thead', {}, h('tr', {}, h('th', {scope: 'col'}, h('span', {class: 'visually-hidden', text: 'Chosen'})),
          ['Source table', 'Primary key', 'Sync', 'Cursor', 'Iceberg table', 'Partition'].map(t => h('th', {scope: 'col', text: t})))),
        h('tbody', {}, rowsFor))),
      h('p', {class: 'small-print', text: `Tables land in ${p.databaseName || p.database} › ${p.namespace}. A table without a primary key is appended to. Partitioned change-capture tables need REPLICA IDENTITY FULL at the source.`}),
      admin && h('div', {class: 'actions'}, h('button', {type: 'submit', class: 'button small', text: 'Save tables'})), result));
}

function checkCard(p) {
  const c = p.lastCheck;
  const items = (c?.checks || []).map(item => h('div', {class: 'check-row'},
    h('i', {class: `status-dot ${item.passed ? 'success' : item.required ? 'fail' : 'warning'}`, 'aria-hidden': 'true'}),
    h('div', {}, h('div', {text: item.name.replaceAll('_', ' ')}),
      h('p', {class: 'small-print', text: item.passed ? item.currentValue : `${item.currentValue} · wanted: ${item.recommendedValue}`})),
    // The result in words, not only in the dot's colour.
    h('span', {class: `chip ${item.passed ? 'success' : item.required ? 'fail' : 'warning'}`,
      text: item.passed ? 'Passed' : item.required ? 'Failed, required' : 'Failed, advised'})));
  return h('section', {class: 'card'},
    h('div', {class: 'section-title'}, h('h2', {text: 'Source checks'}), c && h('span', {class: 'small-print'}, 'Checked ', time(c.checkedAt))),
    !c ? h('p', {class: 'small', text: 'Not checked yet. Set the password, then Check source.'})
      : !c.connected ? h('p', {class: 'error-text', text: c.message || 'Could not connect.'})
        : [items, c.ready ? null : h('p', {class: 'small', text: c.message || ''})],
    h('h3', {text: 'Set up the source'}),
    h('p', {class: 'small', text: 'Ask the database owner to run this once, then check again.'}),
    h('pre', {class: 'code', text: p.setupSql}),
    h('button', {type: 'button', class: 'button small', text: 'Copy SQL', onclick: async () => {
      try { await navigator.clipboard.writeText(p.setupSql); notice('Setup SQL copied.'); } catch { notice('Copy the SQL by hand.', 'error'); }
    }}));
}

function settingsCard(p) {
  return h('section', {class: 'card'}, h('h2', {text: 'Replication'}), h('dl', {class: 'facts'},
    h('dt', {text: 'Source'}), h('dd', {text: source(p)}),
    h('dt', {text: 'User'}), h('dd', {text: `${p.source.username} · TLS ${p.source.tls}${p.source.tls.startsWith('verify') ? (p.source.caCertificate ? ', own CA' : ', public CAs') : ''}`}),
    h('dt', {text: 'Into'}), h('dd', {}, target(p)),
    h('dt', {text: 'Slot'}), h('dd', {text: p.source.slot || '— (no change data capture)'}),
    h('dt', {text: 'Publication'}), h('dd', {text: p.source.publication || '—'}),
    h('dt', {text: 'First run'}), h('dd', {text: p.options.firstRun === 'changes' ? 'Only changes from then on' : 'Existing rows, then changes'}),
    h('dt', {text: 'Runs as'}), h('dd', {text: `${teamName(p.team)} service account (${p.environment})`}),
    h('dt', {text: 'Changed'}), h('dd', {}, `${p.updatedBy}, `, time(p.updatedAt))));
}

function runsTable(runs) {
  if (!runs.length) return h('p', {class: 'muted small', text: 'No runs yet.'});
  return h('div', {class: 'table-scroll'}, labelCells(h('table', {class: 'responsive'},
    h('thead', {}, h('tr', {}, h('th', {scope: 'col', text: 'Status'}), h('th', {scope: 'col', text: 'Started'}),
      h('th', {scope: 'col', text: 'Duration'}), h('th', {scope: 'col', class: 'number', text: 'Rows written'}), h('th', {scope: 'col', text: 'Read up to'}),
      h('th', {scope: 'col', text: 'By'}))),
    h('tbody', {}, runs.map(r => h('tr', {class: 'run-row', onclick: event => { if (!event.target.closest('a')) location.hash = `#/runs/${r.id}`; }},
      h('td', {}, h('a', {href: `#/runs/${r.id}`, 'aria-label': `Run ${r.status}, ${when(r.createdAt)}`}, chip(r.status)),
        r.kind === 'check' ? h('span', {class: 'agent', text: 'Source check'}) : null),
      h('td', {class: 'nowrap'}, time(r.startedAt || r.createdAt)),
      h('td', {class: 'nowrap mono', text: duration(r)}),
      h('td', {class: 'number', text: r.kind === 'check' ? '—' : written(r)}),
      h('td', {class: 'mono nowrap', text: r.summary?.readUpTo || '—'}),
      h('td', {class: 'wide small'}, r.scheduled ? 'Schedule' : r.triggeredBy, r.agent && h('span', {class: 'agent', text: 'Agent'}),
        r.fullRefresh && h('span', {class: 'agent', text: 'Copy again'}))))))));
}

function secretsCard(p) {
  const admin = isAdmin(p.role);
  const set = p.secretsSet.includes('password');
  const field = h('input', {type: 'password', class: 'input', autocomplete: 'new-password', 'aria-label': 'Database password',
    placeholder: set ? 'Replace password' : 'Password', required: true});
  const result = h('div', {class: 'result', role: 'alert'});
  return h('section', {class: 'card'}, h('div', {class: 'section-title'}, h('h2', {text: 'Password'}), chip(set ? 'set' : 'missing', set ? 'Set' : 'Missing')),
    admin && h('form', {class: 'secret-row', onsubmit: async event => {
      event.preventDefault();
      if (!field.value) return field.focus();
      try { await send(`/replications/${p.id}/secrets`, 'PATCH', {secrets: {password: field.value}}); field.value = ''; go(location.hash, [set ? 'Password replaced.' : 'Password set. Check the source next.']); }
      catch (error) { formError(result, error, {secrets: field, 'secrets.password': field}); }
    }}, field, h('button', {type: 'submit', class: 'button small', text: set ? 'Replace' : 'Set'})),
    result,
    h('p', {class: 'small-print', text: `For ${p.source.username}@${p.source.host}. Stored encrypted and write-only: nobody can read it back, and runs mask it in logs.`}),
    !admin ? h('p', {class: 'small-print', text: 'A team administrator sets the password.'}) : null);
}

function scheduleCard(p) {
  const admin = isAdmin(p.role), s = p.schedule;
  const cron = h('input', {class: 'input', value: s?.cron || '*/15 * * * *', 'aria-label': 'Cron expression in UTC', autocomplete: 'off', spellcheck: 'false'});
  const enabled = sw(s ? s.enabled : true);
  const result = h('div', {class: 'result', role: 'alert'});
  return h('section', {class: 'card'}, h('h2', {text: 'Schedule'}),
    s ? h('dl', {class: 'facts'},
      h('dt', {text: 'Cron (UTC)'}), h('dd', {text: s.cron + (s.enabled ? '' : ' · paused')}),
      h('dt', {text: 'Next run'}), h('dd', {}, s.enabled ? time(s.nextRunAt) : '—'),
      h('dt', {text: 'Set by'}), h('dd', {text: s.createdBy}))
      : h('p', {class: 'small', text: 'Not scheduled. Runs start only when someone runs the replication.'}),
    admin && h('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      try { await send(`/replications/${p.id}/schedule`, 'PUT', {cron: cron.value.trim(), enabled: switchedOn(enabled)}); go(location.hash, ['Schedule saved.']); }
      catch (error) { formError(result, error, {invalid_cron: cron, cron}); }
    }},
      h('div', {class: 'presets', role: 'group', 'aria-label': 'Presets'}, CRON_PRESETS.map(([label, value]) =>
        h('button', {type: 'button', class: 'button quiet small', text: label, onclick: () => { cron.value = value; cron.focus(); }}))),
      h('div', {class: 'cron-row'}, cron, h('label', {class: 'check'}, enabled, 'Enabled')),
      h('p', {class: 'small-print', text: 'Five fields in UTC, at most every 5 minutes. A due run is skipped while the previous one still runs; the next run reads everything since.'}),
      h('div', {class: 'actions'}, h('button', {type: 'submit', class: 'button small', text: s ? 'Save schedule' : 'Schedule'}),
        s && h('button', {type: 'button', class: 'button ghost small', text: 'Remove', onclick: async () => {
          try { await send(`/replications/${p.id}/schedule`, 'DELETE'); go(location.hash, ['Schedule removed.']); } catch (error) { formError(result, error); }
        }})), result));
}

function deleteCard(p) {
  return h('section', {class: 'card danger-zone'}, h('h2', {text: 'Delete replication'}),
    h('p', {class: 'small', text: `Stops the schedule and removes its runs and password. The Iceberg tables stay.${p.source.slot ? ` Afterwards the database owner drops replication slot ${p.source.slot}, or the source keeps its change log.` : ''}`}),
    h('div', {class: 'actions'},
      isWriter(p.role) && h('button', {type: 'button', class: 'button small', text: 'Copy everything again', onclick: async event => {
        if (!await confirmDialog('Copy everything again?', 'The next run starts without the saved change log position and copies every table again. Rows are upserted on their key, so tables with a key keep one row per key; append-only tables get the rows again.', 'Copy again')) return;
        event.target.disabled = true;
        try { await send(`/replications/${p.id}/runs`, 'POST', {fullRefresh: true}); go(location.hash, ['Started a run that copies everything again.']); }
        catch (error) { failure(error); event.target.disabled = false; }
      }}),
      h('button', {type: 'button', class: 'button danger small', text: 'Delete', onclick: () => deleteReplication(p)})));
}

async function deleteReplication(p) {
  const input = h('input', {class: 'input', autocomplete: 'off', 'aria-label': 'Replication name'});
  const ok = await confirmDialog(`Delete ${p.name}?`,
    'Its runs, schedule and password go. The tables it wrote stay in the database, with their data. Type the replication\'s name to confirm.',
    'Delete', true, input, () => input.value === p.name);
  if (!ok) return;
  try {
    const deleted = await send(`/replications/${p.id}?confirmName=${encodeURIComponent(input.value)}`, 'DELETE');
    if (deleted.dropSlotSql) {
      await confirmDialog(`${p.name} is deleted`, `${deleted.warning} Give the database owner this SQL: ${deleted.dropSlotSql}`, 'Done');
    }
    go('#/', [`${p.name} is deleted. Its tables stay.`]);
  } catch (error) { failure(error); }
}

// One run
async function renderRun(token) {
  const run = await api(`/runs/${route.id}`);
  const [p, logs] = await Promise.all([api(`/replications/${run.replication}`), api(`/runs/${run.id}/logs?limit=2000`)]);
  if (token !== renderToken) return;
  crumbs([`${teamName(p.team)} · ${p.name}`, `#/replications/${p.id}`], [run.kind === 'check' ? 'Source check' : 'Run']);
  const active = ACTIVE.has(run.status), summary = run.summary || {};
  const previous = $('#run-log');
  const stick = !previous || previous.scrollTop + previous.clientHeight >= previous.scrollHeight - 24;
  const text = logs.lines.length ? logs.lines.join('\n') : active ? 'Waiting for output…' : 'No log for this run.';
  const log = h('pre', {id: 'run-log', class: 'log', tabindex: '0', 'aria-label': 'Run log', text});
  const tables = run.results || [];
  watchStatus(run, `${run.kind === 'check' ? 'Source check' : 'Run'}: ${run.status}${STATUS_LABELS[run.status] ? `, ${STATUS_LABELS[run.status]}` : ''}.`);
  paint(active,
    heading(`${run.kind === 'check' ? 'Source check' : 'Run'} · ${LABELS[run.environment]}`, h('h1', {text: p.name}), null,
      h('a', {class: 'button ghost', href: `#/replications/${p.id}`, text: 'Back to replication'}),
      active && isWriter(p.role) && h('button', {type: 'button', class: 'button danger', text: 'Stop run', onclick: async event => {
        event.target.disabled = true;
        try { await send(`/runs/${run.id}/cancel`, 'POST'); go(location.hash, ['Stopping the run…']); } catch (error) { failure(error); }
      }})),
    h('div', {class: 'columns'},
      h('div', {class: 'stack'},
        h('section', {class: 'card'}, h('div', {class: 'section-title'}, h('h2', {text: 'Log'}),
          live('log-note', h('span', {class: 'small-print', text: active ? 'Updates every 2 seconds' : 'Secrets are masked'}))), log),
        live('tables', run.kind === 'sync' && h('section', {class: 'card'}, h('h2', {text: 'Tables'}),
          tables.length ? tableCounts(p, tables) : h('p', {class: 'small muted', text: active ? 'Tables appear when the run finishes.' : 'No tables were written.'}),
          summary.published?.errors?.length ? h('div', {class: 'notice error'}, 'Table properties could not be set:',
            h('ul', {class: 'plain'}, summary.published.errors.map(e => h('li', {text: typeof e === 'string' ? e : JSON.stringify(e)})))) : null))),
      h('div', {class: 'stack'},
        live('facts', h('section', {class: 'card'}, h('div', {class: 'status-line'}, chip(run.status, STATUS_LABELS[run.status] ? `${statusLabel(run.status)}, ${STATUS_LABELS[run.status]}` : statusLabel(run.status)),
          run.fullRefresh && h('span', {class: 'chip', text: 'Copy again'})),
          run.error && h('p', {class: 'error-text', text: run.error}),
          h('dl', {class: 'facts'},
            h('dt', {text: 'Queued'}), h('dd', {}, time(run.createdAt)),
            h('dt', {text: 'Started'}), h('dd', {}, time(run.startedAt)),
            h('dt', {text: 'Finished'}), h('dd', {}, active ? '—' : time(run.finishedAt)),
            h('dt', {text: 'Duration'}), h('dd', {text: duration(run)}),
            h('dt', {text: 'Started by'}), h('dd', {}, run.scheduled ? 'Schedule' : run.triggeredBy, run.agent && h('span', {class: 'agent', text: run.agent})),
            summary.recordsRead !== undefined && h('dt', {text: 'Changes read'}), summary.recordsRead !== undefined && h('dd', {text: number.format(summary.recordsRead)}),
            summary.readUpTo && h('dt', {text: 'Read up to'}), summary.readUpTo && h('dd', {class: 'mono', text: summary.readUpTo}),
            summary.firstCopyComplete !== undefined && summary.firstCopyComplete !== null && h('dt', {text: 'First copy'}),
            summary.firstCopyComplete !== undefined && summary.firstCopyComplete !== null && h('dd', {text: summary.firstCopyComplete ? 'Complete' : 'Continues next run'}),
            summary.olakeVersion && h('dt', {text: 'OLake'}), summary.olakeVersion && h('dd', {text: summary.olakeVersion}),
            run.exitCode !== null && run.exitCode !== undefined && h('dt', {text: 'Exit code'}),
            run.exitCode !== null && run.exitCode !== undefined && h('dd', {text: String(run.exitCode)})))),
        h('section', {class: 'card'}, h('h2', {text: 'Where the data is'}),
          h('p', {class: 'small'}, 'Tables land in ', target(p), '. They show "Produced by olake" in the catalog of the user portal.'),
          me.userPortalUrl && h('a', {class: 'button small', href: me.userPortalUrl, target: '_blank', rel: 'noopener', text: 'Open the catalog ↗'})))));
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
  const result = await (await fetch('/auth/logout', {method: 'POST', headers: {'X-Iceberg-Replication': '1'}, credentials: 'same-origin'})).json();
  location.href = result.logoutUrl || '/';
}
window.addEventListener('hashchange', () => render());
IcebergAccount.mount($('#account'));
render();

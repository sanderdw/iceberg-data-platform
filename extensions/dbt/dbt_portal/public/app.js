'use strict';
// The pipeline viewer over the REST API. Agents change pipelines through MCP; people see what
// exists, how it ran and where each table comes from, and writers can edit a node's file on a branch.
// Getting started, in the account menu: this extension's page in the platform's documentation.
const GUIDE = 'https://sanderdw.github.io/iceberg-data-platform/dbt/';
const $ = selector => document.querySelector(selector);
const ENVIRONMENTS = ['development', 'acceptance', 'production'];
const LABELS = {development: 'Development', acceptance: 'Acceptance', production: 'Production'};
const WRITERS = ['writer', 'admin', 'bucket-admin'];
const ADMINS = ['admin', 'bucket-admin'];
let me = null, project = null, pipeline = null, graph = null, route = {}, overlay = null, detailToken = 0;
// Live updates while a run is queued or running; cleared on every navigation.
let poller = null;
const ACTIVE = new Set(['queued', 'running']);
const VIEWS = ['pipeline', 'files', 'runs', 'schedules', 'settings'];
// Graph filters: status groups and node types to show, and a dbt-style focus such as +orders+.
const STATUS_GROUPS = {built: ['success', 'pass'], failed: ['fail', 'error', 'failed'], warning: ['warn', 'skipped'], 'not run': ['never_run']};
const filters = {hiddenStatus: new Set(), hiddenTypes: new Set(), focus: ''};
let includePreviews = false;
const statusGroup = status => Object.keys(STATUS_GROUPS).find(key => STATUS_GROUPS[key].includes(status)) || 'not run';
// A status in words, in sentence case.
const STATUS_WORDS = {success: 'Succeeded', pass: 'Passed', fail: 'Failed', failed: 'Failed', error: 'Error', warn: 'Warning',
  skipped: 'Skipped', running: 'Running', queued: 'Queued', cancelled: 'Stopped', never_run: 'Not run', incomplete: 'Incomplete', partial: 'Partial'};
const capital = text => text ? text[0].toUpperCase() + text.slice(1) : text;
const statusWord = status => STATUS_WORDS[status] || capital(String(status).replace('_', ' '));

function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat()) if (child !== null && child !== undefined && child !== false) node.append(child);
  return node;
}

// replaceChildren would print "null" for skipped optional parts.
function fill(parent, ...children) { parent.replaceChildren(...children.flat().filter(c => c !== null && c !== undefined && c !== false)); }

async function api(path, options = {}) {
  const response = await fetch(`/api/v1${path}`, {
    ...options, credentials: 'same-origin',
    headers: {...(options.body ? {'Content-Type': 'application/json'} : {}), ...(options.method && options.method !== 'GET' ? {'X-Iceberg-Dbt': '1'} : {})},
  });
  const body = response.headers.get('content-type')?.includes('json') ? await response.json() : {};
  if (response.status === 401) { showSignin(); throw new Error(body.error || 'Sign in to continue.'); }
  if (!response.ok) throw Object.assign(new Error(body.error || `Request failed (${response.status}).`), {code: body.code, detail: body.detail});
  return body;
}

// Times come from the API as RFC 3339 strings in UTC.
function when(time) {
  if (!time) return '—';
  const date = new Date(time), diff = (Date.now() - date) / 1000;
  if (diff < 60) return 'just now';
  if (diff < 3600) return `${Math.round(diff / 60)} min ago`;
  if (diff < 86400) return `${Math.round(diff / 3600)} h ago`;
  return date.toLocaleString();
}
function duration(run) { return run.startedAt && run.finishedAt ? `${Math.max(1, Math.round((new Date(run.finishedAt) - new Date(run.startedAt)) / 1000))} s` : ''; }
function chip(status) { return h('span', {class: `chip ${status}`}, h('i', {class: `status ${status}`, 'aria-hidden': 'true'}), statusWord(status)); }
// An on/off setting: a switch (role="switch") with its label beside it.
function toggle(label, checked, onchange) {
  const control = h('button', {type: 'button', class: 'switch', role: 'switch', 'aria-checked': String(Boolean(checked)), onclick: () => {
    control.setAttribute('aria-checked', String(control.getAttribute('aria-checked') !== 'true'));
    onchange(control.getAttribute('aria-checked') === 'true');
  }});
  return h('label', {class: 'check'}, control, h('span', {text: label}));
}
// Two live regions that are always on the page, so a screen reader reads what is set in them:
// messages in #notice, errors in #alert.
function notice(message, error = false) {
  $('#notice').textContent = error ? '' : message || '';
  $('#alert').textContent = error ? message || '' : '';
}
const SAID = {queued: 'is queued', running: 'is running', success: 'succeeded', failed: 'failed', error: 'failed', cancelled: 'was stopped'};
// What changed in a list of runs, in words: a new run, or a run whose status moved on.
function runChanges(before, after) {
  const was = new Map(before.map(r => [r.id, r.status]));
  return after.filter(r => was.get(r.id) !== r.status)
    .map(r => `${`${r.command} ${r.select || ''}`.trim()} ${SAID[r.status] || `is ${r.status}`}.`);
}

// One timer for the page. A hidden tab polls nothing: it catches up as soon as it is shown again.
let pollLater = null;
function schedulePoll(fn, ms) {
  stopPoll();
  poller = setTimeout(() => { poller = null; if (document.hidden) pollLater = fn; else fn(); }, ms);
}
function stopPoll() { clearTimeout(poller); poller = null; pollLater = null; }
document.addEventListener('visibilitychange', () => {
  if (document.hidden || !pollLater) return;
  const fn = pollLater; pollLater = null; fn();
});

// Replace one part of the page with a fresh copy, keeping the focused link or control and the scroll position.
function swap(old, fresh) {
  if (!old) return;
  const active = document.activeElement, inside = old.contains(active);
  const href = inside && active !== old && active.getAttribute('href');
  const key = inside && active !== old ? (active.id ? `#${CSS.escape(active.id)}` : href ? `[href="${CSS.escape(href)}"]` : null) : null;
  const left = old.scrollLeft;
  old.replaceWith(fresh);
  fresh.scrollLeft = left;
  if (inside && active === old) fresh.focus({preventScroll: true});
  else if (key) fresh.querySelector(key)?.focus({preventScroll: true});
}

// A table that scrolls sideways on a phone, and with the keyboard.
function tableWrap(label, table, id) { return h('div', {class: 'table-wrap', id, tabindex: '0', role: 'region', 'aria-label': label}, table); }

// Tab indents in a code editor until Escape; after Escape, Tab moves on as everywhere else.
let tabHints = 0;
function tabIndents(text) {
  let indent = true;
  text.addEventListener('focus', () => { indent = true; });
  text.addEventListener('keydown', event => {
    if (event.key === 'Escape') { indent = false; return; }
    if (event.key !== 'Tab' || !indent || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey) return;
    event.preventDefault();
    text.setRangeText('  ', text.selectionStart, text.selectionEnd, 'end');
  });
  const hint = h('p', {class: 'hint', id: `tab-hint-${++tabHints}`, text: 'Tab indents. Press Esc, then Tab, to move on.'});
  text.setAttribute('aria-describedby', hint.id);
  return hint;
}

// A confirmation in a modal dialog. Escape or Cancel says no; a destructive one starts on Cancel.
function confirmDialog(title, text, action, danger = false) {
  const dialog = $('#dialog');
  return new Promise(resolve => {
    const yes = h('button', {type: 'submit', class: danger ? 'button danger primary' : 'button primary', text: action});
    const no = h('button', {type: 'button', class: 'button ghost', text: 'Cancel', onclick: () => dialog.close('cancel')});
    fill(dialog, h('form', {method: 'dialog', class: 'edit', onsubmit: event => { event.preventDefault(); dialog.close('ok'); }},
      h('h2', {id: 'dialog-title', text: title}), h('p', {text}), h('div', {class: 'dialog-actions'}, no, yes)));
    dialog.onclose = () => resolve(dialog.returnValue === 'ok');
    dialog.returnValue = '';
    dialog.showModal();
    (danger ? no : yes).focus();
  });
}

function show(section) {
  for (const id of ['loading', 'signin', 'projects', 'project', 'settings-page']) $(`#${id}`).hidden = id !== section;
}
function showSignin() {
  show('signin'); IcebergAccount.mount($('#account'));
  $('#signin-link').href = `/auth/login?return_to=${encodeURIComponent('/' + location.hash)}`;
}

function parseRoute() {
  const [path, query = ''] = location.hash.replace(/^#/, '').split('?');
  const parts = path.split('/').filter(Boolean), params = new URLSearchParams(query);
  if (parts[0] === 'settings') return {page: 'settings', section: parts[1] || '', team: params.get('team')};
  return {project: parts[0] === 'projects' ? parts[1] : null, view: VIEWS.includes(parts[2]) ? parts[2] : 'pipeline',
          environment: ENVIRONMENTS.includes(params.get('environment')) ? params.get('environment') : 'development',
          node: params.get('node'), run: params.get('run'), ref: params.get('ref') || 'main', file: params.get('file')};
}
function go(next, replace = false) {
  const r = {...route, ...next}, params = new URLSearchParams({environment: r.environment});
  if (r.ref && r.ref !== 'main') params.set('ref', r.ref);
  if (r.node) params.set('node', r.node);
  if (r.run) params.set('run', r.run);
  if (r.file && r.view === 'files') params.set('file', r.file);
  const hash = r.project ? `#/projects/${r.project}/${r.view}?${params}` : '#/';
  if (location.hash === hash) render(); else if (replace) { history.replaceState(null, '', hash); render(); } else location.hash = hash;
}

function crumbs() {
  const nav = $('#crumbs'); nav.replaceChildren(h('a', {href: '#/', text: 'Projects'}));
  if (route.page === 'settings') return nav.append(' / ', h('span', {text: 'Settings', 'aria-current': 'page'}));
  if (project) nav.append(' / ', h('span', {text: `${teamName(project.team)} · ${project.name}`}));
}
// The pipeline shows one branch: its latest structure, node statuses and runs. Acceptance and
// production only build main.
function pipelineKey() { return `${project.id}:${route.environment}:${route.ref}:${route.run || ''}`; }
function teamName(id) { return (me?.memberships.find(m => m.team === id) || {}).teamName || id; }

async function render() {
  stopPoll();
  route = parseRoute();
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
        title: 'dbt',
        request: (method, path) => api(path, {method}),
        enables: "Its projects build into the team's databases of this environment as the team's service account.",
        disables: "Projects can no longer build here and their schedules stop. Projects, their runs and the tables they built stay.",
        onChange: async () => {
          me = await api('/me');
          if (project) { project = await api(`/projects/${project.id}`); render(); }
        },
      });
      IcebergSettings.link($('#settings-link'));
    }
    if (route.page === 'settings') {
      project = null; crumbs(); show('settings-page');
      return IcebergSettings.mount($('#settings-content'), me.memberships, {team: route.team, section: route.section});
    }
    if (!route.project) { project = null; crumbs(); return renderProjects(); }
    if (!project || project.id !== route.project) { project = await api(`/projects/${route.project}`); pipeline = null; }
    crumbs(); show('project'); renderProjectBar();
    const key = pipelineKey();
    if (route.view === 'pipeline' && pipeline && pipeline.key === key) {
      // Only the selection changed: keep the drawn graph and its viewport.
      graph.reserve = route.node ? panelWidth() : 0;
      graph.select(route.node, {silent: true});
      return renderPanel();
    }
    pipeline = null;
    if (route.view === 'runs') return renderRuns();
    if (route.view === 'schedules') return renderSchedules();
    if (route.view === 'files') return renderFiles();
    if (route.view === 'settings') return renderSettings();
    return renderPipeline();
  } catch (error) {
    if (!$('#signin').hidden) return;
    // Before the session loads there is no page to hold the notice: say it on the loading screen.
    if (!me) { show('loading'); fill($('#loading'), h('p', {class: 'alert error', role: 'alert', text: error.message})); return; }
    show(route.project ? 'project' : 'projects'); notice(error.message, true);
  }
}

async function renderProjects() {
  show('projects');
  const {projects} = await api('/projects'), list = $('#project-list');
  list.replaceChildren(...projects.map(p => h('a', {class: 'card project-card', href: `#/projects/${p.id}/pipeline`},
    h('p', {class: 'eyebrow', text: teamName(p.team)}), h('h2', {text: p.name}),
    h('p', {text: p.description || `Models land in ${p.defaultDatabase} by default.`}),
    h('div', {class: 'chips'}, h('span', {class: 'chip', text: capital(p.role)}), h('span', {class: 'chip quiet', text: `Created by ${p.createdBy}`})),
    h('span', {class: 'open', text: 'Open pipeline →'}))));
  if (!projects.length) list.append(h('div', {class: 'card empty-state'}, h('h3', {text: 'No pipelines yet'}),
    h('p', {text: 'Ask your AI agent to create a dbt project for your team, or call POST /api/v1/projects. A new project starts empty; the agent adds the models.'})));
  const writer = me.memberships.some(m => WRITERS.includes(m.role));
  $('#new-project').hidden = !writer;
  $('#new-project').onclick = openNewProject;
  $('#cli-commands').textContent = ['uv run iceberg_dbt.py login', 'uv run iceberg_dbt.py clone <project>',
    'cd <project> && uv run iceberg_dbt.py build', 'uv run iceberg_dbt.py push --branch <name> && uv run iceberg_dbt.py build --ref <name>'].join('\n');
  $('#mcp-command').textContent = `Address    ${location.origin}/mcp\nClient ID  iceberg-dbt-mcp`;
}

// A writer creates an empty project in one of their teams; the agent or the editor adds models.
function openNewProject() {
  const form = $('#new-project-form');
  const teams = me.memberships.filter(m => WRITERS.includes(m.role));
  const team = h('select', {}, ...teams.map(t => h('option', {value: t.team, text: t.teamName})));
  const database = h('select');
  const databases = () => {
    const names = [...new Set(me.databases.filter(d => d.team === team.value).map(d => d.name))].sort();
    database.replaceChildren(...names.map(name => h('option', {value: name, text: name})));
  };
  team.onchange = databases; databases();
  const name = h('input', {type: 'text', required: true, pattern: '[a-z][a-z0-9_]{2,47}', placeholder: 'sales_pipeline',
    title: '3–48 lowercase letters, digits or _, starting with a letter', spellcheck: 'false', autocomplete: 'off'});
  const description = h('input', {type: 'text', maxlength: '280', autocomplete: 'off'});
  const status = h('p', {class: 'small', role: 'status'}), create = h('button', {type: 'submit', class: 'button primary', text: 'Create project'});
  // While the form is open it holds the page's one primary action.
  const close = () => { form.hidden = true; $('#new-project').hidden = false; };
  form.onsubmit = async event => {
    event.preventDefault();
    create.disabled = true; status.className = 'small'; status.textContent = 'Creating…';
    try {
      const created = await api('/projects', {method: 'POST', body: JSON.stringify(
        {team: team.value, name: name.value.trim(), description: description.value.trim(), defaultDatabase: database.value})});
      location.hash = `#/projects/${created.id}/pipeline`;
    } catch (error) { status.className = 'small error'; status.textContent = error.message; create.disabled = false; }
  };
  fill(form,
    h('h2', {text: 'New project'}),
    h('p', {class: 'small', text: 'A new project starts empty: dbt_project.yml, a README and the namespace macro. Your agent adds the sources, models and tests.'}),
    teams.length > 1 ? h('label', {class: 'field'}, h('span', {text: 'Team'}), team) : null,
    h('label', {class: 'field'}, h('span', {text: 'Name'}), name),
    h('label', {class: 'field'}, h('span', {text: 'Description'}), description),
    h('label', {class: 'field'}, h('span', {text: 'Default database'}), database),
    h('div', {class: 'button-row'}, h('button', {class: 'button ghost', type: 'button', onclick: close, text: 'Cancel'}), create),
    status);
  form.hidden = false; $('#new-project').hidden = true;
  name.focus();
}

// Deleting forgets the project as if it never existed; the tables it built stay.
function openDelete() {
  const dialog = $('#delete-dialog');
  const confirmName = h('input', {type: 'text', autocomplete: 'off', spellcheck: 'false'});
  const status = h('div', {class: 'small', role: 'status'}), remove = h('button', {class: 'button danger primary', type: 'button', text: 'Delete project', disabled: true});
  let force = false;
  confirmName.oninput = () => { remove.disabled = confirmName.value !== project.name; };
  remove.onclick = async () => {
    remove.disabled = true; status.className = 'small'; status.textContent = 'Removing the dbt properties from its tables…';
    try {
      await api(`/projects/${project.id}?${new URLSearchParams({confirmName: confirmName.value, ...(force ? {force: 'true'} : {})})}`, {method: 'DELETE'});
      dialog.close(); project = null; location.hash = '#/';
    } catch (error) {
      status.className = 'small error'; status.textContent = error.message;
      if (error.code === 'cleanup_failed') {
        force = true; remove.textContent = 'Delete anyway';
        status.append(h('ul', {}, ...error.detail.failed.map(f => h('li', {text: `${f.environment} · ${f.table} · ${f.error}`}))));
      }
      remove.disabled = false;
    }
  };
  fill(dialog,
    h('h2', {id: 'delete-title', text: `Delete ${project.name}?`}),
    h('p', {text: 'This forgets the project as if it never existed: its Git history and branches, runs, schedules, and the dbt producer, lineage and quality properties on the tables it built.'}),
    h('p', {text: 'The tables, their data and docs stay, and so do views and semantic models.'}),
    h('label', {class: 'field'}, h('span', {text: `Type ${project.name} to confirm`}), confirmName),
    status,
    h('div', {class: 'dialog-actions'}, h('button', {class: 'button ghost', type: 'button', onclick: () => dialog.close(), text: 'Cancel'}), remove));
  dialog.showModal();
  confirmName.focus();
}

function renderProjectBar() {
  $('#project-team').textContent = `${teamName(project.team)} · ${project.role}`;
  $('#project-name').textContent = project.name;
  const enabled = new Map(project.environments.map(e => [e.environment, e.enabled]));
  $('#environments').replaceChildren(...ENVIRONMENTS.map(env => h('button', {
    type: 'button', 'aria-pressed': String(env === route.environment),
    title: enabled.get(env) ? '' : 'dbt is not enabled for this environment', onclick: () => go({environment: env, node: null, run: null, ref: null}),
  }, LABELS[env], enabled.get(env) ? '' : h('span', {class: 'off', text: ' · off'}))));
  for (const button of document.querySelectorAll('#views button')) {
    button.setAttribute('aria-pressed', String(button.dataset.view === route.view));
    button.onclick = () => go({view: button.dataset.view, node: null, run: null, file: null});
  }
  for (const view of VIEWS) $(`#${view}-view`).hidden = route.view !== view;
  // Where dbt is off, the shared notice says so, with Enable for team administrators.
  const off = !enabled.get(route.environment) && !['files', 'settings'].includes(route.view);
  const membership = me.memberships.find(m => m.team === project.team) || {team: project.team, teamName: teamName(project.team), role: project.role};
  fill($('#environment-notice'), off ? IcebergSettings.notice(membership, route.environment) : null);
  $('#environment-notice').hidden = !off;
  notice('');
}

async function renderPipeline() {
  const query = new URLSearchParams({environment: route.environment, ref: route.ref});
  [pipeline] = await Promise.all([api(`/projects/${project.id}/pipeline?${query}`), renderBranches()]);
  pipeline.key = pipelineKey();
  graph ||= new window.PipelineGraph($('#graph'), {onSelect: id => {
    graph.reserve = id ? panelWidth() : 0;
    if (id) graph.center(id);
    go({node: id}, true);
  }});
  const empty = !pipeline.nodes.length;
  $('#graph-empty').hidden = !empty;
  const others = pipeline.refsWithPipeline || [];
  if (empty) $('#graph-empty').replaceChildren(h('div', {}, h('h2', {text: 'No pipeline drawn yet'}), h('p', {text: pipeline.hint}),
    others.length ? h('div', {class: 'button-row'}, ...others.map(ref => h('button', {type: 'button', class: 'button', onclick: () => go({ref, node: null, run: null}), text: `Show ${ref}`}))) : null));
  // Development is shared: say when another branch built its tables after this one.
  const over = pipeline.overwrittenBy;
  if (over && !$('#notice').textContent && !$('#alert').textContent) notice(`Development's tables were last built from ${over.ref} (${when(over.at)}), so they may not match ${route.ref}.`);
  await loadOverlay();
  graph.reserve = route.node ? panelWidth() : 0;
  drawGraph();
  const view = `${project.id}:${route.environment}:${route.ref}`;
  if (graph.fitted !== view) { graph.fit(); graph.fitted = view; if (route.node) graph.center(route.node); }
  $('#find').value = filters.focus || $('#find').value;
  $('#find').oninput = event => {
    const value = event.target.value.trim();
    if (!value.includes('+') && filters.focus) { filters.focus = ''; drawGraph(); graph.fit(); }
    graph.highlight(value.includes('+') ? '' : value);
  };
  $('#find').onkeydown = event => {
    if (event.key === 'Escape') { event.target.value = ''; filters.focus = ''; graph.highlight(''); drawGraph(); graph.fit(); return; }
    if (event.key !== 'Enter') return;
    const value = event.target.value.trim();
    if (value.includes('+')) return focusOn(value);
    const query = value.toLowerCase(), hit = pipeline.nodes.find(n => n.name.toLowerCase().includes(query));
    if (hit) { graph.reserve = panelWidth(); go({node: hit.id}, true); graph.center(hit.id); }
  };
  $('#fit').onclick = () => graph.fit();
  renderLegend();
  renderTimeline();
  watchPipeline();
  const docs = pipeline.runs.find(r => r.command === 'docs' && r.status === 'success' && r.ref === 'main');
  $('#docs-link').hidden = !docs;
  if (docs) $('#docs-link').href = `/docs-site/${docs.id}/index.html`;
  const env = project.environments.find(e => e.environment === route.environment);
  const button = $('#run-now');
  button.hidden = !(env?.enabled && WRITERS.includes(project.role));
  button.onclick = () => buildNow(button);
  await renderPanel();
}

function panelWidth() { return Math.min(460, $('#graph').getBoundingClientRect().width * 0.92); }

async function loadOverlay() {
  overlay = null;
  if (!route.run) return;
  try {
    const run = await api(`/runs/${route.run}`);
    overlay = new Map(run.results.map(r => [r.node, r.status === 'pass' ? 'success' : r.status]));
  } catch { overlay = null; }
}

// dbt's graph operators on one node: +name (and upstream), name+ (and downstream), +name+ (both).
function focusSet(selector) {
  const match = /^(\+?)([^+\s]+)(\+?)$/.exec(selector.trim());
  if (!match) return null;
  // As in dbt: a bare name means a model, seed or snapshot; sources are source:<source>.<table>.
  const query = match[2].toLowerCase(), source = query.startsWith('source:') ? query.slice(7) : null;
  const node = source
    ? pipeline.nodes.find(n => n.type === 'source' && n.id.toLowerCase().endsWith(`.${source}`))
    : pipeline.nodes.find(n => n.id.toLowerCase() === query)
      || pipeline.nodes.find(n => n.type !== 'source' && n.name.toLowerCase() === query)
      || pipeline.nodes.find(n => n.name.toLowerCase() === query)
      || pipeline.nodes.find(n => n.name.toLowerCase().includes(query));
  if (!node) return null;
  const keep = new Set([node.id]);
  const walk = (from, next) => {
    const stack = [from];
    while (stack.length) {
      const id = stack.pop();
      for (const e of pipeline.edges) {
        const [a, b] = next === 'up' ? [e.to, e.from] : [e.from, e.to];
        if (a === id && !keep.has(b)) { keep.add(b); stack.push(b); }
      }
    }
  };
  if (match[1]) walk(node.id, 'up');
  if (match[3]) walk(node.id, 'down');
  return {node, keep};
}

function focusOn(selector) {
  const found = focusSet(selector);
  if (!found) return notice(`No node matches ${selector}.`, true);
  notice('');
  filters.focus = selector.trim();
  drawGraph();
  graph.fit();
}

function drawGraph() {
  const focus = filters.focus ? focusSet(filters.focus) : null;
  const shown = pipeline.nodes.filter(n => (!focus || focus.keep.has(n.id))
    && (n.status === 'external' || !filters.hiddenStatus.has(statusGroup(overlay?.get(n.id) || n.status)))
    && !filters.hiddenTypes.has(n.type));
  const ids = new Set(shown.map(n => n.id));
  graph.render(shown, pipeline.edges.filter(e => ids.has(e.from) && ids.has(e.to)), overlay);
  graph.select(ids.has(route.node) ? route.node : null, {silent: true});
  $('#focus').hidden = !filters.focus;
  $('#focus').replaceChildren(h('span', {text: `Showing ${filters.focus}`}),
    h('button', {type: 'button', class: 'focus-clear', 'aria-label': 'Show the whole pipeline', text: '✕',
      onclick: () => { filters.focus = ''; $('#find').value = ''; drawGraph(); graph.fit(); }}));
}

// The legend doubles as filters: status groups, and node types when there are several.
function renderLegend() {
  const types = [...new Set(pipeline.nodes.map(n => n.type))].sort();
  // Hiding the last visible item shows everything again, so a filter never leaves an empty graph.
  const toggle = (hidden, key, all) => () => {
    if (hidden.has(key)) hidden.delete(key);
    else if (all.filter(k => !hidden.has(k)).length === 1) hidden.clear();
    else hidden.add(key);
    drawGraph(); renderLegend();
  };
  const groups = Object.keys(STATUS_GROUPS);
  const status = groups.map(key => h('button', {type: 'button', 'aria-pressed': String(!filters.hiddenStatus.has(key)),
    title: `Show or hide ${key} nodes`, onclick: toggle(filters.hiddenStatus, key, groups)},
    h('i', {class: `status ${STATUS_GROUPS[key][0]}`, 'aria-hidden': 'true'}), capital(key)));
  const kinds = types.length > 1 ? types.map(type => h('button', {type: 'button', 'aria-pressed': String(!filters.hiddenTypes.has(type)),
    title: `Show or hide ${type}s`, onclick: toggle(filters.hiddenTypes, type, types)}, capital(`${type}s`))) : [];
  fill($('#legend'), status, kinds.length ? h('span', {class: 'divider', 'aria-hidden': 'true'}) : null, kinds);
}

// While a run is queued or running, refresh statuses and the timeline every few seconds. Only what
// changed is drawn again, so the viewport stays and a focused node or run keeps focus.
function watchPipeline() {
  stopPoll();
  if (!pipeline.runs.some(r => ACTIVE.has(r.status))) return;
  const key = pipeline.key, here = () => route.view === 'pipeline' && pipelineKey() === key;
  const nodes = (p, o) => JSON.stringify([p.nodes.map(n => [n.id, o?.get(n.id) || n.status, n.tests]), p.edges.map(e => [e.from, e.to])]);
  const kinds = p => [...new Set(p.nodes.map(n => n.type))].sort().join();
  const runs = p => JSON.stringify(p.runs.slice(0, 14).map(r => [r.id, r.status]));
  schedulePoll(async () => {
    if (!here()) return;
    try {
      const fresh = await api(`/projects/${project.id}/pipeline?${new URLSearchParams({environment: route.environment, ref: route.ref})}`);
      if (!here()) return;
      const old = pipeline, oldOverlay = overlay, before = old.nodes.find(n => n.id === route.node)?.status;
      pipeline = Object.assign(fresh, {key});
      await loadOverlay();
      if (!here()) return;
      if (nodes(old, oldOverlay) !== nodes(pipeline, overlay)) drawGraph();
      if (kinds(old) !== kinds(pipeline)) renderLegend();
      if (runs(old) !== runs(pipeline)) renderTimeline();
      const said = runChanges(old.runs, pipeline.runs);
      if (said.length) notice(said.join(' '));
      if (route.node && pipeline.nodes.find(n => n.id === route.node)?.status !== before) renderPanel();
    } catch { /* try again on the next tick */ }
    if (here()) watchPipeline();
  }, 4000);
}

async function renderBranches() {
  const select = $('#branch'), development = route.environment === 'development';
  let names = ['main'];
  if (development) {
    try { names = (await api(`/projects/${project.id}/branches`)).branches.map(b => b.name); } catch { /* keep main */ }
    names = ['main', ...names.filter(n => n !== 'main').sort()];
  }
  // A run of a revision or a deleted branch keeps its own entry, so the route stays visible.
  if (!names.includes(route.ref)) names.push(route.ref);
  select.replaceChildren(...names.map(name => h('option', {value: name, selected: name === route.ref, text: name})));
  select.disabled = !development;
  select.title = development ? 'Show the pipeline of this branch' : `${LABELS[route.environment]} only builds main`;
  select.onchange = () => go({ref: select.value, node: null, run: null});
}

function renderTimeline() {
  const strip = $('#timeline'), focused = strip.contains(document.activeElement) ? document.activeElement.dataset.run : undefined;
  strip.replaceChildren(h('span', {class: 'label', text: 'Runs'}),
    h('button', {type: 'button', 'data-run': '', 'aria-pressed': String(!route.run), onclick: () => go({run: null}, true), text: 'Latest status'}),
    ...pipeline.runs.slice(0, 14).map(run => h('button', {
      type: 'button', 'data-run': run.id, 'aria-pressed': String(route.run === run.id), title: `${run.command} ${run.select || ''} · ${run.ref} · ${run.triggeredBy}`,
      onclick: () => go({run: run.id}, true),
    }, h('i', {class: `status ${run.status}`, 'aria-hidden': 'true'}), `${run.command} · ${when(run.createdAt)}`, h('span', {class: 'visually-hidden', text: ` · ${statusWord(run.status)}`}))));
  if (focused !== undefined) strip.querySelector(`[data-run="${CSS.escape(focused)}"]`)?.focus({preventScroll: true});
}

async function buildNow(button) {
  await startBuild('', button);
}

// Start a build on the shown branch (acceptance and production build main) and follow it live.
async function startBuild(select, button) {
  const ref = route.environment === 'development' ? route.ref : 'main';
  const what = select ? `${select} of ${project.name}` : project.name;
  if (!await confirmDialog(`Build ${what}?`, `This builds ${ref} in ${LABELS[route.environment]} now and writes the team's tables.`, 'Build')) return;
  if (button) button.disabled = true;
  try {
    const run = await api(`/projects/${project.id}/runs`, {method: 'POST', body: JSON.stringify({command: 'build', environment: route.environment, ref, select})});
    notice(`Run ${run.id} started. Statuses update while it runs.`);
    go({run: run.id}, true);
  } catch (error) { notice(error.message, true); } finally { if (button) button.disabled = false; }
}

// The dbt selector of a node: models and seeds by name, sources as source:<source>.<table>.
function selectorOf(node) {
  return node.type === 'source' ? `source:${node.id.split('.').slice(2).join('.')}` : node.name;
}

function catalogLink(node) {
  if (!me.userPortalUrl || !node.databaseId || !node.namespace) return null;
  const params = new URLSearchParams({team: project.team, environment: route.environment, database: node.databaseId});
  node.namespace.split('.').forEach(part => params.append('namespace', part));
  params.set('kind', 'table'); params.set('name', node.table);
  return h('a', {class: 'button small', href: `${me.userPortalUrl}/#catalog?${params}`, target: '_blank', rel: 'noopener', text: 'Open table in catalog'});
}

async function renderPanel() {
  const panel = $('#panel'), id = route.node, token = ++detailToken;
  if (!id || !pipeline.nodes.some(n => n.id === id)) { panel.hidden = true; return; }
  panel.hidden = false;
  panel.replaceChildren(h('p', {class: 'loading', role: 'status', text: 'Loading the node…'}));
  let node;
  try { node = await api(`/projects/${project.id}/nodes/${encodeURIComponent(id)}?${new URLSearchParams({environment: route.environment, ref: route.ref})}`); }
  catch (error) { panel.replaceChildren(h('p', {class: 'alert error', role: 'alert', text: error.message})); return; }
  if (token !== detailToken) return;
  const status = overlay?.get(id) || node.status;
  const up = pipeline.edges.filter(e => e.to === id).map(e => e.from), down = pipeline.edges.filter(e => e.from === id).map(e => e.to);
  const link = target => h('button', {type: 'button', onclick: () => { go({node: target}, true); graph.center(target); }, text: target.split('.').slice(-1)[0]});
  const code = h('pre', {class: 'code', text: node.compiledSql || node.sql || '—'});
  const editable = node.path && WRITERS.includes(project.role);
  // Compiled or source SQL: one choice, the shown one pressed.
  const compiledButton = h('button', {type: 'button', 'aria-pressed': 'true', text: 'Compiled'});
  const sourceButton = h('button', {type: 'button', 'aria-pressed': 'false', text: 'Source'});
  const showSql = compiled => {
    code.textContent = compiled ? node.compiledSql || '—' : node.sql;
    compiledButton.setAttribute('aria-pressed', String(compiled)); sourceButton.setAttribute('aria-pressed', String(!compiled));
  };
  compiledButton.onclick = () => showSql(true); sourceButton.onclick = () => showSql(false);
  const source = h('div', {}, h('h3', {text: node.sql ? 'SQL' : 'File'}), h('div', {class: 'button-row'},
    node.sql ? h('div', {class: 'segmented', role: 'group', 'aria-label': 'SQL'}, compiledButton, sourceButton) : null,
    editable ? h('button', {type: 'button', class: 'button small', onclick: () => openEditor(node, source), text: 'Edit'}) : null), node.sql ? code : null);
  const typed = node.columns.some(c => c.type);
  const env = project.environments.find(e => e.environment === route.environment);
  const canBuild = env?.enabled && WRITERS.includes(project.role) && node.type !== 'exposure';
  const select = selectorOf(node);
  const actions = h('div', {class: 'button-row'},
    canBuild && node.type !== 'source' ? h('button', {type: 'button', class: 'button small', onclick: e => startBuild(select, e.currentTarget), text: 'Build'}) : null,
    canBuild && node.type !== 'source' ? h('button', {type: 'button', class: 'button small', title: `dbt build --select +${select}`, onclick: e => startBuild(`+${select}`, e.currentTarget), text: '+ Upstream'}) : null,
    canBuild ? h('button', {type: 'button', class: 'button small', title: `dbt build --select ${select}+`, onclick: e => startBuild(`${select}+`, e.currentTarget), text: node.type === 'source' ? 'Build downstream' : '+ Downstream'}) : null,
    h('button', {type: 'button', class: 'button quiet small', title: `Show only +${select}+`, onclick: () => { $('#find').value = `+${select}+`; focusOn(`+${select}+`); }, text: 'Focus lineage'}),
    node.path ? h('button', {type: 'button', class: 'button quiet small', onclick: () => go({view: 'files', file: node.path, node: null}), text: 'Open file'}) : null);
  const previewBox = h('div', {class: 'preview'});
  const previewable = ['model', 'seed', 'snapshot'].includes(node.type) && env?.enabled;
  const preview = previewable ? h('div', {}, h('h3', {text: 'Rows'}),
    h('button', {type: 'button', class: 'button small', onclick: event => previewRows(node, previewBox, event.currentTarget), text: 'Preview 20 rows'}), previewBox) : null;
  fill(panel,
    h('button', {class: 'icon-button close', type: 'button', 'aria-label': 'Close', onclick: () => go({node: null}, true), text: '✕'}),
    h('div', {}, h('p', {class: 'eyebrow', text: capital(`${node.type}${node.materialized ? ' · ' + node.materialized : ''}`)}), h('h2', {text: node.name})),
    h('div', {class: 'chips'}, status === 'external' ? null : chip(status), node.tests.pass ? h('span', {class: 'chip success', text: `✓ ${node.tests.pass} test${node.tests.pass === 1 ? '' : 's'}`}) : null,
      node.tests.fail ? h('span', {class: 'chip failed', text: `✕ ${node.tests.fail} failing`}) : null,
      node.tests.warn ? h('span', {class: 'chip running', text: `! ${node.tests.warn} warning${node.tests.warn === 1 ? '' : 's'}`}) : null),
    actions,
    node.description ? h('p', {text: node.description}) : h('p', {class: 'small', text: 'No description. Describe it in the model YAML; it becomes the table comment in the catalog.'}),
    node.message ? h('pre', {class: 'code', text: node.message}) : null,
    h('dl', {class: 'facts'},
      ...[['Table', node.namespace ? `${node.database}.${node.namespace}.${node.table}` : '—'], ['Last run', when(node.lastRunAt)],
          ['Duration', node.executionTime ? `${node.executionTime.toFixed(2)} s` : '—'], ...(node.rowsAffected ? [['Rows', node.rowsAffected]] : []), ['File', node.path || '—']]
        .flatMap(([k, v]) => [h('dt', {text: k}), h('dd', {text: String(v)})])),
    catalogLink(node),
    preview,
    node.columns.length ? h('div', {}, h('h3', {text: 'Columns'}), h('table', {}, h('thead', {}, h('tr', {}, h('th', {text: 'Name'}), typed ? h('th', {text: 'Type'}) : null, h('th', {text: 'Description'}))),
      h('tbody', {}, ...node.columns.map(c => h('tr', {}, h('td', {text: c.name}), typed ? h('td', {text: c.type || ''}) : null, h('td', {text: c.description || ''})))))) : null,
    node.testResults.length ? h('div', {}, h('h3', {text: 'Tests'}), h('div', {class: 'links'}, ...node.testResults.map(t => h('span', {}, h('i', {class: `status ${t.status}`, 'aria-hidden': 'true'}), h('span', {class: 'visually-hidden', text: `${statusWord(t.status)}: `}), ` ${t.test || t.name}${t.column ? ' · ' + t.column : ''}`)))) : null,
    h('div', {}, h('h3', {text: 'Upstream'}), h('div', {class: 'links'}, ...(up.length ? up.map(link) : [h('span', {class: 'small', text: '—'})]))),
    h('div', {}, h('h3', {text: 'Downstream'}), h('div', {class: 'links'}, ...(down.length ? down.map(link) : [h('span', {class: 'small', text: '—'})]))),
    node.sql || editable ? source : null,
  );
}

// A preview runs `dbt show` on the platform with a read-only token, at the shown branch.
async function previewRows(node, box, button) {
  button.disabled = true;
  fill(box, h('p', {class: 'small', text: 'Running a preview on the platform…'}));
  try {
    const ref = route.environment === 'development' ? route.ref : 'main';
    const result = await api(`/projects/${project.id}/preview`, {method: 'POST', body: JSON.stringify({model: node.name, environment: route.environment, ref, limit: 20})});
    if (!result.rows) return fill(box, h('pre', {class: 'code', text: result.output || 'The preview failed.'}));
    if (!result.rows.length) return fill(box, h('p', {class: 'small', text: 'No rows.'}));
    const columns = Object.keys(result.rows[0]);
    fill(box, h('div', {class: 'scroll'}, h('table', {class: 'rows'},
      h('thead', {}, h('tr', {}, ...columns.map(c => h('th', {text: c})))),
      h('tbody', {}, ...result.rows.map(row => h('tr', {}, ...columns.map(c => h('td', {title: String(row[c] ?? ''), text: row[c] === null ? '∅' : String(row[c])}))))))));
  } catch (error) { fill(box, h('p', {class: 'small error', role: 'alert', text: error.message})); } finally { button.disabled = false; }
}

// Editing a node's file: commits go to a branch (main changes only through a merge), a writer
// builds that branch in development, and a team administrator merges it.
function savedBranch() {
  try { return JSON.parse(localStorage.getItem('dbt-edit-branch') || '{}')[project.id] || null; } catch { return null; }
}
function rememberBranch(branch) {
  try {
    const saved = JSON.parse(localStorage.getItem('dbt-edit-branch') || '{}');
    localStorage.setItem('dbt-edit-branch', JSON.stringify({...saved, [project.id]: branch}));
  } catch { /* private mode */ }
}
const filePath = path => path.split('/').map(encodeURIComponent).join('/');

async function openEditor(node, box) {
  const id = project.id, token = detailToken;
  let branches;
  try { branches = new Set((await api(`/projects/${id}/branches`)).branches.map(b => b.name)); }
  catch (error) { return notice(error.message, true); }
  if (token !== detailToken) return;
  const branch = h('input', {type: 'text', list: 'edit-branches', value: savedBranch() || `edit/${node.name}`, spellcheck: 'false', autocomplete: 'off'});
  const text = h('textarea', {class: 'code editor', spellcheck: 'false', rows: '18', 'aria-label': `Contents of ${node.path}`});
  const message = h('input', {type: 'text', value: `Edit ${node.name}`, autocomplete: 'off'});
  const status = h('p', {class: 'small', role: 'status'});
  const save = h('button', {type: 'button', class: 'button primary', text: 'Save to branch'});
  const after = h('div', {class: 'button-row'});
  let loaded = null;
  const say = (words, error = false) => { status.textContent = words; status.classList.toggle('error', error); };

  async function load() {
    const name = branch.value.trim(), ref = branches.has(name) ? name : 'main';
    loaded = null; save.disabled = true; after.replaceChildren(); say(`Loading ${node.path} from ${ref}…`);
    try {
      const file = await api(`/projects/${id}/files/${filePath(node.path)}?ref=${encodeURIComponent(ref)}`);
      text.value = file.content; loaded = {revision: file.revision, content: file.content}; save.disabled = false;
      say(ref === name ? `Editing on ${name}.` : `Editing main's version. Saving creates the branch ${name || '…'}.`);
    } catch (error) { say(error.message, true); }
  }

  async function commit() {
    const name = branch.value.trim();
    if (!name || name === 'main') return say('Choose a branch other than main. main changes only through a merge.', true);
    if (!loaded) return;
    save.disabled = true;
    try {
      if (!branches.has(name)) {
        // The branch starts at the revision this file was read from, so the commit below cannot be stale.
        await api(`/projects/${id}/branches`, {method: 'POST', body: JSON.stringify({name, source: loaded.revision})});
        branches.add(name);
      }
      const result = await api(`/projects/${id}/commits`, {method: 'POST', body: JSON.stringify({
        branch: name, files: {[node.path]: text.value}, message: message.value.trim() || `Edit ${node.name}`, expectedRevision: loaded.revision})});
      loaded = {revision: result.revision, content: text.value}; rememberBranch(name);
      say(`Saved to ${name} @ ${result.revision.slice(0, 7)}.`);
      afterSave(name);
    } catch (error) {
      say(error.code === 'revision_conflict' ? `${name} changed since you opened it. Copy your edits, then reload the branch.` : error.message, true);
    } finally { save.disabled = !loaded; }
  }

  function afterSave(name) {
    const development = project.environments.find(e => e.environment === 'development');
    after.replaceChildren(
      development?.enabled ? h('button', {class: 'button', type: 'button', onclick: event => buildBranch(event.currentTarget, name), text: 'Build in Development'}) : null,
      ADMINS.includes(project.role) ? h('button', {class: 'button', type: 'button', onclick: event => merge(event.currentTarget, name), text: 'Merge to main'}) : null);
  }

  async function buildBranch(button, name) {
    button.disabled = true;
    try {
      const run = await api(`/projects/${id}/runs`, {method: 'POST', body: JSON.stringify({command: 'build', environment: 'development', ref: name, select: `${node.name}+`})});
      say(`Building ${name} in Development (${run.id})…`);
      const done = await api(`/runs/${run.id}?wait=600`);
      if (done.status === 'running' || done.status === 'queued') return say(`Run ${run.id} is still going. Follow it under Runs.`);
      go({environment: 'development', view: 'pipeline', ref: name, run: run.id, node: node.id});
    } catch (error) { say(error.message, true); button.disabled = false; }
  }

  async function buildMain(button) {
    button.disabled = true;
    try {
      const run = await api(`/projects/${id}/runs`, {method: 'POST', body: JSON.stringify({command: 'build', environment: 'development', ref: 'main'})});
      say(`Building main in Development (${run.id})…`);
      const done = await api(`/runs/${run.id}?wait=600`);
      if (done.status === 'running' || done.status === 'queued') return say(`Run ${run.id} is still going. Follow it under Runs.`);
      go({environment: 'development', view: 'pipeline', ref: 'main', run: run.id, node: node.id});
    } catch (error) { say(error.message, true); button.disabled = false; }
  }

  async function merge(button, name) {
    if (!await confirmDialog(`Merge ${name} into main?`, 'Acceptance and production build main.', 'Merge')) return;
    button.disabled = true;
    try {
      const result = await api(`/projects/${id}/merge`, {method: 'POST', body: JSON.stringify({branch: name, expectedRevision: loaded?.revision})});
      say((result.merged ? `Merged ${name} into main @ ${result.revision.slice(0, 7)}.` : `main already contains ${name}.`)
        + (result.hint ? ' The pipeline shows main once main is built in Development.' : ''));
      const development = project.environments.find(e => e.environment === 'development');
      if (result.hint && development?.enabled) after.replaceChildren(h('button', {class: 'button', type: 'button', onclick: event => buildMain(event.currentTarget), text: 'Build main in Development'}));
    } catch (error) {
      say(error.code === 'merge_conflict' ? `${error.message} Conflicting: ${(error.detail?.files || []).join(', ')}.` : error.message, true);
      button.disabled = error.code === 'revision_conflict';
    }
  }

  branch.addEventListener('change', async () => {
    if (branch.value.trim() === 'main') return say('Choose a branch other than main. main changes only through a merge.', true);
    if (loaded && text.value !== loaded.content
      && !await confirmDialog('Discard your edits?', `${node.path} loads again from the branch you chose.`, 'Discard edits', true)) return;
    load();
  });
  const hint = tabIndents(text);
  save.onclick = commit;
  box.className = 'edit';
  fill(box,
    h('h3', {text: `Edit · ${node.path}`}),
    h('label', {class: 'field'}, h('span', {text: 'Branch'}), branch),
    h('datalist', {id: 'edit-branches'}, ...[...branches].filter(b => b !== 'main').map(b => h('option', {value: b}))),
    text, hint,
    h('label', {class: 'field'}, h('span', {text: 'Commit message'}), message),
    h('div', {class: 'button-row'}, h('button', {class: 'button ghost', type: 'button', onclick: () => renderPanel(), text: 'Cancel'}), save),
    status, after);
  await load();
}

// The runs of this environment, and the chosen run with its log. While a run is going, the list, the
// run's status, results and log update in place: focus, the checkbox and the reading position stay, and
// the log follows new output only when it was scrolled to the end.
let shownRuns = [];
function runHref(id) {
  const params = new URLSearchParams({environment: route.environment});
  if (route.ref && route.ref !== 'main') params.set('ref', route.ref);
  params.set('run', id);
  return `#/projects/${project.id}/runs?${params}`;
}

async function renderRuns(refresh = false) {
  stopPoll();
  const runsKey = () => `${project.id}:${route.environment}:${route.run || ''}`, key = runsKey();
  const here = () => route.view === 'runs' && runsKey() === key;
  const {runs: all} = await api(`/projects/${project.id}/runs?environment=${route.environment}&limit=100`);
  if (!here()) return;
  if (refresh) { const said = runChanges(shownRuns, all); if (said.length) notice(said.join(' ')); }
  shownRuns = all;
  const runs = includePreviews ? all : all.filter(r => !['show', 'compile', 'parse'].includes(r.command) || r.id === route.run);
  const list = runs.length ? tableWrap('Runs', h('table', {}, h('thead', {}, h('tr', {}, ...['Status', 'Command', 'Revision', 'By', 'Started', 'Duration'].map(t => h('th', {scope: 'col', text: t})))),
    h('tbody', {}, ...runs.map(run => h('tr', {class: 'run-row', onclick: event => { if (!event.target.closest('a')) location.hash = runHref(run.id); }},
      h('td', {}, h('a', {href: runHref(run.id), 'aria-current': route.run === run.id ? 'true' : null, 'aria-label': `Run ${run.id}, ${run.status}, ${when(run.createdAt)}`}, chip(run.status))),
      h('td', {text: `${run.command} ${run.select || ''}`.trim()}),
      h('td', {text: `${run.ref} @ ${run.revision.slice(0, 7)}`}),
      h('td', {}, run.triggeredBy, run.agent ? h('span', {class: 'agent', text: 'agent'}) : null),
      h('td', {class: 'nowrap', text: when(run.createdAt)}), h('td', {class: 'nowrap', text: duration(run)}))))), 'run-list')
    : h('div', {id: 'run-list', class: 'empty-state'}, h('h3', {text: 'No runs in this environment yet'}),
      h('p', {text: 'Build the pipeline, or ask your agent to, and each run shows here with its log.'}));
  if (refresh && $('#run-list')) swap($('#run-list'), list);
  else {
    const previews = toggle('Include previews (show, compile, parse)', includePreviews, on => { includePreviews = on; renderRuns(true); });
    fill($('#run-table'), previews, list);
  }
  const detail = $('#run-detail');
  detail.hidden = !route.run;
  const again = () => schedulePoll(() => { if (here()) renderRuns(true); }, 3000);
  if (!route.run) { if (all.some(r => ACTIVE.has(r.status))) again(); return; }
  const [run, logs] = await Promise.all([api(`/runs/${route.run}`), api(`/runs/${route.run}/logs?limit=500`)]);
  if (!here()) return;
  const cancel = ACTIVE.has(run.status) && WRITERS.includes(project.role) ? h('button', {type: 'button', class: 'button danger', id: 'stop-run', text: 'Stop run', onclick: async event => {
    const button = event.currentTarget;
    if (!await confirmDialog(`Stop ${run.id}?`, 'Tables it already replaced stay replaced.', 'Stop run', true)) return;
    button.disabled = true;
    // A run that finished in the meantime needs no stop: show it as it ended.
    try { await api(`/runs/${run.id}/cancel`, {method: 'POST'}); renderRuns(true); } catch (error) { if (error.code === 'run_finished') renderRuns(true); else notice(error.message, true); }
  }}) : null;
  const head = h('div', {class: 'chips', id: 'run-head', 'data-run': run.id}, chip(run.status), h('span', {class: 'tag', text: run.id}), cancel);
  const results = h('div', {id: 'run-results', class: 'stack'}, run.error ? h('p', {text: run.error}) : null,
    run.results.length ? tableWrap('Results per node', h('table', {}, h('tbody', {}, ...run.results.map(r => h('tr', {}, h('td', {}, chip(r.status)), h('td', {text: r.node}),
      h('td', {class: 'nowrap', text: r.executionTime ? `${r.executionTime.toFixed(2)} s` : ''}), h('td', {class: 'message', text: r.message || ''})))))) : null);
  const text = logs.lines.join('\n') || 'No log.', shown = $('#run-log');
  if (refresh && shown && $('#run-head')?.dataset.run === run.id) {
    swap($('#run-head'), head); swap($('#run-results'), results);
    const stick = shown.scrollTop + shown.clientHeight >= shown.scrollHeight - 24, top = shown.scrollTop;
    shown.textContent = text;
    shown.scrollTop = stick ? shown.scrollHeight : top;
  } else {
    const log = h('pre', {class: 'log', id: 'run-log', tabindex: '0', 'aria-label': 'Run log', text});
    fill(detail, head, results, h('h2', {text: 'Log'}), log,
      h('a', {class: 'button', href: `#/projects/${project.id}/pipeline?${new URLSearchParams({environment: run.environment, ref: run.ref, run: run.id})}`, text: 'Show this run on the pipeline'}));
    if (ACTIVE.has(run.status)) log.scrollTop = log.scrollHeight;
  }
  if (ACTIVE.has(run.status) || all.some(r => ACTIVE.has(r.status))) again();
}

// Sign out of the extension and of Keycloak.
async function signOut() {
  const result = await (await fetch('/auth/logout', {method: 'POST', headers: {'X-Iceberg-Dbt': '1'}, credentials: 'same-origin'})).json();
  location.href = result.logoutUrl || '/';
}
window.addEventListener('hashchange', render);
// A phone's address bar and keyboard change only the height: the graph fits again only when its width changes.
let graphWidth = 0;
new ResizeObserver(([entry]) => {
  const width = Math.round(entry.contentRect.width);
  if (!width || width === graphWidth) return;
  const first = !graphWidth;
  graphWidth = width;
  if (!first) graph?.fit();
}).observe($('.canvas-wrap'));
IcebergAccount.mount($('#account'));
render();

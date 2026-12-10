// The Evaluations page: question sets, runs and comparisons, over the same REST API agents use.
// Text from the API is only ever set with textContent, never parsed as HTML.
'use strict';

// Getting started, in the account menu: this extension's page in the platform's documentation.
const GUIDE = 'https://sanderdw.github.io/iceberg-data-platform/evaluations/';
const $ = (id) => document.getElementById(id);
const state = { me: null, roles: {}, sets: [], set: null, view: 'runs', picked: [] };
const WRITERS = ['writer', 'admin', 'bucket-admin'];
const ENVIRONMENTS = { development: 'Development', acceptance: 'Acceptance', production: 'Production' };
const ADMINS = ['admin', 'bucket-admin'];
const TEMPLATE = `cases:
- name: delay_by_carrier
  inputs:
    question: Which carrier has the highest average departure delay?
  expected_output:
    query:
      metrics: [average_departure_delay]
      dimensions: [{field: CARRIER.name}]
      order_by: [{name: average_departure_delay, desc: true}]
- name: runway_split
  inputs:
    question: What is the average delay by runway length?
  expected_output: {refusal: fan_out}
`;

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === 'class') node.className = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (value !== undefined && value !== null && value !== false) node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

async function api(method, path, body) {
  const response = await fetch('/api/v1' + path, {
    method, credentials: 'same-origin',
    headers: { 'content-type': 'application/json', 'x-iceberg-evaluations': '1' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) { showSignin(); throw new Error(data.error || 'Sign in again.'); }
  if (!response.ok) throw Object.assign(new Error(data.error || `The request failed (${response.status}).`), { code: data.code });
  return data;
}

function show(id) {
  for (const main of document.querySelectorAll('main')) main.hidden = main.id !== id;
}

function showSignin() {
  show('signin');
  IcebergAccount.mount($('account'));
  $('signin-link').href = `/auth/login?return_to=${encodeURIComponent('/' + location.hash)}`;
}

// Each page has two live regions that are always there, so a screen reader reads what is set in them:
// one for messages and one, an alert, for errors.
function tell(statusId, alertId, text, error) {
  $(statusId).textContent = error ? '' : text || '';
  $(alertId).textContent = error ? text || '' : '';
}
function notice(text, error = false) { tell('notice', 'alert', text, error); }

const SAID = { queued: 'is queued', running: 'is running', success: 'succeeded', failed: 'failed', error: 'failed', cancelled: 'was stopped' };
const runSaid = (status) => SAID[status] || `is ${status}`;

// One timer for the page. A hidden tab polls nothing: it catches up as soon as it is shown again.
let poller = null;
let pollLater = null;
function schedulePoll(fn, ms) {
  stopPoll();
  poller = setTimeout(() => { poller = null; if (document.hidden) pollLater = fn; else fn(); }, ms);
}
function stopPoll() { clearTimeout(poller); poller = null; pollLater = null; }
document.addEventListener('visibilitychange', () => {
  if (document.hidden || !pollLater) return;
  const fn = pollLater;
  pollLater = null;
  fn();
});

// Draw a part of the page again in place: open answers stay open and the focused control keeps focus.
function redraw(node, ...children) {
  const open = new Set([...node.querySelectorAll('details[open][data-key]')].map((d) => d.dataset.key));
  const active = document.activeElement;
  let key = null;
  if (active && active !== node && node.contains(active)) {
    if (active.id) key = `#${CSS.escape(active.id)}`;
    else if (active.tagName === 'SUMMARY' && active.parentElement.dataset.key) key = `details[data-key="${CSS.escape(active.parentElement.dataset.key)}"] > summary`;
    else if (active.getAttribute('href')) key = `[href="${CSS.escape(active.getAttribute('href'))}"]`;
  }
  node.replaceChildren(...children);
  for (const details of node.querySelectorAll('details[data-key]')) if (open.has(details.dataset.key)) details.open = true;
  if (key) node.querySelector(key)?.focus({ preventScroll: true });
}

// A confirmation in a modal dialog; Escape or Cancel says no. With a name, the button waits until it is typed.
function confirmDialog(title, text, action, name = null) {
  const dialog = $('dialog');
  return new Promise((resolve) => {
    const typed = name ? el('input', { type: 'text', autocomplete: 'off', spellcheck: 'false' }) : null;
    const yes = el('button', { type: 'submit', class: 'button danger primary', disabled: Boolean(name) }, action);
    const no = el('button', { type: 'button', class: 'button ghost', onclick: () => dialog.close('cancel') }, 'Cancel');
    if (typed) typed.addEventListener('input', () => { yes.disabled = typed.value !== name; });
    dialog.replaceChildren(el('form', { method: 'dialog', class: 'stack', onsubmit: (event) => { event.preventDefault(); if (!yes.disabled) dialog.close('ok'); } },
      el('h2', { id: 'dialog-title' }, title), el('p', {}, text),
      typed ? el('label', { class: 'field' }, el('span', {}, `Type ${name} to confirm`), typed) : null,
      el('div', { class: 'dialog-actions' }, no, yes)));
    dialog.onclose = () => resolve(dialog.returnValue === 'ok');
    dialog.returnValue = '';
    dialog.showModal();
    (typed || no).focus();
  });
}

function crumbs(...items) {
  $('crumbs').replaceChildren(...items.flatMap((item, i) => [
    ...(i ? [el('span', {}, '/')] : []),
    item.href ? el('a', { href: item.href }, item.label) : el('span', {}, item.label),
  ]));
}

// The team's databases in an environment, by name; the API takes their id.
function databaseOptions(team, environment, selected) {
  const found = (state.me.databases || []).filter((d) => d.team === team && d.environment === environment);
  return [el('option', { value: '' }, 'None'),
    ...found.map((d) => el('option', { value: d.id, selected: d.id === selected }, d.name))];
}

// Times from the API are RFC 3339 strings in UTC.
const when = (t) => (t ? new Date(t).toLocaleString() : '');
const pct = (r) => (r === null || r === undefined ? '–' : `${Math.round(r * 100)}%`);
const RATE_TONES = { high: 'success', mid: 'warning', low: 'fail' };
const rateClass = (r) => (r === null || r === undefined ? '' : r >= 0.9 ? 'high' : r >= 0.6 ? 'mid' : 'low');
const teamName = (team) => (state.me.memberships.find((m) => m.team === team) || {}).teamName || team;
const membership = (team) => state.me.memberships.find((m) => m.team === team) || { team, teamName: team, role: state.roles[team] };
const enabledIn = (team, environment) =>
  ((state.me.enabledEnvironments.find((e) => e.team === team) || {}).environments || []).includes(environment);

// A finished run with too many unanswered questions has no pass rate: it measured the outage, not the agent.
const unreliable = (run) => run.status === 'success' && run.summary.reliable === false;
const startedBy = (run) => [run.triggeredBy, run.agent ? el('span', { class: 'agent' }, 'Through an AI agent') : null];

// A status colours its dot and its words (design-system.css): success, warning, fail, or grey for the rest.
const TONES = { success: 'success', queued: 'warning', running: 'warning', failed: 'fail', error: 'fail' };
const STATUS_LABELS = { success: 'Succeeded', cancelled: 'Stopped' };
const statusLabel = (status) => STATUS_LABELS[status] || (status ? status[0].toUpperCase() + status.slice(1) : '');
const environmentLabel = (environment) => ENVIRONMENTS[environment] || environment;
function chip(tone, label, title) {
  return el('span', { class: `chip ${tone}`, title }, el('i', { class: `status-dot ${tone}`, 'aria-hidden': 'true' }), label);
}
function statusChip(run) {
  return unreliable(run) ? chip('fail', 'Not reliable') : chip(TONES[run.status] || 'idle', statusLabel(run.status));
}
// An on/off setting is a switch: a button with role="switch", named by the label around it.
function sw(checked, disabled = false) {
  return el('button', { type: 'button', class: 'switch', role: 'switch', 'aria-checked': String(checked), disabled,
    onclick: (event) => event.currentTarget.setAttribute('aria-checked', String(event.currentTarget.getAttribute('aria-checked') !== 'true')) });
}
const switchedOn = (control) => control.getAttribute('aria-checked') === 'true';

// Home: question sets

async function home() {
  show('home');
  crumbs({ label: 'Question sets' });
  const { questionSets } = await api('GET', '/question-sets');
  state.sets = questionSets;
  $('new-set').hidden = !state.me.memberships.some((m) => WRITERS.includes(m.role)) || !$('new-set-form').hidden;
  $('set-list').replaceChildren(...(questionSets.length ? questionSets.map((s) => {
    const last = s.lastRun;
    const rate = last && last.summary ? last.summary.passRate : null;
    const scored = last && last.status === 'success' && !unreliable(last);
    return el('a', { class: 'card set-card', href: `#/sets/${s.id}` },
      el('p', { class: 'eyebrow' }, `${teamName(s.team)} · ${environmentLabel(s.environment)}`),
      el('h2', {}, s.name),
      // The pass rate is a judged value: its dot says how good it is, the number says how much.
      el('div', { class: 'rate' }, scored ? el('i', { class: `status-dot ${RATE_TONES[rateClass(rate)] || ''}`, 'aria-hidden': 'true' }) : null,
        scored ? pct(rate) : '–'),
      el('p', { class: 'small' }, last ? `Last run ${when(last.createdAt)} · ${unreliable(last) ? 'not reliable' : statusLabel(last.status).toLowerCase()}` : 'Not run yet'));
  }) : [el('div', { class: 'card empty-state' }, el('h3', {}, 'No question sets yet'),
    el('p', {}, state.me.memberships.some((m) => WRITERS.includes(m.role))
      ? 'Create one with New question set, or ask your AI agent to write cases for a semantic model.'
      : 'A writer in your team creates them; their runs show here.'))]));
  $('mcp-command').textContent = `Address    ${location.origin}/mcp\nClient ID  iceberg-evaluations-mcp`;
}

async function newSetForm() {
  const form = $('new-set-form');
  const teams = state.me.memberships.filter((m) => WRITERS.includes(m.role));
  const team = el('select', { name: 'team' }, teams.map((m) => el('option', { value: m.team }, m.teamName)));
  const environment = el('select', { name: 'environment' },
    Object.entries(ENVIRONMENTS).map(([value, label]) => el('option', { value }, label)));
  const model = el('select', { name: 'model' }, el('option', { value: '' }, 'Choose a team and environment'));
  const name = el('input', { type: 'text', name: 'name', placeholder: 'flights_checks', required: true });
  const target = el('select', { name: 'target' });
  const yaml = el('textarea', { class: 'code editor', name: 'yaml', spellcheck: 'false' }, TEMPLATE);
  const error = el('p', { class: 'small error', role: 'alert' });
  const off = el('div');
  let models = [];
  async function loadModels() {
    error.textContent = '';
    off.replaceChildren();
    if (!enabledIn(team.value, environment.value)) {
      // Evaluations reads the semantic models as the team's service account, which exists only where it is enabled.
      models = [];
      model.replaceChildren(el('option', { value: '' }, 'Not available'));
      off.replaceChildren(IcebergSettings.notice(membership(team.value), environment.value));
      return;
    }
    model.replaceChildren(el('option', { value: '' }, 'Loading…'));
    try {
      ({ semanticModels: models } = await api('GET', `/teams/${team.value}/environments/${environment.value}/agent-setup`));
      model.replaceChildren(...(models.length ? models.map((m, i) => el('option', { value: i },
        `${m.databaseName} / ${m.semanticModel.namespace.join('.')} / ${m.name}${m.shared ? ' (shared)' : ''}`))
        : [el('option', { value: '' }, 'No semantic models here')]));
      pickTarget();
      error.textContent = '';
    } catch (e) {
      models = [];
      model.replaceChildren(el('option', { value: '' }, 'Not available'));
      error.textContent = e.message;
    }
  }
  // By default the results go to the database of the semantic model, when it is the team's own.
  function pickTarget() {
    const chosen = models[Number(model.value)];
    target.replaceChildren(...databaseOptions(team.value, environment.value,
      chosen && !chosen.shared ? chosen.semanticModel.database : ''));
  }
  team.addEventListener('change', loadModels);
  environment.addEventListener('change', loadModels);
  model.addEventListener('change', pickTarget);
  form.replaceChildren(
    el('h2', {}, 'New question set'),
    el('div', { class: 'form-grid' },
      el('label', { class: 'field' }, el('span', {}, 'Team'), team),
      el('label', { class: 'field' }, el('span', {}, 'Environment'), environment),
      el('label', { class: 'field' }, el('span', {}, 'Name'), name)),
    off,
    el('label', { class: 'field' }, el('span', {}, 'Semantic model'), model),
    el('label', { class: 'field' }, el('span', {}, 'Results to this team database (Iceberg)'), target),
    el('label', { class: 'field' }, el('span', {}, 'Cases (YAML)'), yaml),
    error,
    el('div', { class: 'actions' },
      el('button', { type: 'submit', class: 'button primary' }, 'Create'),
      el('button', { type: 'button', class: 'button ghost', onclick: () => { form.hidden = true; $('new-set').hidden = false; state.afterEnable = null; } }, 'Cancel')));
  form.onsubmit = async (event) => {
    event.preventDefault();
    const chosen = models[Number(model.value)];
    if (!chosen) { error.textContent = 'Choose a semantic model.'; return; }
    try {
      const created = await api('POST', '/question-sets', {
        team: team.value, environment: environment.value, name: name.value, semanticModel: chosen.semanticModel, yaml: yaml.value,
        targetDatabase: target.value,
      });
      location.hash = `#/sets/${created.id}`;
    } catch (e) { error.textContent = e.message; }
  };
  form.hidden = false;
  // One accent button per view: while the form is open, its Create is the one.
  $('new-set').hidden = true;
  state.afterEnable = loadModels;
  await loadModels();
}

// One question set

async function questionSet(id, view) {
  show('set');
  notice('');
  const set = state.set = await api('GET', `/question-sets/${id}`);
  state.view = view || state.view;
  state.picked = [];
  crumbs({ label: 'Question sets', href: '#/' }, { label: set.name });
  $('set-team').textContent = `${teamName(set.team)} · ${environmentLabel(set.environment)} · version ${set.version}`;
  $('set-name').textContent = set.name;
  const mayRun = set.role && (set.environment === 'development' ? WRITERS : ADMINS).includes(set.role);
  const model = el('input', { type: 'text', placeholder: 'The agent\'s default', size: 28 });
  $('set-actions').replaceChildren(...(mayRun ? [el('label', { class: 'field' }, el('span', {}, 'LLM'), model), el('button', { type: 'button', class: 'button primary', onclick: async () => {
    try {
      const run = await api('POST', `/question-sets/${id}/runs`, { llmModel: model.value.trim() });
      state.view = 'runs';
      await questionSet(id);
      notice(`Run ${run.id} started.`);
    } catch (e) { notice(e.message, true); }
  } }, 'Run now'), el('button', { type: 'button', class: 'button', title: 'One run with the semantic model and one where the same LLM has only the table schemas', onclick: async () => {
    try {
      await api('POST', `/question-sets/${id}/semantic-model-uplift`, { llmModel: model.value.trim() });
      state.view = 'runs';
      await questionSet(id);
      notice('Started two runs: one with the semantic model and one with only the table schemas.');
    } catch (e) { notice(e.message, true); }
  } }, 'Run semantic model uplift')] : []));
  for (const button of $('set-views').querySelectorAll('button')) {
    button.setAttribute('aria-pressed', String(button.dataset.view === state.view));
    button.onclick = () => { state.view = button.dataset.view; renderSetView(); };
  }
  renderSetView();
}

function renderSetView() {
  for (const button of $('set-views').querySelectorAll('button')) {
    button.setAttribute('aria-pressed', String(button.dataset.view === state.view));
  }
  const views = { runs: runsView, cases: casesView, schedules: schedulesView, settings: settingsView };
  $('view').replaceChildren(...views[state.view](state.set));
  watchRuns();
}

// While a run is going only the table of runs is drawn again: what is picked, focus and open pages stay.
// A status that changes is read out. It leaves a page someone has moved on from alone.
function watchRuns() {
  stopPoll();
  const { id, runs } = state.set;
  if (state.view !== 'runs' || !runs.some((r) => ['queued', 'running'].includes(r.status))) return;
  const current = () => !$('set').hidden && state.set?.id === id && state.view === 'runs';
  schedulePoll(async () => {
    if (!current()) return;
    const set = await api('GET', `/question-sets/${id}`).catch(() => null);
    if (!current()) return;
    if (set) {
      const was = new Map(state.set.runs.map((r) => [r.id, r.status]));
      const said = set.runs.filter((r) => was.get(r.id) !== r.status).map((r) => `The run of ${when(r.createdAt)} ${runSaid(r.status)}.`);
      state.set = set;
      if ($('runs-table') && set.runs.length) redraw($('runs-table'), runsTable(set));
      else return renderSetView();
      if (said.length) notice(said.join(' '));
    }
    watchRuns();
  }, 3000);
}

function runsView(set) {
  if (!set.runs.length) return [el('p', {}, 'No runs yet. Run the question set to see how the agent does.')];
  const compare = el('button', { type: 'button', class: 'button', id: 'compare-runs', disabled: state.picked.length !== 2, onclick: () => {
    const [a, b] = state.picked;
    location.hash = `#/compare/${a}/${b}`;
  } }, 'Compare two runs');
  return [el('div', { class: 'actions' }, compare), el('div', { id: 'runs-table' }, runsTable(set))];
}

function runsTable(set) {
  const rows = set.runs.map((run) => {
    const pick = el('input', { type: 'checkbox', id: `pick-${run.id}`, 'aria-label': `Pick the run of ${when(run.createdAt)} for comparison`, checked: state.picked.includes(run.id), onchange: (event) => {
      state.picked = event.target.checked ? [...state.picked, run.id].slice(-2) : state.picked.filter((r) => r !== run.id);
      $('compare-runs').disabled = state.picked.length !== 2;
    } });
    const s = run.summary || {};
    const partner = run.pair && set.runs.find((r) => r.pair === run.pair && r.arm !== run.arm);
    const measured = run.arm === 'control' && partner && partner.status === 'success' && run.status === 'success';
    return el('tr', { class: 'run-row' },
      el('td', {}, pick),
      el('td', { class: 'nowrap' }, el('a', { href: `#/runs/${run.id}` }, when(run.createdAt))),
      el('td', {}, statusChip(run)),
      el('td', { class: 'nowrap' }, unreliable(run) ? `${s.errors} of ${s.cases} got no answer`
        : run.status === 'success' ? `${pct(s.passRate)} (${s.passed}/${s.answered ?? s.cases})` : run.error || ''),
      el('td', {}, run.llmModel || 'Default',
        run.arm === 'control' ? el('span', { class: 'agent' }, 'Schemas only') : null,
        measured ? el('a', { class: 'agent', href: `#/compare/${run.id}/${partner.id}` }, 'What the semantic model adds') : null),
      el('td', { class: 'nowrap' }, s.inputTokens !== undefined ? `${s.inputTokens + s.outputTokens} tokens` : ''),
      el('td', {}, startedBy(run)));
  });
  return el('table', {}, el('thead', {}, el('tr', {}, ['', 'Started', 'Status', 'Passed', 'LLM', 'Usage', 'By'].map((h) => el('th', {}, h)))),
    el('tbody', {}, rows));
}

function casesView(set) {
  const editable = set.role && (set.environment === 'development' ? WRITERS : ADMINS).includes(set.role);
  const yaml = el('textarea', { class: 'code editor', spellcheck: 'false', readonly: !editable }, set.yaml);
  const note = el('input', { type: 'text', placeholder: 'For the version history' });
  const sql = el('textarea', { class: 'code editor', spellcheck: 'false', placeholder: '-- Q: …\n-- query_semantic_model: {…}' });
  const save = async () => {
    try {
      await api('PATCH', `/question-sets/${set.id}`, { yaml: yaml.value, note: note.value || null });
      state.view = 'cases';
      await questionSet(set.id);
      notice('Saved as a new version.');
    } catch (e) { notice(e.message, true); }
  };
  const importSql = async () => {
    try {
      const result = await api('POST', `/question-sets/${set.id}/import`, { questionsSql: sql.value });
      state.view = 'cases';
      await questionSet(set.id);
      notice(`Imported ${result.imported} questions.`);
    } catch (e) { notice(e.message, true); }
  };
  return [
    el('section', { class: 'card' }, el('h2', {}, 'Cases'),
      el('p', { class: 'small' }, 'Each case has a question and one expected outcome: query (the governed query that answers it), refusal (an error code the agent must explain), clarify (ask back) or decline (no answer from this semantic model).'),
      el('label', { class: 'field' }, el('span', {}, 'Cases (YAML)'), yaml),
      editable ? el('div', { class: 'actions' }, el('label', { class: 'field' }, el('span', {}, 'What changed'), note),
        el('button', { type: 'button', class: 'button', onclick: save }, 'Save')) : null),
    editable ? el('section', { class: 'card' }, el('h2', {}, 'Import questions'),
      el('p', { class: 'small' }, 'Paste a semantic model\'s <name>.questions.sql. Questions with the same name are replaced.'),
      el('label', { class: 'field' }, el('span', {}, 'Questions (SQL)'), sql),
      el('div', { class: 'actions' }, el('button', { type: 'button', class: 'button', onclick: importSql }, 'Import'))) : null,
    el('section', { class: 'card' }, el('h2', {}, 'Versions'),
      el('table', {}, el('tbody', {}, set.versions.map((v) => el('tr', {},
        el('td', { class: 'nowrap' }, `v${v.version}`), el('td', {}, `${v.cases} cases`), el('td', {}, v.note),
        el('td', { class: 'nowrap' }, when(v.createdAt)), el('td', {}, v.createdBy)))))),
  ];
}

function schedulesView(set) {
  const admin = ADMINS.includes(set.role);
  const cron = el('input', { type: 'text', placeholder: '0 6 * * 1', autocomplete: 'off', spellcheck: 'false' });
  const model = el('input', { type: 'text', placeholder: 'The agent\'s default' });
  const change = async (call) => {
    try {
      await call();
      state.view = 'schedules';
      await questionSet(set.id);
    } catch (e) { notice(e.message, true); }
  };
  // A schedule that is off has no next run.
  const rows = set.schedules.map((s) => el('tr', {},
    el('td', {}, el('code', {}, s.cron)), el('td', {}, s.llmModel || 'Default'),
    el('td', {}, chip(s.enabled ? 'success' : 'idle', s.enabled ? 'On' : 'Off')), el('td', { class: 'nowrap' }, s.nextRunAt ? `Next ${when(s.nextRunAt)}` : ''),
    el('td', {}, admin ? el('div', { class: 'actions' },
      el('button', { type: 'button', class: 'button small', onclick: () => change(() => api('PATCH', `/schedules/${s.id}`, { enabled: !s.enabled })) }, s.enabled ? 'Turn off' : 'Turn on'),
      el('button', { type: 'button', class: 'button danger small', onclick: () => change(() => api('DELETE', `/schedules/${s.id}`)) }, 'Delete')) : '')));
  return [
    rows.length ? el('section', { class: 'card' }, el('h2', {}, `Schedules (${rows.length})`), el('table', {}, el('tbody', {}, rows)))
      : el('p', {}, 'No schedules. A scheduled run asks the same questions on a cron schedule, in UTC.'),
    admin ? el('section', { class: 'card' }, el('h2', {}, 'Add a schedule'),
      el('div', { class: 'form-grid' },
        el('label', { class: 'field' }, el('span', {}, 'Cron (UTC)'), cron),
        el('label', { class: 'field' }, el('span', {}, 'LLM'), model)),
      el('div', { class: 'actions' }, el('button', { type: 'button', class: 'button', onclick: async () => {
        try {
          await api('POST', `/question-sets/${set.id}/schedules`, { cron: cron.value.trim(), llmModel: model.value.trim() });
          state.view = 'schedules';
          await questionSet(set.id);
        } catch (e) { notice(e.message, true); }
      } }, 'Add'))) : el('p', { class: 'small' }, 'Team administrators schedule runs.'),
  ];
}

function settingsView(set) {
  const editable = set.role && (set.environment === 'development' ? WRITERS : ADMINS).includes(set.role);
  const description = el('input', { type: 'text', value: set.description || '' });
  const rubric = el('textarea', { rows: 4 }, set.rubric || '');
  const target = el('select', {}, databaseOptions(set.team, set.environment, set.targetDatabase));
  return [el('section', { class: 'card' },
    el('dl', { class: 'facts' },
      el('dt', {}, 'Agent'), el('dd', {}, set.agent),
      el('dt', {}, 'Semantic model'), el('dd', {}, `${set.semanticModel.database} / ${set.semanticModel.namespace.join('.')} / ${set.semanticModel.name}`),
      el('dt', {}, 'Created'), el('dd', {}, `${when(set.createdAt)} by ${set.createdBy}`)),
    el('label', { class: 'field' }, el('span', {}, 'Description'), description),
    el('label', { class: 'field' }, el('span', {}, 'Judge rubric (with an LLM judge configured)'), rubric),
    el('label', { class: 'field' }, el('span', {}, 'Results to this team database (Iceberg)'), target),
    editable ? el('div', { class: 'actions' },
      el('button', { type: 'button', class: 'button', onclick: async () => {
        try {
          await api('PATCH', `/question-sets/${set.id}`, { description: description.value, rubric: rubric.value,
            targetDatabase: target.value.trim() });
          state.view = 'settings';
          await questionSet(set.id);
          notice('Saved.');
        } catch (e) { notice(e.message, true); }
      } }, 'Save'),
      el('button', { type: 'button', class: 'button danger', onclick: async () => {
        // The API wants the exact name back, so a slip of the hand deletes nothing.
        if (!await confirmDialog(`Delete ${set.name}?`, 'Its versions, runs and schedules go. The results in Iceberg stay.', 'Delete question set', set.name)) return;
        try { await api('DELETE', `/question-sets/${set.id}?confirmName=${encodeURIComponent(set.name)}`); location.hash = '#/'; } catch (e) { notice(e.message, true); }
      } }, 'Delete')) : null)];
}

// One run, and two runs compared

function scoreChips(scores) {
  return el('div', { class: 'chips' }, Object.entries(scores || {}).map(([name, s]) =>
    chip(s.value ? 'success' : 'fail', name, s.reason)));
}

// While the run is going it is drawn again in place every few seconds: open answers stay open, focus
// stays, and a status that changes is read out.
async function runPage(id, refresh = false) {
  const page = location.hash;
  if (!refresh) { show('run'); $('run-notice').textContent = ''; }
  const run = await api('GET', `/runs/${id}`);
  if (location.hash !== page) return;
  const before = $('run-view').dataset.status;
  crumbs({ label: 'Question sets', href: '#/' }, { label: run.questionSetName, href: `#/sets/${run.questionSet}` },
    { label: 'Run' });
  $('run-eyebrow').textContent = `${run.questionSetName} · version ${run.version} · ${run.llmModel || 'the default LLM'}`;
  $('run-title').textContent = unreliable(run) ? 'Not reliable'
    : run.status === 'success' ? `${pct(run.summary.passRate)} passed` : statusLabel(run.status);
  const s = run.summary || {};
  const view = $('run-view');
  (refresh ? redraw : (node, ...children) => node.replaceChildren(...children))(view,
    el('section', { class: 'summary' },
      el('div', {}, el('span', { class: 'eyebrow' }, 'Cases'), `${s.passed ?? '–'} / ${s.cases ?? '–'}`),
      el('div', {}, el('span', { class: 'eyebrow' }, 'Median'), s.medianSeconds !== undefined ? `${s.medianSeconds} s` : '–'),
      el('div', {}, el('span', { class: 'eyebrow' }, 'Tokens'), s.inputTokens !== undefined ? `${s.inputTokens} in · ${s.outputTokens} out` : '–'),
      el('div', {}, el('span', { class: 'eyebrow' }, 'Results'), s.published || '–'),
      el('div', {}, el('span', { class: 'eyebrow' }, 'Started by'), startedBy(run))),
    run.error ? el('p', { class: 'small error' }, run.error) : '',
    unreliable(run) ? el('p', { class: 'small error' }, `${s.errors} of ${s.cases} questions got no answer, so this run has no pass rate. It says nothing about the agent: see the errors below, fix the cause and run it again.`) : '',
    el('table', { class: 'stacked' }, el('thead', {}, el('tr', {}, ['Case', 'Expected', 'Result', 'Scores', 'Answer'].map((h) => el('th', {}, h)))),
      el('tbody', {}, run.cases.map((c) => el('tr', {},
        el('td', {}, el('strong', {}, c.name), el('div', { class: 'reason' }, c.question)),
        el('td', { 'data-label': 'Expected' }, el('span', { class: 'tag' }, c.kind)),
        el('td', { 'data-label': 'Result' }, chip(c.passed ? 'success' : 'fail', c.passed ? 'Passed' : 'Failed')),
        el('td', { 'data-label': 'Scores' }, scoreChips(c.scores), ...Object.entries(c.scores || {}).filter(([, v]) => !v.value)
          .map(([k, v]) => el('div', { class: 'reason' }, `${k}: ${v.reason}`))),
        el('td', { 'data-label': 'Answer' }, c.error ? el('span', { class: 'small error' }, c.error) : el('details', { 'data-key': c.name },
          el('summary', {}, `${(c.durationMs / 1000).toFixed(1)} s · ${c.inputTokens + c.outputTokens} tokens`),
          el('p', { class: 'answer' }, c.answer),
          c.traceId ? el('p', { class: 'reason' }, `trace ${c.traceId}`) : null)))))));
  view.dataset.status = run.status;
  if (refresh && before !== run.status) $('run-notice').textContent = `The run ${runSaid(run.status)}.`;
  if (run.status === 'queued' || run.status === 'running') schedulePoll(() => runPage(id, true), 3000);
}

const CHANGES = { fixed: 'Fixed', broken: 'Broken', same: 'Same', no_answer: 'No answer' };
const CHANGE_TONES = { fixed: 'success', broken: 'fail', no_answer: 'warning' };

async function comparePage(a, b) {
  show('run');
  $('run-notice').textContent = '';
  delete $('run-view').dataset.status;
  const result = await api('GET', `/runs/${a}/compare/${b}`);
  crumbs({ label: 'Question sets', href: '#/' }, { label: 'Compare' });
  $('run-eyebrow').textContent = `${result.baseline.llmModel || 'Default LLM'} → ${result.candidate.llmModel || 'default LLM'}`;
  $('run-title').textContent = result.reliable ? `${result.change.fixed} fixed · ${result.change.broken} broken`
    : 'Not reliable';
  if (!result.reliable) $('run-eyebrow').textContent += ' · one of these runs got too few answers to compare';
  const up = result.uplift;
  if (up) {
    $('run-eyebrow').textContent = 'Same LLM, same questions: only the table schemas → the semantic model';
    $('run-title').textContent = `${pct(up.control)} → ${pct(up.semantic)} (${up.points >= 0 ? '+' : ''}${up.points} points)`;
  }
  $('run-view').replaceChildren(up ? el('section', { class: 'card' },
    el('h2', {}, 'What the semantic model adds'),
    el('p', { class: 'small' }, `${up.questions} questions both answered, on the checks both have. The right answer is the semantic model's own query, so this measures matching its definitions: agreed definitions are part of what it adds.`),
    el('table', {}, el('thead', {}, el('tr', {}, ['Expected', 'Questions', 'Schemas only', 'Semantic model', 'Points'].map((h) => el('th', {}, h)))),
      el('tbody', {}, Object.entries(up.byKind).map(([kind, r]) => el('tr', {},
        el('td', {}, el('span', { class: 'tag' }, kind)), el('td', {}, r.questions), el('td', {}, pct(r.control)), el('td', {}, pct(r.semantic)), el('td', {}, r.points)))))) : '', el('table', { class: 'stacked' },
    el('thead', {}, el('tr', {}, ['Case', 'Change', 'Before', 'After'].map((h) => el('th', {}, h)))),
    el('tbody', {}, result.cases.map((c) => el('tr', {},
      el('td', {}, el('strong', {}, c.name), el('div', { class: 'reason' }, c.question)),
      el('td', { 'data-label': 'Change' }, chip(CHANGE_TONES[c.change] || 'idle', CHANGES[c.change] || c.change)),
      el('td', { 'data-label': 'Before' }, c.baseline ? scoreChips(c.baseline.scores) : '–', c.baseline ? el('p', { class: 'answer' }, c.baseline.answer) : null),
      el('td', { 'data-label': 'After' }, c.candidate ? scoreChips(c.candidate.scores) : '–', c.candidate ? el('p', { class: 'answer' }, c.candidate.answer) : null))))));
}

// Live evaluation of one team environment

async function livePage(team, environment) {
  show('live');
  crumbs({ label: 'Question sets', href: '#/' }, { label: 'Settings', href: IcebergSettings.href(team) }, { label: 'Live' });
  $('live-eyebrow').textContent = `${teamName(team)} · ${environmentLabel(environment)}`;
  const say = (text, error = false) => tell('live-notice', 'live-alert', text, error);
  const setting = await api('GET', `/teams/${team}/environments/${environment}/live`);
  const { reviews } = await api('GET', `/teams/${team}/environments/${environment}/reviews?status=open`);
  const sets = state.sets.length ? state.sets : (await api('GET', '/question-sets')).questionSets;
  const targets = sets.filter((s) => s.team === team && s.environment === environment);
  const admin = ADMINS.includes(state.roles[team]);
  const writer = WRITERS.includes(state.roles[team]);
  const enabled = sw(setting.enabled, !ADMINS.includes(state.roles[team]));
  const sample = el('input', { type: 'number', min: 1, max: 100, value: setting.samplePct });
  const cron = el('input', { type: 'text', value: setting.cron });
  const target = el('select', {}, databaseOptions(team, environment, setting.targetDatabase));
  const last = setting.lastSummary || {};
  $('live-view').replaceChildren(
    enabledIn(team, environment) ? '' : IcebergSettings.notice(membership(team), environment),
    el('section', { class: 'card' }, el('h2', {}, 'Settings'),
      el('p', { class: 'small' }, 'While this is on, Conversational BI keeps this team\'s conversations in this environment for its retention period, and only the Evaluations extension reads them. Switching it off deletes them.'),
      el('label', { class: 'check' }, enabled, 'Score new conversations'),
      el('div', { class: 'form-grid' },
        el('label', { class: 'field' }, el('span', {}, 'Sample %'), sample),
        el('label', { class: 'field' }, el('span', {}, 'Check (cron, UTC)'), cron),
        el('label', { class: 'field' }, el('span', {}, 'Scores to database'), target)),
      admin ? el('div', { class: 'actions' }, el('button', { type: 'button', class: 'button primary', onclick: async () => {
        try {
          await api('PATCH', `/teams/${team}/environments/${environment}/live`, { enabled: switchedOn(enabled),
            samplePct: Number(sample.value), cron: cron.value.trim(), targetDatabase: target.value.trim() });
          await livePage(team, environment);
          say('Saved.');
        } catch (e) { say(e.message, true); }
      } }, 'Save')) : el('p', { class: 'small' }, 'Team administrators change these settings.'),
      el('p', { class: 'reason' }, setting.lastChecked ? `Last check ${when(setting.lastChecked)}: ${last.error
        || `${last.checked} of ${last.conversations} conversations scored, ${last.flagged} flagged`}` : 'Not checked yet.')),
    el('section', { class: 'card' }, el('h2', {}, `To review (${reviews.length})`),
      reviews.length ? el('table', {}, el('tbody', {}, reviews.map((r) => {
        const into = el('select', {}, targets.map((s) => el('option', { value: s.id }, s.name)));
        const intoField = el('label', { class: 'field' }, el('span', {}, 'Into question set'), into);
        return el('tr', {},
          el('td', {}, el('strong', {}, r.question), el('p', { class: 'answer' }, r.answer),
            el('div', { class: 'reason' }, `${when(r.askedAt)} · ${r.llmModel || 'the default LLM'}`)),
          el('td', {}, scoreChips(r.scores), ...Object.entries(r.scores).filter(([, v]) => !v.value)
            .map(([k, v]) => el('div', { class: 'reason' }, `${k}: ${v.reason}`))),
          el('td', {}, writer ? el('div', { class: 'actions' },
            el('button', { type: 'button', class: 'button ghost', onclick: async () => {
              try {
                await api('PATCH', `/reviews/${r.id}`, { status: 'dismissed' });
                await livePage(team, environment);
                say('Dismissed.');
              } catch (e) { say(e.message, true); }
            } }, 'Dismiss'),
            targets.length ? intoField : null,
            targets.length ? el('button', { type: 'button', class: 'button', onclick: async () => {
              try {
                const done = await api('POST', `/reviews/${r.id}/add-to-question-set`, { questionSet: into.value });
                await livePage(team, environment);
                say(`Added as case ${done.case}.`);
              } catch (e) { say(e.message, true); }
            } }, 'Make a case') : null) : ''));
      }))) : el('p', {}, 'Nothing to review.')));
}

// Settings, with where Evaluations is enabled per team environment as its first option (the shared Settings page)

function settingsPage(section, team) {
  show('settings');
  crumbs({ label: 'Question sets', href: '#/' }, { label: 'Settings' });
  IcebergSettings.mount($('settings-view'), state.me.memberships, { team, section });
}

// Routing, session and theme

async function route() {
  stopPoll();
  state.afterEnable = null;
  const [path, query = ''] = location.hash.replace(/^#\/?/, '').split('?');
  const parts = path.split('/');
  try {
    if (parts[0] === 'sets' && parts[1]) await questionSet(parts[1]);
    else if (parts[0] === 'runs' && parts[1]) await runPage(parts[1]);
    else if (parts[0] === 'compare' && parts[2]) await comparePage(parts[1], parts[2]);
    else if (parts[0] === 'live' && parts[2]) await livePage(parts[1], parts[2]);
    else if (parts[0] === 'settings') settingsPage(parts[1], new URLSearchParams(query).get('team'));
    else await home();
  } catch (e) {
    show('home');
    $('set-list').replaceChildren(el('div', { class: 'alert error', role: 'alert' }, e.message));
  }
}

// Sign out of the extension and of Keycloak.
async function signOut() {
  const result = await (await fetch('/auth/logout', {method: 'POST', headers: {'x-iceberg-evaluations': '1'}, credentials: 'same-origin'})).json();
  location.href = result.logoutUrl || '/';
}

async function start() {
  IcebergAccount.mount($('account'));
  $('new-set').addEventListener('click', newSetForm);
  try {
    const session = await fetch('/api/session', { credentials: 'same-origin' }).then((r) => r.json());
    if (!session.authenticated) { showSignin(); return; }
    IcebergAccount.mount($('account'), { name: session.user || '', guide: GUIDE, signOut });
    state.me = await api('GET', '/me');
    IcebergAccount.mount($('account'), { name: state.me.user?.name || session.user || '', details: IcebergAccount.teams(state.me.memberships), guide: GUIDE, signOut });
    // Read-only: the read role in every team, so nothing here can be changed.
    $('read-only').hidden = state.me.memberships.some((m) => ['writer', 'admin', 'bucket-admin'].includes(m.role));
    IcebergApps.mount($('apps'), {...state.me.apps, current: state.me.extension});
    state.roles = Object.fromEntries(state.me.memberships.map((m) => [m.team, m.role]));
    IcebergSettings.configure({
      title: 'Evaluations',
      request: (method, path) => api(method, path),
      enables: 'Its question sets ask Conversational BI for the whole team, with what every member can read, and write '
        + 'results into the team\'s databases of this environment as the team\'s service account. Conversational BI has to be enabled here too.',
      disables: 'Question sets can no longer run here, their schedules stop, and live evaluation ends: the conversations it kept are deleted. '
        + 'Question sets, their runs and the results they wrote stay.',
      details: (entry) => el('a', { href: `#/live/${entry.team}/${entry.environment}` }, 'Live evaluation →'),
      onChange: async () => {
        state.me = await api('GET', '/me');
        // An open new-question-set form loads its semantic models again; any other page is drawn again.
        if (state.afterEnable) await state.afterEnable();
        else if (!location.hash.startsWith('#/settings')) await route();
      },
    });
    IcebergSettings.link($('settings-link'));
    window.addEventListener('hashchange', route);
    await route();
  } catch (error) {
    if (!$('signin').hidden) return;
    show('loading');
    Object.assign(document.querySelector('#loading p'), { className: 'alert error', textContent: error.message });
  }
}

start();

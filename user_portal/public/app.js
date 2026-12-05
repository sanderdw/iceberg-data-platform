let loginUrl = null;
const $ = (s) => document.querySelector(s);
const envNames = {development: 'Development', acceptance: 'Acceptance', production: 'Production'};
const roleNames = {reader: 'Read', writer: 'Read & write', admin: 'Administrator', 'bucket-admin': 'Database + bucket administration'};
let state, database = null, namespace = [], activeNotebook = null, browseVersion = 0;
let workspacePage = 'catalog', sharesContext = null, mountedHeader = {};
let restoringRoute = false, refreshingWorkspace = false, pendingActions = 0;
let teamMembersVersion = 0;
let databaseFormContext = null;
function saveRoute(replace = false) {
  if (!state || restoringRoute) return;
  const params = new URLSearchParams({team: state.activeTeam, environment: state.activeEnvironment});
  if (database) { params.set('database', database); namespace.forEach(part => params.append('namespace', part)); }
  if (selectedObject) { params.set('kind', selectedObject.kind); params.set('name', selectedObject.name); }
  if (activeNotebook) { params.set('notebook', activeNotebook.id); params.set('file', activeNotebook.selectedUrl); }
  const hash = `#${workspacePage}?${params}`;
  if (location.hash !== hash) history[replace ? 'replaceState' : 'pushState'](null, '', hash);
}
async function restoreRoute() {
  if (!state) return;
  const [page, query = ''] = location.hash.slice(1).split('?'), params = new URLSearchParams(query);
  restoringRoute = true;
  try {
    if (params.has('team') && state.teams.some(t => t.id === params.get('team')) && state.activeTeam !== params.get('team')) {
      state = await api('/team', 'PATCH', {team: params.get('team')}); resetEditor(); clearBrowser(); renderState();
    }
    if (state.environments.includes(params.get('environment')) && state.activeEnvironment !== params.get('environment')) {
      state = await api('/environment', 'PATCH', {environment: params.get('environment')}); resetEditor(); clearBrowser(); renderState();
    }
    const db = params.get('database');
    if (db && state.databases.some(d => d.id === db)) {
      await browse(db, params.getAll('namespace'));
      if (['table', 'view', 'semantic-model'].includes(params.get('kind')) && params.get('name')) await inspectObject(db, namespace, params.get('kind'), params.get('name'));
    } else clearBrowser();
    const notebook = state.notebooks.find(n => n.id === params.get('notebook'));
    if (notebook) {
      // Any notebook in the team's folder, by its path; anything else opens the starter notebook.
      const file = params.get('file') || '';
      const valid = file === notebook.filesUrl || (file.startsWith(notebook.filesUrl + '?file=') && /^[A-Za-z0-9_./-]+$/.test(file.slice(notebook.filesUrl.length + 6)) && !file.includes('..'));
      showNotebook(notebook, valid ? file : notebook.url);
    }
    showPage(Object.hasOwn(workspacePages, page) ? page : 'catalog');
  } finally { restoringRoute = false; saveRoute(true); }
}
window.addEventListener('hashchange', () => restoreRoute().catch(error => notice(error.message, true)));
const workspacePages = {
  team: ['Team overview', 'Your team, its members, and the workspace available in this environment.'],
  databases: ['Databases', 'Manage your team databases and explore data shared by other teams.'],
  catalog: ['Catalog', 'Explore your team databases and read-only data shared by other teams.'],
  notebooks: ['Notebooks', 'Analyze team data and read-only shared data with Python and SQL in marimo.'],
  shares: ['Data shares', 'Share data with other teams and external parties, and review data shared with your team.'],
  guide: ['Getting started', 'Notebook, your own tools or an AI agent. Three ways to work with your team data.'],
};
function showPage(page, updateRoute = true) {
  if (page !== workspacePage) clearNotice();
  workspacePage = page;
  for (const name of Object.keys(workspacePages)) $(`#${name}-page`).hidden = name !== page;
  document.querySelectorAll('header [data-page]').forEach(button => {
    if (button.dataset.page === page) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  $('#page-title').textContent = workspacePages[page][0];
  $('#page-description').textContent = workspacePages[page][1];
  if (page === 'team' && state) { renderTeamOverview(); loadTeamMembers(); }
  if (page === 'databases' && state) renderDatabases();
  if (page === 'shares') renderTeamShares();
  if (page === 'guide' && state) renderGuide();
  if (state) renderHeader();
  placeNotice();
  if (updateRoute) saveRoute();
}
document.querySelectorAll('header [data-page]').forEach(button => button.addEventListener('click', () => showPage(button.dataset.page)));
document.querySelectorAll('[data-workspace-page]').forEach(button => button.addEventListener('click', () => showPage(button.dataset.workspacePage)));
function element(tag, text, className) { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (className) e.className = className; return e; }
function placeNotice() { const target = !$('#login-screen').hidden ? $('#login-status') : workspacePage === 'notebooks' && !$('#editor').hidden ? $('#editor-status') : $('#workspace-status'); target.append($('#notice')); }
function clearNotice() { $('#notice').hidden = true; $('#notice').textContent = ''; }
// A form's error sits beside its buttons, where the person is looking, not in the notice at the top of the page.
function formError() { const e = element('p', '', 'form-error'); e.setAttribute('role', 'alert'); return e; }
function showFormError(target, error) { if (!target.isConnected) { notice(error.message, true); return; } target.textContent = error.message; target.scrollIntoView({block: 'nearest'}); }
function notice(message, error = false) { placeNotice(); $('#notice').textContent = message; $('#notice').className = error ? 'notice error' : 'notice'; $('#notice').hidden = false; }
function symbol(kind) {
  const paths = {database: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 4 16 4 16 0V5M4 12c0 4 16 4 16 0"/>', namespace: '<path d="m12 3 10 5-10 5L2 8Zm-10 9 10 5 10-5M2 17l10 5 10-5"/>', table: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M9 9v12"/>', view: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>', 'semantic-model': '<circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="6" r="2.5"/><circle cx="12" cy="18" r="2.5"/><path d="M8.5 6h7M7 8.2l4 7.6M17 8.2l-4 7.6"/>'};
  const e = element('span', undefined, 'object-icon');
  e.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true">${paths[kind]}</svg>`;
  return e;
}
function databaseOwner(db) { return db.ownerTeamName || state.teams.find(t => t.id === db.team)?.name || db.team; }
function databaseLabel(db) {
  const label = element('span', undefined, 'database-label');
  label.append(element('strong', db.name));
  if (db.shared) label.append(element('span', 'Shared · Read-only', 'chip shared-badge'), element('small', `Owner: ${databaseOwner(db)}`));
  return label;
}
function databaseGroups(items, getDatabase, renderItems) {
  return [false, true].flatMap(shared => {
    const groupItems = items.filter(item => Boolean(getDatabase(item)?.shared) === shared);
    if (!groupItems.length) return [];
    const group = element('section', undefined, `database-group${shared ? ' shared-databases' : ''}`);
    const title = shared ? 'Shared with your team' : 'Team databases';
    group.setAttribute('aria-label', title);
    group.append(element('h3', title, 'database-group-title'), ...renderItems(groupItems));
    return [group];
  });
}
function renderDatabaseContext(host, db) {
  host.hidden = !db?.shared;
  host.replaceChildren();
  if (db?.shared) host.append(element('span', 'Shared · Read-only', 'chip shared-badge'), element('span', `Owned by ${databaseOwner(db)} · Only shared tables, views and semantic models are available.`));
}
function renderNotebookContext(notebook) {
  const db = state.databases.find(d => d.id === notebook.database);
  $('#editor-title').textContent = $('#editor-title').title = `${db?.name || notebook.database} · ${envNames[notebook.environment]}`;
  renderDatabaseContext($('#editor-database-context'), db);
}
// A thin loading bar with words and the time it has taken covers the notebook frame until marimo has loaded.
let loaderTimer = null;
function notebookLoader(label) {
  let loader = $('#notebook-loader');
  if (!loader) {
    loader = element('div', undefined, 'notebook-loader'); loader.id = 'notebook-loader'; loader.setAttribute('role', 'status');
    const meta = element('div', undefined, 'loading'), time = element('span', '00:00', 'notebook-loader-time'); time.setAttribute('aria-hidden', 'true');
    const words = element('div'); words.append(element('span', '', 'notebook-loader-label'), time); meta.append(words); loader.append(meta);
    const start = Date.now(); clearInterval(loaderTimer);
    loaderTimer = setInterval(() => { const s = Math.floor((Date.now() - start) / 1000); time.textContent = `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`; }, 1000);
  }
  loader.querySelector('.notebook-loader-label').textContent = `${label}…`;
  return loader;
}
function hideNotebookLoader() { clearInterval(loaderTimer); loaderTimer = null; $('#notebook-loader')?.remove(); }
function resetEditor() { hideNotebookLoader(); closeNewNotebook(); $('#frame-host').replaceChildren(); $('#editor').hidden = true; $('#browser').hidden = false; activeNotebook = null; $('#notebook-empty').hidden = false; }
function loginScreen() { if (loginUrl) { $('#login').innerHTML = '<a class="button primary" href="/auth/login">Sign in with Keycloak</a>'; $('#login a').href = `/auth/login?return_to=${encodeURIComponent('/' + location.hash)}`; $('#login-screen .hint').textContent = 'Sign in with your Keycloak account. Your team roles decide what you can read, write and share.'; } $('#workspace-nav').hidden = true; $('#read-only').hidden = true; IcebergApps.mount($('#apps'), {}); mountedHeader = {}; IcebergAccount.mount($('#account')); sharesContext = null; databaseFormContext = null; $('#database-form').replaceChildren(); $('#team-shares').replaceChildren(); showPage('catalog', false); state = null; database = null; namespace = []; selectedObject = null; browseVersion++; resetEditor(); $('#workspace-screen').hidden = true; $('#login-screen').hidden = false; clearNotice(); placeNotice(); }
// A stopped server answers through the proxy with plain text, or not at all.
const serverDown = 'The workspace server is not responding. Try again in a moment.';
async function api(path, method = 'GET', body) { let response, result; try { response = await fetch(`/api${path}`, {method, headers: method === 'GET' ? {} : {'Content-Type': 'application/json', 'X-Portal-Request': '1'}, body: method === 'GET' ? undefined : JSON.stringify(body ?? {})}); } catch { throw new Error(serverDown); } try { result = await response.json(); } catch { throw new Error(response.status >= 500 ? serverDown : `The request failed with HTTP ${response.status}.`); } if (!response.ok) { if (response.status === 401) loginScreen(); throw new Error(result.error || 'The action failed.'); } return result; }
// Disabling the pressed button would drop keyboard focus to the page, so a button is only marked aria-disabled and a second
// press is ignored. A select is disabled instead, so no value is picked that would not be applied, and gets its focus back.
const working = new WeakSet();
async function busy(control, action, failed = error => notice(error.message, true)) {
  if (working.has(control)) return;
  const button = control instanceof HTMLButtonElement, focused = document.activeElement === control;
  working.add(control); pendingActions++;
  if (button) control.setAttribute('aria-disabled', 'true'); else control.disabled = true;
  try { await action(); } catch (error) { failed(error); }
  finally {
    pendingActions--; working.delete(control);
    if (button) control.removeAttribute('aria-disabled');
    else { control.disabled = false; if (focused && control.isConnected && document.activeElement === document.body) control.focus(); }
  }
}
// The header's right end, as in the administration portal and every extension: the Read-only pill when the person only
// reads in the active team, the Apps menu (apps-menu.js: the extensions, each in its own origin) and the account menu
// (account-menu.js: who is signed in, Getting started, the theme and Sign out). Each is mounted again only when it changes.
async function signOut() {
  try { const result = await api('/session', 'DELETE'); if (result.logoutUrl) { location.assign(result.logoutUrl); return; } loginScreen(); }
  catch (error) { notice(error.message, true); }
}
function renderHeader() {
  const team = state.teams.find(t => t.id === state.activeTeam);
  const role = team?.role || state.activeRole;
  $('#read-only').hidden = role !== 'reader';
  const apps = JSON.stringify(state.extensions || []);
  if (mountedHeader.apps !== apps) { IcebergApps.mount($('#apps'), {extensions: state.extensions || []}); mountedHeader.apps = apps; }
  const account = {name: state.user.name, details: [team ? `${team.name} · ${roleNames[role] || role}` : ''], guideCurrent: workspacePage === 'guide'};
  if (mountedHeader.account !== JSON.stringify(account)) {
    IcebergAccount.mount($('#account'), {...account, guide: () => showPage('guide'), signOut});
    mountedHeader.account = JSON.stringify(account);
  }
  fitHeader();
}
// On narrow screens the sections may not fit beside the actions: then the navigation takes its own row.
function fitHeader() {
  const header = document.querySelector('header');
  header.classList.remove('stacked');
  header.classList.toggle('stacked', header.scrollWidth > header.clientWidth);
}
const refitHeader = () => { if (!$('#workspace-nav').hidden) fitHeader(); };
window.addEventListener('resize', refitHeader);
document.fonts?.ready.then(refitHeader);
function renderState() {
  $('#login-screen').hidden = true; $('#workspace-screen').hidden = false; $('#workspace-nav').hidden = false; placeNotice();
  renderHeader();
  $('#team').replaceChildren(...state.teams.map(t => { const option = element('option', `${t.name} · ${roleNames[t.role] || t.role}`); option.value = t.id; return option; })); $('#team').value = state.activeTeam;
  $('#environment').replaceChildren(...state.environments.map(env => { const option = element('option', envNames[env]); option.value = env; return option; })); $('#environment').value = state.activeEnvironment;
  $('#databases').replaceChildren(...databaseGroups(state.databases, db => db, items => items.map(d => { const b = element('button', undefined, `db${database === d.id ? ' selected' : ''}`); const label = databaseLabel(d); label.append(element('small', envNames[d.environment])); b.append(symbol('database'), label); b.setAttribute('aria-pressed', String(database === d.id)); b.addEventListener('click', () => browse(d.id, [])); return b; })));
  renderDatabaseContext($('#catalog-database-context'), state.databases.find(d => d.id === database));
  if (database) {
    const selected = state.databases.find(d => d.id === database);
    if (selected) {
      $('#database-label').textContent = selected.name;
      const firstCrumb = $('#breadcrumbs button'); if (firstCrumb) firstCrumb.textContent = selected.name;
    }
  }
  if (!state.databases.length) $('#databases').append(element('p', 'This team has no databases in this environment yet.', 'hint'));
  $('#notebooks').replaceChildren(...databaseGroups(state.notebooks, n => state.databases.find(d => d.id === n.database), items => items.map(n => { const db = state.databases.find(d => d.id === n.database); const b = action('', () => showNotebook(n), 'db'), label = databaseLabel(db || {name: n.database}); label.append(element('small', envNames[n.environment])); b.append(label, element('span', '↗')); return b; })));
  if (activeNotebook) renderNotebookContext(activeNotebook);
  $('#notebook-examples-hint').hidden = !state.notebookExamples;
  if (!state.notebooks.length) $('#notebooks').append(element('p', 'Open a database in marimo to get started.', 'hint'));
  $('#notebook-databases').replaceChildren(...databaseGroups(state.databases, db => db, items => items.map(db => { const b = action('', () => openNotebook(db.id), 'db'); b.append(databaseLabel(db), element('span', '↗')); return b; })));
  if (!state.databases.length) $('#notebook-databases').append(element('p', 'This team has no databases in this environment yet.', 'hint'));
  const context = JSON.stringify([state.activeTeam, state.activeEnvironment, state.activeRole, state.databases.map(db => db.id)]);
  if (sharesContext !== context) { sharesContext = context; $('#team-shares').replaceChildren(); if (workspacePage === 'shares') renderTeamShares(); }
  renderDatabases();
  // The guide's examples follow the active team, environment and role.
  if (workspacePage === 'guide') renderGuide();
  if (workspacePage === 'team') {
    renderTeamOverview();
    if ($('#team-members').dataset.context !== teamMembersContext()) loadTeamMembers();
  }
}
function teamMembersContext() { return JSON.stringify([state.user.id, state.activeTeam, state.activeEnvironment]); }
function renderTeamOverview() {
  const team = state.teams.find(t => t.id === state.activeTeam);
  $('#team-name').textContent = team.name;
  $('#team-description').textContent = team.description || '';
  $('#team-description').hidden = !team.description;
  $('#team-summary').replaceChildren(facts([
    ['Your role', roleNames[team.role] || team.role],
    ['Environment', envNames[state.activeEnvironment]],
    ['Team databases', state.databases.filter(db => !db.shared).length],
    ['Shared databases', state.databases.filter(db => db.shared).length],
    ['Your active notebooks', state.notebooks.length],
  ]));
  $('#team-databases-description').textContent = `Available in ${envNames[state.activeEnvironment]}.`;
  // Each database is a tile: its name and where it comes from, opened in the catalog with one tap.
  const databaseRows = databaseGroups(state.databases, db => db, items => items.map(db => {
    const tile = action('', () => browse(db.id, []), 'tile'), icon = symbol('database'), text = element('span', undefined, 'tile-text');
    icon.className = 'tile-icon';
    text.append(element('span', db.name, 'tile-name'), element('span', db.shared ? `Shared by ${databaseOwner(db)} · read-only` : envNames[db.environment], 'tile-state'));
    tile.append(icon, text);
    return tile;
  }));
  $('#team-databases').replaceChildren(...databaseRows);
  if (!databaseRows.length) $('#team-databases').append(element('p', 'This team has no databases in this environment yet.', 'catalog-empty'));
}
function renderDatabases() {
  const team = state.teams.find(t => t.id === state.activeTeam);
  const canManage = ['admin', 'bucket-admin'].includes(team.role);
  const context = JSON.stringify([team.id, state.activeEnvironment, team.role]);
  if (databaseFormContext !== context || !canManage) { databaseFormContext = context; $('#database-form').replaceChildren(); }
  $('#new-database').hidden = !canManage;
  $('#database-permissions').textContent = canManage
    ? `Manage databases for ${team.name} in ${envNames[state.activeEnvironment]}.`
    : 'Only team administrators can create, rename, or delete databases.';
  const databaseRow = db => {
    const label = element('div');
    label.append(databaseLabel(db));
    if (db.description) label.append(element('small', db.description));
    const actions = element('div', undefined, 'database-actions');
    actions.append(action('Browse →', () => browse(db.id, []), 'text-button'));
    if (canManage && !db.shared) actions.append(action('Rename', () => databaseForm('rename', db), 'text-button'), action('Delete', () => databaseForm('delete', db), 'text-button danger'));
    return [label, databaseOwner(db), envNames[db.environment], actions];
  };
  const rows = state.databases.filter(db => !db.shared).map(databaseRow);
  if (canManage) (state.deletingDatabases || []).forEach(db => {
    const label = element('div');
    label.append(element('strong', db.name), element('small', 'Deletion incomplete'));
    rows.push([label, team.name, envNames[db.environment], action('Resume deletion', () => databaseForm('delete', db), 'text-button danger')]);
  });
  $('#managed-databases').replaceChildren(rows.length
    ? dataGrid(['Database', 'Owner team', 'Environment', 'Actions'], rows, 'Team databases')
    : element('p', 'This team has no databases in this environment yet.', 'catalog-empty'));
  const shared = state.databases.filter(db => db.shared);
  $('#received-databases-section').hidden = !shared.length;
  $('#received-databases').replaceChildren(...(shared.length ? [dataGrid(['Database', 'Owner team', 'Environment', 'Actions'], shared.map(databaseRow), 'Shared with your team')] : []));
}
$('#refresh-databases').addEventListener('click', event => busy(event.currentTarget, () => loadState()));
function databaseForm(kind, db = null) {
  const host = $('#database-form'), form = element('form', undefined, 'database-form');
  const title = kind === 'create' ? 'Create database' : kind === 'rename' ? `Rename ${db.name}` : `Delete ${db.name}`;
  const name = element('input'); name.maxLength = 48; name.required = true;
  const buttons = element('div', undefined, 'database-actions');
  const submit = element('button', kind === 'create' ? 'Create database' : kind === 'rename' ? 'Save name' : 'Delete database permanently', kind === 'delete' ? 'button danger primary' : 'button primary'); submit.type = 'submit';
  const cancel = element('button', 'Cancel', 'button ghost'); cancel.type = 'button'; cancel.addEventListener('click', () => host.replaceChildren());
  buttons.append(submit, cancel);
  form.append(element('h3', title));
  if (kind === 'delete') {
    form.append(element('p', 'This permanently deletes every namespace, table, view, stored file, the dedicated bucket, and all data shares. This also applies in Production. Saved team notebook files remain.', 'notice error database-warning'));
    form.append(element('p', `Type ${db.name} to confirm.`, 'hint'));
    form.append(field('Database name', name));
  } else {
    name.value = db?.name || ''; name.pattern = '[a-z][a-z0-9_\\-]{2,47}';
    form.append(field('Database name', name));
    form.append(element('p', 'Use 3–48 lowercase letters, digits, hyphens or underscores, starting with a letter.', 'hint'));
    if (kind === 'create') {
      const description = element('input'); description.maxLength = 280;
      form.append(field('Description (optional)', description));
      form.dataset.description = 'true';
    }
  }
  form.append(buttons);
  form.addEventListener('submit', event => {
    event.preventDefault();
    busy(submit, async () => {
      if (kind === 'delete' && name.value !== db.name) throw new Error('Type the database name exactly to confirm deletion.');
      if (kind === 'create') {
        const description = form.querySelectorAll('input')[1].value.trim();
        await api('/databases', 'POST', {name: name.value, description});
      } else if (kind === 'rename') await api(`/databases/${db.id}`, 'PATCH', {name: name.value});
      else {
        try { await api(`/databases/${db.id}`, 'DELETE', {confirm_name: name.value}); }
        catch (error) { await loadState(); throw error; }
      }
      host.replaceChildren();
      await loadState();
      notice(kind === 'create' ? 'Database created.' : kind === 'rename' ? 'Database renamed.' : 'Database and stored data deleted.');
    });
  });
  host.replaceChildren(form);
  name.focus();
}
$('#new-database').addEventListener('click', () => databaseForm('create'));
async function loadTeamMembers() {
  const host = $('#team-members'), context = teamMembersContext(), version = ++teamMembersVersion;
  if (host.dataset.context !== context) {
    host.replaceChildren(element('p', 'Loading team members…', 'catalog-empty'));
    host.dataset.context = context;
    delete host.dataset.members;
  }
  const current = () => state && context === teamMembersContext() && version === teamMembersVersion && workspacePage === 'team';
  try {
    const result = await api('/team');
    if (!current() || result.team !== state.activeTeam) return;
    renderTeamExtensions(result.extensions || []);
    const serialized = JSON.stringify(result.members);
    if (host.dataset.members === serialized) return;
    host.replaceChildren(result.members.length ? dataGrid(['Member', 'Team role'], result.members.map(member => [
      `${member.name}${member.id === state.user.id ? ' (you)' : ''}`, roleNames[member.role] || member.role,
    ]), 'Team members') : element('p', 'No team members to display.', 'catalog-empty'));
    host.dataset.members = serialized;
  } catch (error) {
    if (current()) { delete host.dataset.members; host.replaceChildren(element('p', error.message, 'catalog-empty')); }
  }
}
// Read-only: each extension enables itself per team environment in its own Settings › Environments.
function renderTeamExtensions(items) {
  $('#team-extensions').hidden = !items.length;
  if (!items.length) return $('#team-extensions-list').replaceChildren();
  const environments = state.environments || Object.keys(envNames);
  const grid = dataGrid(['Extension', ...environments.map(env => envNames[env] || env), ''], items.map(item => [
    item.title,
    ...environments.map(env => {
      const entry = item.environments.find(e => e.environment === env) || {enabled: false};
      const cell = element('span', entry.enabled ? 'On' : 'Off', `extension-state ${entry.enabled ? 'on' : 'off'}`);
      if (entry.enabled) cell.title = `Enabled by ${entry.enabledBy || 'a team administrator'}`;
      return cell;
    }),
    Object.assign(element('a', 'Settings ↗'), {href: item.url, target: '_blank', rel: 'noopener'}),
  ]), 'Extensions per environment');
  const active = environments.indexOf(state.activeEnvironment) + 1;
  if (active) grid.querySelectorAll('tr').forEach(row => row.children[active]?.classList.add('active-environment'));
  $('#team-extensions-list').replaceChildren(grid);
}
$('#refresh-team').addEventListener('click', event => busy(event.currentTarget, async () => { await loadState(); await loadTeamMembers(); }));
function clearBrowser() { clearNotice(); database = null; namespace = []; selectedObject = null; browseVersion++; $('#database-label').textContent = 'Catalog'; renderDatabaseContext($('#catalog-database-context'), null); $('#namespace-title').textContent = 'Select a database'; $('#breadcrumbs').replaceChildren(); $('#objects').replaceChildren(element('p', 'Select a database from the catalog.', 'empty')); }
async function loadState(background = false) {
  const previous = state, next = await api('/workspace');
  if (background && (pendingActions || state !== previous)) return;
  if (state && (state.activeTeam !== next.activeTeam || state.activeEnvironment !== next.activeEnvironment || (database && !next.databases.some(d => d.id === database)))) { resetEditor(); clearBrowser(); }
  if (activeNotebook && !next.notebooks.some(n => n.id === activeNotebook.id)) resetEditor();
  if (JSON.stringify(state) !== JSON.stringify(next)) { state = next; renderState(); }
}
async function browse(db, ns, background = false) {
  if (background) {
    const version = browseVersion, host = $('#objects'), current = host.firstChild;
    const query = new URLSearchParams({database: db}); ns.forEach(p => query.append('namespace', p));
    const [result, detail] = await Promise.all([api(`/contents?${query}`), api(`/details?${query}&kind=${ns.length ? 'namespace' : 'database'}`)]);
    if (version !== browseVersion || workspacePage !== 'catalog' || selectedObject || pendingActions || host.firstChild !== current || document.activeElement?.matches('input, select, textarea')) return;
    if (host.dataset.listing === JSON.stringify([detail, result])) return;
    const filter = host.querySelector('input')?.value || '';
    const open = [...host.querySelectorAll('details[open] summary')].map(n => n.textContent);
    renderListing(db, ns, detail, result);
    const input = host.querySelector('input'); input.value = filter; input.dispatchEvent(new Event('input'));
    host.querySelectorAll('details').forEach(n => { n.open = open.includes(n.querySelector('summary').textContent); });
    return;
  }
  showPage('catalog', false); clearNotice(); selectedObject = null; const version = ++browseVersion; database = db; namespace = [...ns]; saveRoute(); $('#browser').hidden = false; renderState();
  $('#database-label').textContent = state.databases.find(d => d.id === db)?.name || db; $('#namespace-title').textContent = ns.length ? ns.at(-1) : 'Namespaces';
  const crumbs = [[], ...ns.map((_, i) => ns.slice(0, i + 1))];
  $('#breadcrumbs').replaceChildren(...crumbs.flatMap((parts, i) => { const b = element('button', parts.at(-1) || state.databases.find(d => d.id === db)?.name || db, 'text-button'); b.addEventListener('click', () => browse(db, parts)); return i ? [element('span', '/'), b] : [b]; }));
  $('#objects').replaceChildren(element('p', 'Loading…', 'loading catalog-loading'));
  try {
    const query = new URLSearchParams({database: db}); ns.forEach(p => query.append('namespace', p));
    const [result, detail] = await Promise.all([api(`/contents?${query}`), api(`/details?${query}&kind=${ns.length ? 'namespace' : 'database'}`)]); if (version !== browseVersion) return;
    renderListing(db, ns, detail, result);
  } catch (error) { if (version === browseVersion) { $('#objects').replaceChildren(element('p', error.message, 'empty')); notice(error.message, true); } }
}
function renderListing(db, ns, detail, result) {
    const rows = [];
    function row(name, kind, iconName, actionLabel, action) { const r = element('div', undefined, 'object-row'); const label = element('div', undefined, 'object-label'); label.append(element('strong', name), element('small', kind)); const button = element('button', actionLabel, 'text-button'); button.addEventListener('click', () => busy(button, action)); r.append(symbol(iconName), label, button); rows.push(r); }
    result.namespaces.forEach(parts => row(parts.at(-1), 'Namespace', 'namespace', 'Open →', () => browse(db, parts)));
    result.tables.forEach(t => row(t.name, 'Iceberg table', 'table', 'Details →', () => inspectObject(db, ns, 'table', t.name)));
    result.views.forEach(v => row(v.name, 'Iceberg view', 'view', 'Details →', () => inspectObject(db, ns, 'view', v.name)));
    (result.semanticModels || []).forEach(m => row(m.name, 'Semantic model', 'semantic-model', 'Details →', () => inspectObject(db, ns, 'semantic-model', m.name)));
    renderCatalogListing(detail, result, rows);
    $('#objects').dataset.listing = JSON.stringify([detail, result]);
}
function showNotebook(notebook, targetUrl = notebook.url) { if (activeNotebook?.id !== notebook.id || activeNotebook?.selectedUrl !== targetUrl) { const frame = element('iframe'); frame.title = `marimo · ${notebook.database}`; frame.src = targetUrl; frame.allow = 'clipboard-read; clipboard-write'; frame.addEventListener('load', () => { if (frame.isConnected) hideNotebookLoader(); }, {once: true}); $('#frame-host').replaceChildren(frame, notebookLoader('Loading notebook')); } activeNotebook = {...notebook, selectedUrl: targetUrl}; renderNotebookPicker(notebook, targetUrl); renderNotebookContext(notebook); $('#editor-external').href = targetUrl; $('#browser').hidden = false; $('#editor').hidden = false; $('#notebook-empty').hidden = true; showPage('notebooks'); }
async function openNotebook(db) { const existing = state.notebooks.find(n => n.database === db); if (existing) { showNotebook(existing); notice('Your existing notebook for this database has resumed. Select the table you want to work with there.'); return; } notice('Opening your team’s shared workspace…'); const previous = activeNotebook; activeNotebook = null; $('#frame-host').replaceChildren(notebookLoader('Starting your session')); $('#notebook-file').replaceChildren(); renderNotebookContext({database: db, environment: state.activeEnvironment}); $('#editor').hidden = false; $('#notebook-empty').hidden = true; showPage('notebooks'); let notebook; try { notebook = await api('/notebooks', 'POST', {database: db, namespace: [], table: null}); } catch (error) { if (previous) showNotebook(previous, previous.selectedUrl); else resetEditor(); throw error; } await loadState(); showNotebook(notebook); notice('Marimo is ready. Saved files are shared with your team in this environment.'); }
$('#login').addEventListener('submit', e => { e.preventDefault(); const form = e.currentTarget; busy(form.querySelector('button'), async () => { const data = Object.fromEntries(new FormData(form)); await api('/session', 'POST', data); form.reset(); clearBrowser(); await loadState(); await restoreRoute(); }); });
$('#team').addEventListener('change', e => busy(e.currentTarget, async () => { try { const next = await api('/team', 'PATCH', {team: e.target.value}); resetEditor(); clearBrowser(); state = next; renderState(); saveRoute(); } catch (error) { $('#team').value = state.activeTeam; throw error; } }));
$('#environment').addEventListener('change', e => busy(e.currentTarget, async () => { try { const next = await api('/environment', 'PATCH', {environment: e.target.value}); resetEditor(); clearBrowser(); state = next; renderState(); saveRoute(); } catch (error) { $('#environment').value = state.activeEnvironment; throw error; } }));
$('#refresh').addEventListener('click', e => busy(e.currentTarget, async () => { await loadState(); if (selectedObject) await inspectObject(database, namespace, selectedObject.kind, selectedObject.name); else if (database) await browse(database, namespace); }));
$('#back').addEventListener('click', () => showPage('catalog'));
$('#close-notebook').addEventListener('click', e => busy(e.currentTarget, async () => { await api(`/notebooks/${activeNotebook.id}`, 'DELETE'); resetEditor(); await loadState(); notice('Notebook stopped. Your saved work is preserved.'); }));
(async () => { try { const session = await api('/session'); loginUrl = session.loginUrl; if (session.authenticated) { await loadState(); await restoreRoute(); } else loginScreen(); } catch (error) { loginScreen(); notice(error.message, true); } })();
async function refreshWorkspace() {
  if (!state || document.hidden || refreshingWorkspace || restoringRoute || pendingActions) return;
  refreshingWorkspace = true;
  try {
    await loadState(true);
    if ($('#notice').textContent.includes(serverDown)) clearNotice();
    if (!state || pendingActions || restoringRoute || document.activeElement?.matches('input, select, textarea')) return;
    if (workspacePage === 'team') await loadTeamMembers();
    else if (workspacePage === 'shares') await refreshTeamShares();
    else if (workspacePage === 'catalog' && database && !selectedObject) await browse(database, namespace, true);
  } catch (error) { notice(error.message, true); }
  finally { refreshingWorkspace = false; }
}
setInterval(refreshWorkspace, 30000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshWorkspace(); });
window.addEventListener('focus', refreshWorkspace);

// The notebook picker: the team's notebooks (newest first), the examples the team has not opened yet, and marimo's file browser.
let pickerVersion = 0;
async function renderNotebookPicker(notebook, targetUrl) {
  const picker = $('#notebook-file'), version = ++pickerVersion;
  const option = (text, value) => { const o = element('option', text); o.value = value; return o; };
  // At once: the open file, so the picker never shows something else; the list follows.
  picker.replaceChildren(option(fileLabel(notebook, targetUrl), targetUrl)); picker.value = targetUrl;
  let listing;
  try { listing = await api(`/notebooks/${notebook.id}/files`); } catch { return; }
  if (version !== pickerVersion || activeNotebook?.id !== notebook.id) return;
  const team = element('optgroup'); team.label = 'Team notebooks';
  team.append(...listing.notebooks.map(n => option(n.path, n.url)));
  const groups = [team];
  // An example the team opened before is its own file in examples/, which Team notebooks already lists.
  const copied = new Set(listing.notebooks.map(n => n.path)), unopened = listing.examples.filter(e => !copied.has(`examples/${e.id}`));
  if (unopened.length) {
    const examples = element('optgroup'); examples.label = 'Examples · opens a copy for your team';
    examples.append(...unopened.map(e => option(e.title, `example:${e.id}`)));
    groups.push(examples);
  }
  const other = element('optgroup'); other.label = 'Folder'; other.append(option('All files', listing.allFilesUrl));
  groups.push(other);
  picker.replaceChildren(...groups);
  if (![...picker.options].some(o => o.value === targetUrl)) team.prepend(option(fileLabel(notebook, targetUrl), targetUrl));
  picker.value = activeNotebook.selectedUrl;
}
function fileLabel(notebook, url) { return url === notebook.filesUrl ? 'All files' : url.split('?file=')[1] || 'Notebook'; }
$('#notebook-file').addEventListener('change', e => busy(e.target, async () => {
  const value = e.target.value;
  if (!value.startsWith('example:')) { showNotebook(activeNotebook, value); return; }
  notice('Copying the example into your team\'s folder…');
  const copy = await api(`/notebooks/${activeNotebook.id}/examples/${encodeURIComponent(value.slice(8))}`, 'POST');
  showNotebook(activeNotebook, copy.url);
  notice(`Opened ${copy.path}, your team's own copy.`);
}));
// New opens the name form under the bar; New again, Cancel or Escape closes it.
function closeNewNotebook() { $('#new-notebook-form').hidden = true; $('#new-notebook-form').reset(); $('#new-notebook').setAttribute('aria-expanded', 'false'); }
$('#new-notebook').addEventListener('click', () => {
  if (!$('#new-notebook-form').hidden) { closeNewNotebook(); return; }
  $('#new-notebook-form').hidden = false; $('#new-notebook').setAttribute('aria-expanded', 'true'); $('#new-notebook-name').focus();
});
$('#new-notebook-cancel').addEventListener('click', closeNewNotebook);
$('#new-notebook-form').addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); closeNewNotebook(); $('#new-notebook').focus(); } });
$('#new-notebook-form').addEventListener('submit', e => { e.preventDefault(); busy(e.submitter || $('#new-notebook-form button'), async () => {
  const created = await api(`/notebooks/${activeNotebook.id}/files`, 'POST', {name: $('#new-notebook-name').value});
  closeNewNotebook();
  showNotebook(activeNotebook, created.url);
  notice(`Created ${created.path} in your team's shared folder.`);
}); });

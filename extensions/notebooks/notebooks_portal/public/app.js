'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const make = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  };
  const LABELS = {development: 'Development', acceptance: 'Acceptance', production: 'Production'};

  const state = {
    whoami: null,
    team: null,
    environment: 'development',
    notebooks: [],
    activeId: null,
    activeUrl: null,
    files: null,
    busy: false,
  };

  function setNotice(text) { $('notice').textContent = text || ''; }
  function setAlert(text) { $('alert').textContent = text || ''; }

  async function api(method, path, body) {
    const init = {method, credentials: 'same-origin', headers: {'X-Requested-With': 'fetch'}};
    if (body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
    const response = await fetch('/api/v1' + path, init);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 401) showSignedOut();
      throw new Error(data.error || `Request failed (${response.status})`);
    }
    return data;
  }

  function showSignedOut() {
    $('loading').hidden = true;
    $('page').hidden = true;
    $('signin').hidden = false;
    $('settings-link').hidden = true;
    $('apps').hidden = true;
    if (window.IcebergAccount) IcebergAccount.mount($('account'));
  }

  function isEnabled(team, environment) {
    const entry = (state.whoami?.enabledEnvironments || []).find(e => e.team === team);
    return Boolean(entry && entry.environments.includes(environment));
  }

  function membershipFor(team) {
    return (state.whoami?.memberships || []).find(m => m.team === team);
  }

  function route() {
    const hash = (location.hash || '#/').slice(1);
    const [path, query = ''] = hash.split('?');
    const params = new URLSearchParams(query);
    return {path: path || '/', params};
  }

  function setCrumbs(items) {
    const nav = $('crumbs');
    nav.replaceChildren();
    items.forEach((item, index) => {
      if (index > 0) nav.append(make('span', 'muted', '/'));
      if (item.href) {
        const link = make('a', '', item.label);
        link.href = item.href;
        nav.append(link);
      } else {
        const span = make('span', '', item.label);
        span.setAttribute('aria-current', 'page');
        nav.append(span);
      }
    });
  }

  async function refreshWhoami() {
    state.whoami = await api('GET', '/whoami');
    const memberships = state.whoami.memberships || [];
    if (!state.team || !memberships.some(m => m.team === state.team)) {
      state.team = memberships[0]?.team || null;
    }
    const allReaders = memberships.length > 0 && memberships.every(m => m.role === 'reader');
    $('read-only').hidden = !allReaders;
  }

  async function refreshNotebooks() {
    const data = await api('GET', '/notebooks');
    state.notebooks = data.notebooks || [];
    if (state.activeId && !state.notebooks.some(n => n.id === state.activeId)) {
      state.activeId = null;
      state.activeUrl = null;
      state.files = null;
    }
    if (!state.activeId && state.notebooks.length) {
      const match = state.notebooks.find(n => n.team === state.team && n.environment === state.environment) || state.notebooks[0];
      state.activeId = match.id;
      state.activeUrl = match.url;
    }
    if (state.activeId) {
      await loadFiles(state.activeId).catch(() => { state.files = null; });
    }
  }

  async function loadFiles(id) {
    state.files = await api('GET', `/notebooks/${encodeURIComponent(id)}/files`);
  }

  async function openDatabase(databaseId) {
    if (state.busy) return;
    state.busy = true;
    setAlert('');
    setNotice('Starting isolated marimo notebook…');
    render();
    try {
      const nb = await api('POST', '/notebooks', {
        team: state.team,
        environment: state.environment,
        database: databaseId,
      });
      await refreshNotebooks();
      state.activeId = nb.id;
      state.activeUrl = nb.url;
      await loadFiles(nb.id).catch(() => { state.files = null; });
      setNotice('');
    } catch (error) {
      setNotice('');
      setAlert(error.message);
    } finally {
      state.busy = false;
      render();
    }
  }

  async function stopNotebook(id) {
    setAlert('');
    try {
      await api('DELETE', `/notebooks/${encodeURIComponent(id)}`);
      if (state.activeId === id) {
        state.activeId = null;
        state.activeUrl = null;
        state.files = null;
      }
      await refreshNotebooks();
    } catch (error) {
      setAlert(error.message);
    }
    render();
  }

  function openNewFileDialog(workspace) {
    const dialog = $('dialog');
    dialog.replaceChildren();
    const form = make('form', 'dialog-form');
    const title = make('h2', '', 'New notebook');
    title.id = 'dialog-title';
    const field = make('div', 'field');
    const label = make('label', '', 'Filename');
    label.htmlFor = 'new-nb-name';
    const input = make('input', 'input');
    input.id = 'new-nb-name';
    input.name = 'name';
    input.placeholder = 'analysis';
    input.required = true;
    input.pattern = '[a-z0-9][a-z0-9_-]{0,62}';
    const hint = make('p', 'small muted', 'Lowercase letters, digits, - and _. Saved in your team folder.');
    field.append(label, input, hint);
    const actions = make('div', 'dialog-actions');
    const cancel = make('button', 'button ghost', 'Cancel');
    cancel.type = 'button';
    cancel.addEventListener('click', () => dialog.close());
    const create = make('button', 'button primary', 'Create');
    create.type = 'submit';
    actions.append(cancel, create);
    form.append(title, field, actions);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      setAlert('');
      try {
        const created = await api('POST', `/notebooks/${encodeURIComponent(workspace.id)}/files`, {name: input.value});
        dialog.close();
        state.activeUrl = created.url;
        await loadFiles(workspace.id).catch(() => {});
        render();
      } catch (error) {
        setAlert(error.message);
      }
    });
    dialog.append(form);
    dialog.showModal();
    input.focus();
  }

  async function openExample(workspace, exampleId) {
    if (!exampleId) return;
    setAlert('');
    try {
      const copied = await api(
        'POST',
        `/notebooks/${encodeURIComponent(workspace.id)}/examples/${encodeURIComponent(exampleId)}`,
      );
      state.activeUrl = copied.url;
      await loadFiles(workspace.id).catch(() => {});
      render();
    } catch (error) {
      setAlert(error.message);
    }
  }

  function renderWorkbench(root) {
    setCrumbs([{label: 'Notebooks'}]);
    const memberships = state.whoami?.memberships || [];
    if (!memberships.length) {
      root.replaceChildren(make('p', '', 'You are not a member of a team yet. Ask an administrator to add you.'));
      return;
    }

    const bar = make('div', 'top-bar');
    bar.append(make('h1', '', 'Notebooks'));
    const filters = make('div', 'filters');

    const teamSelect = make('select', 'pill');
    teamSelect.setAttribute('aria-label', 'Team');
    for (const m of memberships) {
      const opt = make('option', '', m.teamName);
      opt.value = m.team;
      if (m.team === state.team) opt.selected = true;
      teamSelect.append(opt);
    }
    teamSelect.addEventListener('change', () => {
      state.team = teamSelect.value;
      render();
    });

    const envSelect = make('select', 'pill');
    envSelect.setAttribute('aria-label', 'Environment');
    for (const env of ['development', 'acceptance', 'production']) {
      const opt = make('option', '', LABELS[env]);
      opt.value = env;
      if (env === state.environment) opt.selected = true;
      envSelect.append(opt);
    }
    envSelect.addEventListener('change', () => {
      state.environment = envSelect.value;
      render();
    });

    filters.append(teamSelect, envSelect);
    bar.append(filters);

    const frag = document.createDocumentFragment();
    frag.append(bar);

    const membership = membershipFor(state.team);
    const enabled = isEnabled(state.team, state.environment);
    if (membership && !enabled) {
      frag.append(IcebergSettings.notice(membership, state.environment));
    }

    const layout = make('div', 'nb-layout');
    const sidebar = make('aside', 'nb-sidebar');

    // Active notebooks
    const activeSec = make('section', 'nb-section');
    activeSec.append(make('h2', '', 'Active sessions'));
    const activeList = make('div', 'nb-list');
    if (!state.notebooks.length) {
      activeList.append(make('p', 'small muted', 'No running notebooks yet.'));
    } else {
      for (const nb of state.notebooks) {
        const row = make('div', 'nb-item' + (nb.id === state.activeId ? ' active' : ''));
        const meta = make('div', 'nb-item-meta');
        meta.append(
          make('span', 'nb-item-title', nb.databaseName),
          make('span', 'nb-item-sub', `${nb.teamName} · ${LABELS[nb.environment]} · ${nb.access}`),
        );
        const actions = make('div', 'nb-item-actions');
        const view = make('button', 'button ghost', nb.id === state.activeId ? 'Open' : 'View');
        view.type = 'button';
        view.addEventListener('click', async () => {
          state.activeId = nb.id;
          state.activeUrl = nb.url;
          await loadFiles(nb.id).catch(() => { state.files = null; });
          render();
        });
        const stop = make('button', 'button danger', 'Stop');
        stop.type = 'button';
        stop.addEventListener('click', () => stopNotebook(nb.id));
        actions.append(view, stop);
        row.append(meta, actions);
        activeList.append(row);
      }
    }
    activeSec.append(activeList);

    // Databases in selected team + environment
    const dbSec = make('section', 'nb-section');
    dbSec.append(make('h2', '', 'Open a database'));
    const dbList = make('div', 'nb-list');
    const owned = (state.whoami.databases || []).filter(
      d => d.team === state.team && d.environment === state.environment && d.status === 'ready',
    );
    const shared = (state.whoami.sharedDatabases || []).filter(
      d => d.environment === state.environment && (d.recipientTeams || [d.sharedWithTeam]).includes(state.team),
    );
    if (!owned.length && !shared.length) {
      dbList.append(make('p', 'small muted', 'No databases in this team and environment yet.'));
    }
    for (const db of owned) {
      const row = make('div', 'nb-item');
      const meta = make('div', 'nb-item-meta');
      meta.append(make('span', 'nb-item-title', db.name), make('span', 'nb-item-sub', 'Team database'));
      const open = make('button', 'button', 'Launch');
      open.type = 'button';
      open.disabled = !enabled || state.busy;
      open.addEventListener('click', () => openDatabase(db.id));
      row.append(meta, open);
      dbList.append(row);
    }
    for (const db of shared) {
      const row = make('div', 'nb-item');
      const meta = make('div', 'nb-item-meta');
      meta.append(
        make('span', 'nb-item-title', db.name),
        make('span', 'nb-item-sub', `Shared by ${db.ownerTeamName || 'another team'} · read-only`),
      );
      const open = make('button', 'button', 'Launch');
      open.type = 'button';
      open.disabled = !enabled || state.busy;
      open.addEventListener('click', () => openDatabase(db.id));
      row.append(meta, open);
      dbList.append(row);
    }
    dbSec.append(dbList);

    sidebar.append(activeSec, dbSec);

    // Main stage
    const stage = make('section', 'nb-stage');
    const active = state.notebooks.find(n => n.id === state.activeId);
    if (!active) {
      const empty = make('div', 'nb-empty');
      empty.append(
        make('h2', '', 'Launch an isolated marimo notebook'),
        make('p', '', 'Pick any owned or shared database on the left to start a dedicated marimo container. ' +
          'The notebook signs in as you with a short-lived catalog token scoped to that team and environment.'),
      );
      stage.append(empty);
    } else {
      const toolbar = make('div', 'nb-toolbar');
      const left = make('div', 'nb-toolbar-left');
      left.append(
        make('strong', '', active.databaseName),
        make('span', `chip ${active.access}`, active.access === 'write' ? 'Read & write' : 'Read-only'),
      );
      if (state.files && state.files.notebooks) {
        const fileSelect = make('select', 'pill');
        fileSelect.setAttribute('aria-label', 'Notebook file');
        for (const f of state.files.notebooks) {
          const opt = make('option', '', f.path);
          opt.value = f.url;
          if (state.activeUrl === f.url) opt.selected = true;
          fileSelect.append(opt);
        }
        fileSelect.addEventListener('change', () => {
          state.activeUrl = fileSelect.value;
          render();
        });
        left.append(fileSelect);
      }

      const right = make('div', 'nb-toolbar-right');
      const newBtn = make('button', 'button', 'New');
      newBtn.type = 'button';
      newBtn.addEventListener('click', () => openNewFileDialog(active));
      right.append(newBtn);

      const exList = (state.files && state.files.examples) || state.whoami.examples || [];
      if (exList.length) {
        const exSelect = make('select', 'pill');
        exSelect.setAttribute('aria-label', 'Open example notebook');
        exSelect.append(make('option', '', 'Examples…'));
        for (const ex of exList) {
          const opt = make('option', '', ex.title);
          opt.value = ex.id;
          exSelect.append(opt);
        }
        exSelect.addEventListener('change', () => {
          const id = exSelect.value;
          exSelect.selectedIndex = 0;
          openExample(active, id);
        });
        right.append(exSelect);
      }

      const allFiles = make('button', 'button ghost', 'All files');
      allFiles.type = 'button';
      allFiles.addEventListener('click', () => {
        state.activeUrl = active.filesUrl;
        render();
      });

      const tabLink = make('a', 'button ghost', 'New tab ↗');
      tabLink.href = state.activeUrl || active.url;
      tabLink.target = '_blank';
      tabLink.rel = 'noopener';

      const stopBtn = make('button', 'button danger', 'Stop');
      stopBtn.type = 'button';
      stopBtn.addEventListener('click', () => stopNotebook(active.id));

      right.append(allFiles, tabLink, stopBtn);
      toolbar.append(left, right);

      const frame = make('iframe', 'nb-frame');
      frame.title = `marimo notebook for ${active.databaseName}`;
      frame.src = state.activeUrl || active.url;
      stage.append(toolbar, frame);
    }

    layout.append(sidebar, stage);
    frag.append(layout);
    root.replaceChildren(frag);
  }

  function render() {
    if (!state.whoami) return;
    const {path, params} = route();
    const content = $('content');
    if (path === '/settings' || path.startsWith('/settings/')) {
      setCrumbs([{label: 'Notebooks', href: '#/'}, {label: 'Settings'}]);
      const section = path.split('/')[2] || 'environments';
      IcebergSettings.mount(content, state.whoami.memberships || [], {team: params.get('team'), section});
      return;
    }
    renderWorkbench(content);
  }

  async function boot() {
    try {
      const session = await fetch('/api/session', {credentials: 'same-origin'}).then(r => r.json());
      if (!session.authenticated) {
        showSignedOut();
        return;
      }
      await refreshWhoami();
      IcebergSettings.configure({
        title: 'Notebooks',
        request: (method, path) => api(method, path),
        enables: 'Team members can launch isolated marimo notebooks that sign in as themselves with a short-lived catalog token scoped to this team and environment.',
        disables: 'Running marimo notebooks in this environment are stopped and no new sessions can start.',
        onChange: async () => {
          await refreshWhoami();
          await refreshNotebooks();
          render();
        },
      });
      IcebergSettings.link($('settings-link'));
      if (window.IcebergApps) {
        IcebergApps.mount($('apps'), {
          workspace: state.whoami.platform.userPortalPages || [],
          extensions: state.whoami.platform.extensions || [],
          current: 'notebooks',
        });
      }
      if (window.IcebergAccount) {
        IcebergAccount.mount($('account'), {
          name: state.whoami.user.name,
          details: IcebergAccount.teams(state.whoami.memberships || []),
          guide: state.whoami.platform.userPortalUrl ? `${state.whoami.platform.userPortalUrl}/#guide` : undefined,
          signOut: async () => {
            const res = await fetch('/auth/logout', {
              method: 'POST',
              credentials: 'same-origin',
              headers: {'Content-Type': 'application/json', 'X-Requested-With': 'fetch'},
              body: '{}',
            }).then(r => r.json());
            location.href = res.logoutUrl || '/';
          },
        });
      }
      await refreshNotebooks();
      $('loading').hidden = true;
      $('signin').hidden = true;
      $('page').hidden = false;
      render();
      window.addEventListener('hashchange', render);
    } catch (error) {
      $('loading').hidden = true;
      showSignedOut();
      setAlert(error.message);
    }
  }

  if (typeof document !== 'undefined') boot();
})();

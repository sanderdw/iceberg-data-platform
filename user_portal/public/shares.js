/* Data shares: team administrators hand selected tables, views and semantic models to teams and external parties. */
const KIND_LABELS = {table: 'Iceberg table', view: 'Iceberg view', 'semantic-model': 'Semantic model'};
const VIEW_WARNING = 'A view shares only its definition. The recipient’s engine reads the underlying tables with their access, so add every table the view reads. The recipient can then read those tables in full; a view is not a row or column filter.';
const objectKey = o => JSON.stringify([o.kind, o.namespace, o.name]);
// A semantic model describes tables; the recipient reads them with the same credential, so sharing it needs them too.
// Each share form keeps its own cache, so a model replaced since the last form is read again.
function modelTables(modelTableCache, db, model) {
  const key = db.id + objectKey(model);
  if (!modelTableCache.has(key)) {
    const query = new URLSearchParams({database: db.id, kind: 'semantic-model', name: model.name}); model.namespace.forEach(part => query.append('namespace', part));
    modelTableCache.set(key, api(`/details?${query}`).then(detail => {
      const seen = new Map();
      (detail.model?.datasets || []).forEach(d => { if (d.table) { const t = {kind: 'table', namespace: d.table.namespace, name: d.table.name}; seen.set(objectKey(t), t); } });
      return [...seen.values()];
    }).catch(error => { modelTableCache.delete(key); throw error; }));
  }
  return modelTableCache.get(key);
}
const objectPath = o => [...o.namespace, o.name].join('.');
function canShare() { return ['admin', 'bucket-admin'].includes(state?.activeRole); }
// A share can be listed only when a data catalog extension publishes listings.
function canList() { return (state?.extensions || []).some(e => e.listing); }
const LISTING_HINT = 'Publishes names, schemas, descriptions and semantic model metrics to the data catalog, so others can find this data product and ask for access. A listing grants no access.';
function field(label, input) { const wrap = element('label', label, 'field'); wrap.append(input); return wrap; }
function textInput(value, maxLength, required = false) { const input = element('input'); input.value = value || ''; input.maxLength = maxLength; input.required = required; return input; }
function copyButton(label, text, done, className = 'button') { return action(label, async () => { await navigator.clipboard.writeText(text); notice(done); }, className); }

function renderTeamShares() {
  $('#share-permissions').hidden = canShare();
  const root = $('#team-shares');
  if (root.childElementCount) return;
  const received = element('section', undefined, 'database-shares'); root.append(received);
  loadReceivedShares(received);
  if (!state.databases.length) root.append(element('p', 'This team has no databases in this environment yet.', 'catalog-empty'));
  state.databases.filter(db => !db.shared).forEach(db => {
    const section = element('section', undefined, 'database-shares'), host = element('div', undefined, 'shares');
    section.append(element('h3', db.name), host); root.append(section);
    loadShares(host, db);
  });
}
document.querySelector('#refresh-shares').addEventListener('click', event => busy(event.currentTarget, async () => {
  await loadState(); $('#team-shares').replaceChildren(); renderTeamShares();
}));

async function loadReceivedShares(host) {
  try {
    const shares = await api('/received-shares');
    if (!host.isConnected) return;
    host.replaceChildren(element('h3', 'Shared with this team'), element('p', 'These databases are available in Catalog and Notebooks. Shared objects are read-only.', 'hint'));
    host.append(shares.length ? dataGrid(['Share / database', 'Owner team', 'Catalog ID', 'Shared objects', 'Expires'], shares.map(s => [s.name + ' / ' + s.databaseName, s.ownerTeamName || s.ownerTeam, s.database, s.objects.map(o => objectPath(o) + (o.granted ? '' : ' (unavailable)')).join(', '), s.expiresAt || 'Never']), 'Received data shares') : element('p', 'No data shares received in this environment.', 'catalog-empty'));
  } catch (error) { host.replaceChildren(element('p', error.message, 'catalog-empty')); }
}

async function refreshTeamShares() {
  const received = $('#team-shares').firstElementChild;
  if (received?.tagName === 'SECTION') await loadReceivedShares(received);
  await Promise.all(state.databases.filter(db => !db.shared).map(db => {
    const host = [...$('#team-shares').querySelectorAll('.shares')].find(h => h.dataset.database === db.id);
    if (host && !host.querySelector('.share-form, .share-issued, .share-confirmation')) return loadShares(host, db, true);
  }));
}
async function loadShares(host, db, background = false) {
  host.dataset.database = db.id;
  if (!background) host.replaceChildren(element('p', 'Loading data shares…', 'catalog-empty'));
  const current = host.firstChild;
  try {
    const result = await api(`/shares?database=${encodeURIComponent(db.id)}`);
    if (!host.isConnected || host.firstChild !== current) return;
    if (background && (pendingActions || host.querySelector('.share-form, .share-issued, .share-confirmation') || host.dataset.shares === JSON.stringify(result))) return;
    renderShares(host, db, result);
  } catch (error) { if (!background) host.replaceChildren(element('p', error.message, 'catalog-empty')); }
}

function renderShares(host, db, result) {
  const intro = element('p', `Share selected tables, views and semantic models with another team, externally${canList() ? ', in the data catalog' : ''}, or a combination. Team members use their own accounts; external recipients receive a separate credential.${canList() ? ' A listing shows only metadata.' : ''}`, 'hint');
  const create = action('New data share', async () => shareForm(host, db), 'button primary');
  create.disabled = !canShare() || result.shares.length >= result.limits.shares;
  if (canShare() && create.disabled) create.title = 'This database has reached its data share limit.';
  const rows = result.shares.map(share => {
    const missing = share.objects.filter(o => !o.granted), extra = share.extraGrants || [];
    const objects = element('div');
    // The first two names as tags; the rest as a count, with their names in its tooltip.
    const tags = element('div', undefined, 'share-tags'), paths = share.objects.map(objectPath);
    tags.append(...paths.slice(0, 2).map(path => { const tag = element('span', path, 'tag share-tag'); tag.title = path; return tag; }));
    if (paths.length > 2) { const more = element('span', `+${paths.length - 2} more`, 'share-more'); more.title = paths.slice(2).join(', '); tags.append(more); }
    objects.append(tags);
    if (missing.length) objects.append(element('small', `Not granted (dropped or recreated): ${missing.map(objectPath).join(', ')}. Edit and save to grant again.`, 'share-drift'));
    if (extra.length) objects.append(element('small', `Still granted under a new name: ${extra.map(objectPath).join(', ')}. Edit and save to remove.`, 'share-drift'));
    const actions = element('div', undefined, 'share-actions');
    if (share.status === 'revoking') actions.append(element('span', 'Revoking…', 'hint'));
    else actions.append(action('Edit', async () => shareForm(host, db, share), 'text-button'), ...(share.external !== false ? [action('New secret', async () => issued(host, db, await api(`/shares/${share.id}/rotate`, 'POST'), 'The previous secret no longer works.'), 'text-button')] : []), revokeButton(host, db, share));
    const name = element('div'); name.append(element('strong', share.name), element('small', [share.recipientTeam ? `Team: ${share.recipientTeamName || share.recipientTeam}` : '', share.external !== false ? `External: ${share.recipient || '—'}` : '', share.listed ? 'Listed' : ''].filter(Boolean).join(' · ')));
    return [name, objects, share.expiresAt ? `${share.expiresAt.slice(0, 10)} · end of day UTC` : 'Never', `${share.createdBy || '—'} · ${timestamp(share.createdAt)}`, actions];
  });
  const list = rows.length ? dataGrid(['Share / recipient', 'Shared objects', 'Expires', 'Created', ''], rows, 'Data shares') : element('p', 'Nothing in this database is shared.', 'catalog-empty');
  host.replaceChildren(intro, create, list);
  host.dataset.shares = JSON.stringify(result);
  if (!canShare()) host.querySelectorAll('button').forEach(button => {
    button.disabled = true;
    button.title = 'Only team administrators can manage data shares.';
    button.setAttribute('aria-describedby', 'share-permissions');
  });
}

function revokeButton(host, db, share) {
  const wrap = element('span', undefined, 'share-actions'), start = element('button', 'Revoke', 'text-button danger'); start.type = 'button';
  start.addEventListener('click', () => {
    wrap.classList.add('share-confirmation');
    const cancel = element('button', 'Cancel', 'button ghost small'); cancel.type = 'button'; cancel.addEventListener('click', () => { wrap.classList.remove('share-confirmation'); wrap.replaceChildren(start); });
    wrap.replaceChildren(cancel, action(`Revoke ${share.name} now`, async () => { await api(`/shares/${share.id}`, 'DELETE'); notice('Share revoked. Recipients no longer have access through this share.'); await loadShares(host, db); }, 'button danger primary small'));
  });
  wrap.append(start); return wrap;
}

function objectPicker(db, selected, onChange) {
  const tree = element('div', undefined, 'share-tree');
  function choice(o) {
    const label = element('label', undefined, 'share-object'), box = element('input'); box.type = 'checkbox'; box.checked = selected.has(objectKey(o)); box.dataset.objectKey = objectKey(o);
    box.addEventListener('change', () => { if (box.checked) selected.set(objectKey(o), o); else selected.delete(objectKey(o)); onChange(box.checked ? o : null); });
    label.append(box, symbol(o.kind), element('span', o.name), element('small', KIND_LABELS[o.kind])); return label;
  }
  async function fill(host, ns) {
    host.replaceChildren(element('p', 'Loading…', 'hint'));
    try {
      const query = new URLSearchParams({database: db.id}); ns.forEach(part => query.append('namespace', part));
      const contents = await api(`/contents?${query}`), nodes = [];
      contents.namespaces.forEach(parts => { const branch = element('details'), body = element('div'); branch.append(element('summary', parts.at(-1)), body); branch.addEventListener('toggle', () => { if (branch.open && !body.childElementCount) fill(body, parts); }); nodes.push(branch); });
      contents.tables.forEach(t => nodes.push(choice({kind: 'table', namespace: ns, name: t.name})));
      contents.views.forEach(v => nodes.push(choice({kind: 'view', namespace: ns, name: v.name})));
      (contents.semanticModels || []).forEach(m => nodes.push(choice({kind: 'semantic-model', namespace: ns, name: m.name})));
      host.replaceChildren(...(nodes.length ? nodes : [element('p', 'Empty.', 'hint')]));
    } catch (error) { host.replaceChildren(element('p', error.message, 'hint')); }
  }
  fill(tree, []);
  return tree;
}

async function shareForm(host, db, share) {
  const teams = await api('/share-teams');
  if (!host.isConnected) return;
  const form = element('form', undefined, 'share-form'), selected = new Map((share?.objects || []).map(o => [objectKey(o), {kind: o.kind, namespace: o.namespace, name: o.name}]));
  const maxObjects = JSON.parse(host.dataset.shares).limits.objects;
  const name = textInput(share?.name, 48, true); name.pattern = '[a-z][a-z0-9_\\-]{2,47}'; name.disabled = Boolean(share); name.title = 'Use 3–48 lowercase letters, digits, hyphens or underscores, starting with a letter.';
  const nameField = field('Share name', name), nameHelp = element('small', name.title, 'hint');
  nameHelp.id = `share-name-help-${db.id}`; name.setAttribute('aria-describedby', nameHelp.id); nameField.append(nameHelp);
  const recipient = textInput(share?.recipient, 120), description = textInput(share?.description, 280);
  const audience = element('fieldset'); audience.append(element('legend', 'Share with'));
  const internal = element('input'); internal.type = 'checkbox'; internal.checked = Boolean(share?.recipientTeam); internal.disabled = Boolean(share);
  const external = element('input'); external.type = 'checkbox'; external.checked = share?.external !== false; external.disabled = Boolean(share);
  const team = element('select'); team.setAttribute('aria-label', 'Recipient team'); team.append(new Option('Choose a team', ''));
  teams.forEach(t => team.append(new Option(t.name, t.id)));
  team.value = share?.recipientTeam || ''; team.disabled = Boolean(share);
  const listed = element('input'); listed.type = 'checkbox'; listed.checked = Boolean(share?.listed);
  const contact = textInput(share?.contact, 200);
  const internalField = field('Another team', internal), externalField = field('Externally', external), listedField = field('Listed in the data catalog', listed);
  internalField.className = externalField.className = listedField.className = 'share-object';
  const teamField = field('Recipient team', team), contactField = field('Contact for access requests', contact);
  contactField.append(element('small', LISTING_HINT, 'hint'));
  audience.append(internalField, teamField, externalField);
  // A listing grants nothing, so it can be switched on an existing share; the other destinations cannot.
  if (canList() || share?.listed) audience.append(listedField, contactField);
  if (share) audience.append(element('p', 'To change the team or external destination, revoke this share and create a new one.', 'hint'));
  function audienceChanged() {
    teamField.hidden = !internal.checked; team.required = internal.checked;
    contactField.hidden = !listed.checked;
    recipient.disabled = !external.checked;
    if (!share) save.textContent = external.checked ? 'Create share and show credential' : 'Create share';
  }
  [internal, external, listed].forEach(box => box.addEventListener('change', audienceChanged));
  const expiry = element('input'); expiry.type = 'date'; expiry.value = share?.expiresAt ? share.expiresAt.slice(0, 10) : '';
  expiry.min = new Date().toISOString().slice(0, 10);
  const chosen = element('div', undefined, 'share-selection'), warning = element('p', VIEW_WARNING, 'notice share-warning'); warning.setAttribute('role', 'note');
  const modelWarning = element('p', '', 'notice error share-model-warning'); modelWarning.setAttribute('role', 'note'); modelWarning.hidden = true;
  const checkbox = o => [...form.querySelectorAll('input[type=checkbox]')].find(b => b.dataset.objectKey === objectKey(o));
  // Selecting a model selects the tables it reads; removing one of them later shows what the recipient would miss.
  // Submitting waits for pending selections, so a quick submit still sends the model's tables.
  const modelTableCache = new Map(), pendingModels = new Set();
  function added(o) {
    if (o?.kind !== 'semantic-model') return;
    const pending = addModelTables(o).finally(() => pendingModels.delete(pending));
    pendingModels.add(pending);
  }
  async function addModelTables(o) {
    try {
      const tables = await modelTables(modelTableCache, db, o);
      if (!selected.has(objectKey(o))) return;
      const missing = tables.filter(t => !selected.has(objectKey(t)));
      missing.forEach(t => { selected.set(objectKey(t), t); const box = checkbox(t); if (box) box.checked = true; });
      if (missing.length) notice(`Added ${missing.length} ${missing.length === 1 ? 'table' : 'tables'} that ${o.name} reads.`);
    } catch (error) { notice(`The tables of ${o.name} could not be read: ${error.message}`, true); }
    refresh();
  }
  let modelCheck = 0;
  async function checkModels(objects) {
    const version = ++modelCheck, models = objects.filter(o => o.kind === 'semantic-model');
    const missing = [];
    for (const model of models) {
      try { (await modelTables(modelTableCache, db, model)).filter(t => !selected.has(objectKey(t))).forEach(t => missing.push(`${model.name} reads ${objectPath(t)}`)); } catch {}
    }
    if (version !== modelCheck) return;
    modelWarning.textContent = `The recipient cannot query a semantic model without its tables. Not selected: ${missing.join('; ')}.`;
    modelWarning.hidden = !missing.length;
  }
  const save = element('button', share ? 'Save share' : 'Create share and show credential', 'button primary'); save.type = 'submit';
  function refresh() {
    const objects = [...selected.values()].sort((a, b) => objectPath(a).localeCompare(objectPath(b)));
    const count = element('div', 'Selected ', 'eyebrow'); count.append(element('span', String(objects.length), 'count'));
    chosen.replaceChildren(count, ...objects.map(o => {
      const row = element('div', undefined, 'share-object'), remove = element('button', 'Remove', 'text-button'); remove.type = 'button';
      remove.addEventListener('click', () => { selected.delete(objectKey(o)); const box = checkbox(o); if (box) box.checked = false; refresh(); });
      row.append(symbol(o.kind), element('span', objectPath(o)), remove); return row;
    }));
    warning.hidden = !objects.some(o => o.kind === 'view');
    checkModels(objects);
  }
  const picker = element('fieldset'); picker.append(element('legend', 'Tables, views and semantic models'), element('p', `Select up to ${maxObjects} objects, including at least one table. The recipient can read exactly these objects and cannot list anything else. Selecting a semantic model also selects the tables it reads.`, 'hint'), objectPicker(db, selected, o => { refresh(); added(o); }), chosen, warning, modelWarning);
  const cancel = element('button', 'Cancel', 'button ghost'); cancel.type = 'button'; cancel.addEventListener('click', () => loadShares(host, db));
  const buttons = element('div', undefined, 'share-actions'); buttons.append(save, cancel);
  const problem = formError();
  form.append(element('h3', share ? `Edit ${share.name}` : 'New data share'), nameField, audience, field('Recipient', recipient), field('Description', description), field('Expires at the end of this UTC day (optional)', expiry), picker, problem, buttons);
  form.addEventListener('submit', event => {
    event.preventDefault();
    busy(save, async () => {
      problem.textContent = '';
      while (pendingModels.size) await Promise.all(pendingModels);
      const objects = [...selected.values()];
      if (!objects.length) throw new Error('Select at least one table.');
      if (objects.length > maxObjects) throw new Error(`Select no more than ${maxObjects} ${maxObjects === 1 ? "object" : "objects"}.`);
      if (!objects.some(o => o.kind === 'table')) throw new Error('Select the tables that the shared views and semantic models read.');
      const body = {recipient: recipient.value.trim(), description: description.value.trim(), objects, expiresAt: expiry.value ? `${expiry.value}T23:59:59Z` : null};
      if (canList()) Object.assign(body, {listed: listed.checked, contact: contact.value.trim()});
      // Without a data catalog extension a listed share can still be edited and unlisted, never listed again.
      else if (share?.listed) Object.assign(body, {contact: contact.value.trim()}, listed.checked ? {} : {listed: false});
      // The API checks the models again; its warnings name tables the recipient would still miss.
      const warned = result => result.warnings?.length ? ` ${result.warnings.join(' ')}` : '';
      if (share) { const result = await api(`/shares/${share.id}`, 'PATCH', body); notice(`Share saved.${warned(result)}`); await loadShares(host, db); }
      else {
        if (!internal.checked && !external.checked && !listed.checked) throw new Error(canList() ? 'Choose another team, external sharing, a data catalog listing, or a combination.' : 'Choose another team, external sharing, or both.');
        const result = await api('/shares', 'POST', {...body, database: db.id, name: name.value, external: external.checked, recipientTeam: internal.checked ? team.value : null});
        if (result.credentials) { issued(host, db, result, 'Share created.'); if (warned(result)) notice(`Share created.${warned(result)}`); }
        else { notice(`Share created. ${internal.checked ? 'Recipient team members can read the selected objects with their own accounts.' : 'The data catalog shows its metadata within a few minutes.'}${warned(result)}`); await loadShares(host, db); }
      }
    }, error => showFormError(problem, error));
  });
  audienceChanged(); refresh(); host.replaceChildren(form); name.disabled ? recipient.focus() : name.focus();
}

function duckdbSnippet(share, credentials, connection) {
  const table = share.objects.find(o => o.kind === 'table');
  // Escape SQL values first, then the surrounding Python multiline string.
  const literal = value => ("'" + value.replaceAll("'", "''") + "'").replaceAll('\\', '\\\\').replaceAll('"', '\\"');
  const identifier = value => '"' + value.replaceAll('"', '""') + '"';
  // DuckDB represents nested Iceberg namespaces as one dotted schema name.
  const reference = ['shared', table.namespace.join('.'), table.name].map(identifier).join('.');
  const sharedObjects = share.objects.map(o => `# ${({table: 'Table', view: 'View', 'semantic-model': 'Semantic model'})[o.kind]}: ${JSON.stringify(objectPath(o))}${o.kind === 'semantic-model' ? ' (Polaris REST, see the portal)' : ''}`).join('\n');
  return `# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "duckdb",
# ]
# ///
"""Read the shared Iceberg table natively with DuckDB and print its contents.

Run with: uv run read_share_duckdb.py
"""

# Shared objects (full Iceberg names):
${sharedObjects}
# The example below queries the first shared table.

import duckdb


def main() -> None:
    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs;")
    con.execute("INSTALL iceberg; LOAD iceberg;")

    con.execute(
        """
        CREATE SECRET shared_secret (
            TYPE ICEBERG,
            CLIENT_ID ${literal(credentials.clientId)},
            CLIENT_SECRET ${literal(credentials.clientSecret)},
            OAUTH2_SERVER_URI ${literal(connection.oauth2ServerUri)},
            OAUTH2_SCOPE ${literal(connection.scope)}
        );
        """
    )
    con.execute(
        """
        ATTACH ${literal(connection.warehouse)} AS shared (
            TYPE ICEBERG,
            ENDPOINT ${literal(connection.uri)},
            SECRET shared_secret,
            ACCESS_DELEGATION_MODE 'vended_credentials'
        );
        """
    )

    con.sql(${JSON.stringify(`SELECT * FROM ${reference}`)}).show()


if __name__ == "__main__":
    main()
`;
}

function issued(host, db, result, message) {
  // The secret lives in this panel only. Closing it discards the last copy the portal ever had.
  const {share, credentials, connection} = result, panel = element('section', undefined, 'share-issued'), snippet = duckdbSnippet(share, credentials, connection);
  panel.append(element('h3', `Credential for ${share.name}`), element('p', 'This secret is shown once. Send it to the recipient over a secure channel; replace it with “New secret” if it is lost or leaked.', 'notice error share-warning'));
  panel.append(facts([['Client ID', credentials.clientId], ['Client secret', credentials.clientSecret], ['Catalog URI', connection.uri], ['Catalog / warehouse', connection.warehouse], ['Token endpoint', connection.oauth2ServerUri], ['Scope', connection.scope], ['Storage endpoint', connection.s3Endpoint]]));
  panel.append(element('h3', 'Shared names'), element('p', 'The credential cannot list namespaces, tables or semantic models. The recipient loads these names directly; a semantic model with a GET on its address, using a token from the token endpoint.', 'hint'), dataGrid(['Kind', 'Identifier', 'Address'], connection.identifiers.map(i => [KIND_LABELS[i.kind] || i.kind, i.identifier, i.url || '']), 'Shared identifiers'));
  const done = action('Done, I stored the secret', async () => loadShares(host, db), 'button primary');
  const buttons = element('div', undefined, 'share-actions'); buttons.append(copyButton('Copy credential', connection.credential, 'Credential copied.'), copyButton('Copy DuckDB snippet', snippet, 'Snippet copied.'), done);
  panel.append(buttons); host.replaceChildren(panel); notice(message);
}

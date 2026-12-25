/* Catalog inspection shares the portal's authenticated API and workspace context. */
let selectedObject = null;

function displayValue(value) {
  if (value === null || value === undefined) return '—';
  return typeof value === 'object' ? JSON.stringify(value) : String(value);
}
// A count with thousands separators; what is not a count stays as it is.
function recordCount(value) { return /^\d+$/.test(String(value ?? '')) ? BigInt(value).toLocaleString('en-US') : value; }
function timestamp(value) { return value ? new Date(value).toLocaleString() : '—'; }
// A byte count in binary units, such as 46.1 MiB; the exact count is the tooltip.
function byteSize(value) {
  if (!/^\d+$/.test(String(value ?? ''))) return displayValue(value);
  let amount = Number(value), unit = 0;
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
  while (amount >= 1024 && unit < units.length - 1) { amount /= 1024; unit++; }
  const size = element('span', `${unit ? amount.toFixed(1) : amount} ${units[unit]}`);
  size.title = `${BigInt(value).toLocaleString('en-US')} bytes`;
  return size;
}
function dataGrid(headers, rows, caption) {
  if (!rows.length) return element('p', 'No entries available.', 'catalog-empty');
  const wrap = element('div', undefined, 'data-grid');
  wrap.tabIndex = 0; wrap.setAttribute('role', 'region'); wrap.setAttribute('aria-label', caption);
  const table = element('table'); table.append(element('caption', caption, 'visually-hidden'));
  const head = element('thead'), heading = element('tr');
  headers.forEach(h => { const cell = element('th', h); cell.scope = 'col'; heading.append(cell); });
  head.append(heading); table.append(head);
  const body = element('tbody');
  rows.forEach(row => { const tr = element('tr'); row.forEach(value => { const td = element('td'); if (value instanceof Node) td.append(value); else td.textContent = displayValue(value); tr.append(td); }); body.append(tr); });
  table.append(body); wrap.append(table); return wrap;
}
// A table preview: each column's type under its name, numbers aligned right, null set apart from the text "NULL",
// the header and first column in view while scrolling, a sort per column (by value, nulls last) and long values
// clipped to one line that open in full. Rows arrive as DuckDB text, so integers stay exact beyond 2^53.
const NUMERIC_TYPE = /^(U?(TINY|SMALL|BIG|HUGE)?INT(EGER)?|FLOAT|DOUBLE|REAL|DECIMAL(\(\d+,\d+\))?)$/;
const INTEGER_TYPE = /INT(EGER)?$/;
const LONG_VALUE = 48;
function sortKey(value, type) {
  if (!NUMERIC_TYPE.test(type)) return value;
  if (INTEGER_TYPE.test(type)) { try { return BigInt(value); } catch { return Number.NaN; } }
  return Number(value.replace(/^(-?)inf(inity)?$/i, '$1Infinity'));
}
function compareKeys(a, b) {
  if (typeof a === 'string') return a.localeCompare(b);
  const nanA = typeof a === 'number' && Number.isNaN(a), nanB = typeof b === 'number' && Number.isNaN(b);
  if (nanA || nanB) return nanA - nanB;
  return a < b ? -1 : a > b ? 1 : 0;
}
function valueDialog(column, value) {
  const dialog = element('dialog', undefined, 'value-dialog'), title = element('h2', column.name);
  title.id = 'value-dialog-title'; dialog.setAttribute('aria-labelledby', title.id);
  const full = element('pre', value, 'view-sql');
  const close = element('button', 'Close', 'button ghost'); close.type = 'button'; close.addEventListener('click', () => dialog.close());
  const copy = action('Copy value', async () => { await navigator.clipboard.writeText(value); notice('Value copied.'); dialog.close(); }, 'button primary');
  dialog.append(title, element('p', column.type, 'column-type'), full);
  if (value.length > 512 && value.endsWith('…')) dialog.append(element('p', 'The first 512 characters. Query the table with SQL for the whole value.', 'hint'));
  const actions = element('div', undefined, 'dialog-actions'); actions.append(close, copy); dialog.append(actions);
  dialog.addEventListener('close', () => dialog.remove());
  document.body.append(dialog); dialog.showModal();
}
function previewGrid(columns, rows, caption) {
  if (!rows.length) return element('p', 'No rows in this snapshot.', 'catalog-empty');
  const wrap = element('div', undefined, 'data-grid preview-grid');
  wrap.tabIndex = 0; wrap.setAttribute('role', 'region'); wrap.setAttribute('aria-label', caption);
  const table = element('table'); table.append(element('caption', `${caption}. Select a column heading to sort.`, 'visually-hidden'));
  const numeric = columns.map(c => NUMERIC_TYPE.test(c.type));
  const order = rows.map((row, index) => ({row, index, keys: row.map((value, i) => value === null ? null : sortKey(value, columns[i].type))}));
  const body = element('tbody');
  const draw = () => body.replaceChildren(...order.map(({row, index}) => {
    const tr = element('tr');
    row.forEach((value, i) => {
      const td = element('td', undefined, numeric[i] ? 'number' : undefined);
      if (value === null) td.append(element('span', 'NULL', 'null-value'));
      else if (value.length > LONG_VALUE || value.includes('\n')) {
        const more = element('button', value, 'cell-value'); more.type = 'button';
        more.setAttribute('aria-label', `${columns[i].name}, row ${index + 1}: show the full value`);
        more.addEventListener('click', () => valueDialog(columns[i], value));
        td.append(more);
      } else td.textContent = value;
      tr.append(td);
    });
    return tr;
  }));
  let sorted = -1, direction = 0;
  const heading = element('tr');
  const headings = columns.map((column, i) => {
    const th = element('th', undefined, numeric[i] ? 'number' : undefined); th.scope = 'col'; th.setAttribute('aria-sort', 'none');
    const sort = element('button', undefined, 'sort-button'); sort.type = 'button';
    sort.append(element('span', column.name, 'column-name'), element('span', column.type, 'column-type'));
    sort.title = `${column.name} · ${column.type}`;
    sort.addEventListener('click', () => {
      // Ascending, descending, then the order the rows were read in.
      direction = sorted === i ? (direction === 1 ? -1 : 0) : 1; sorted = direction ? i : -1;
      order.sort((a, b) => {
        if (!direction) return a.index - b.index;
        const x = a.keys[i], y = b.keys[i];
        if (x === null || y === null) return (x === null) - (y === null) || a.index - b.index;
        return direction * compareKeys(x, y) || a.index - b.index;
      });
      headings.forEach((h, j) => h.setAttribute('aria-sort', j === sorted ? (direction === 1 ? 'ascending' : 'descending') : 'none'));
      draw();
    });
    th.append(sort); heading.append(th); return th;
  });
  const head = element('thead'); head.append(heading);
  draw(); table.append(head, body); wrap.append(table); return wrap;
}
function facts(entries) {
  const list = element('dl', undefined, 'catalog-facts');
  entries.forEach(([key, value]) => { const item = element('div'); if (['Location', 'Catalog URI'].includes(key)) item.className = 'catalog-fact-wide'; const dd = element('dd'); dd.append(value instanceof Node ? value : displayValue(value)); item.append(element('dt', key), dd); list.append(item); });
  return list;
}
function propertyGrid(values) { return dataGrid(['Property', 'Value'], Object.entries(values || {}).sort(([a], [b]) => a.localeCompare(b)), 'Properties'); }
// A button that runs callback once at a time. Its look is a design-system class: 'button' by default, 'text-button' in a
// table row, 'button primary' for the one action that moves the work forward.
function action(label, callback, className = 'button') { const button = element('button', label, className); button.type = 'button'; button.addEventListener('click', () => busy(button, callback)); return button; }

/* Tools on the user's computer sign in as the user through Keycloak's device login. */
function connectPanel(db) {
  const panel = element('details', undefined, 'catalog-disclosure connect-panel');
  panel.append(element('summary', 'Connect from your computer'));
  const download = element('a', 'Download iceberg_connect.py'); download.href = '/iceberg_connect.py'; download.download = 'iceberg_connect.py';
  const intro = element('p', 'Download the helper and sign in once with ', 'hint'); intro.append(element('code', 'uv run iceberg_connect.py login'), '. Your tools then use your own account and permissions.');
  panel.append(download, intro);
  connectSnippets(db.id).forEach(([title, code, hint]) => {
    const block = element('pre', code, 'view-sql'), buttons = element('div', undefined, 'share-actions');
    buttons.append(copyButton('Copy', code, `${title} snippet copied.`, 'button quiet small'));
    panel.append(element('h3', title), block, element('p', hint, 'hint'), buttons);
  });
  panel.append(element('p', db.shared ? 'Shared databases are read-only.' : 'The DuckDB attach is read-only. Add --write to write; your role still decides what is allowed.', 'hint'));
  return panel;
}

function renderCatalogListing(detail, contents, rows) {
  const host = $('#objects'), summary = element('section', undefined, 'catalog-summary');
  const entries = [['Namespaces', contents.namespaces.length], ['Tables', contents.tables.length], ['Views', contents.views.length]];
  // Semantic models belong to namespaces; the database root never has any.
  if (detail.kind !== 'database') entries.push(['Semantic models', (contents.semanticModels || []).length]);
  if (detail.kind === 'database') {
    const db = detail.database;
    entries.unshift(['Database', db.name], ['Environment', envNames[db.environment]], ['Owner team', databaseOwner(db)]);
    if (db.shared) entries.push(['Access', 'Shared · Read-only']);
    summary.append(facts(entries));
    const connection = element('details', undefined, 'catalog-disclosure');
    connection.append(element('summary', 'Connection information'), facts([['Catalog / warehouse', db.id], ['Catalog URI', detail.catalogUri], ['Protocol', 'Iceberg REST']]));
    summary.append(connection);
    // The helper signs in through Keycloak, so password-mode portals do not offer it.
    if (loginUrl) summary.append(connectPanel(db));
  } else {
    summary.append(facts(entries));
    const props = element('details', undefined, 'catalog-disclosure'); props.append(element('summary', 'Namespace properties'), propertyGrid(detail.properties)); summary.append(props);
  }
  const searchLabel = element('label', undefined, 'search-field catalog-search');
  searchLabel.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/></svg>';
  const search = element('input'); search.type = 'search'; search.placeholder = 'Filter namespaces, tables, views and semantic models'; search.setAttribute('aria-label', 'Filter objects'); searchLabel.append(search);
  const list = element('div'); list.append(...rows);
  const empty = element('p', rows.length ? 'No matching objects.' : 'This namespace is empty.', 'catalog-empty'); empty.hidden = rows.length > 0;
  search.addEventListener('input', () => { let visible = 0; rows.forEach(row => { row.hidden = !row.querySelector('.object-label').textContent.toLowerCase().includes(search.value.toLowerCase()); if (!row.hidden) visible++; }); empty.hidden = visible > 0; });
  host.replaceChildren(summary, searchLabel, list, empty);
}

async function inspectObject(db, ns, kind, name) {
  clearNotice(); const version = ++browseVersion;
  database = db; namespace = [...ns]; selectedObject = {kind, name}; saveRoute();
  $('#browser').hidden = false;
  $('#namespace-title').textContent = name;
  $('#objects').replaceChildren(element('p', 'Loading details…', 'catalog-empty'));
  const query = new URLSearchParams({database: db, kind, name}); ns.forEach(part => query.append('namespace', part));
  // Replace any prior object breadcrumb while retaining namespace navigation.
  $('#breadcrumbs').querySelectorAll('[data-object-crumb]').forEach(node => node.remove());
  const slash = element('span', '/'), crumb = element('span', name); slash.dataset.objectCrumb = ''; crumb.dataset.objectCrumb = ''; crumb.setAttribute('aria-current', 'page'); $('#breadcrumbs').append(slash, crumb);
  try {
    const detail = await api(`/details?${query}`);
    if (version !== browseVersion) return;
    renderObjectDetails(detail, db, ns, name, version);
  } catch (error) { if (version === browseVersion) { $('#objects').replaceChildren(element('p', error.message, 'catalog-empty')); notice(error.message, true); } }
}

/* Tables that a producer such as dbt or Ingestion describes with the Bridge table-property conventions. */
function producerCard(producer) {
  const card = element('section', undefined, 'producer-card');
  card.append(element('span', `Produced by ${producer.name}`, 'eyebrow'));
  // Where an Ingestion or Replication loaded the table from: a system outside the platform.
  if (producer.sourceSystem) card.append(element('p', `Source system: ${producer.sourceSystem.type} · ${producer.sourceSystem.name}`, 'producer-source'));
  const verdict = {pass: 'Passed', warn: 'Warnings', fail: 'Failed'}[producer.quality?.status] || producer.quality?.status;
  const quality = producer.quality ? `${verdict}${producer.quality.summary ? ' · ' + producer.quality.summary : ''}` : 'No tests recorded';
  const status = element('span', quality, `chip producer-quality ${producer.quality ? producer.quality.status : 'none'}`);
  card.append(status, facts([['Last run', producer.runAt ? timestamp(Date.parse(producer.runAt)) : null],
    ['Revision', producer.revision ? producer.revision.slice(0, 12) : null], ['Node', producer.node], ['Version', producer.version]]));
  if (producer.inputs.length) {
    card.append(element('h3', 'Upstream tables'));
    const list = element('ul', undefined, 'producer-inputs');
    for (const input of producer.inputs) {
      const known = [...(state.databases || []), ...(state.sharedDatabases || [])].find(d => d.id === input.database);
      const label = `${known ? known.name : input.database} · ${[...input.namespace, input.name].join('.')}`;
      const item = element('li');
      if (known) {
        const button = element('button', label, 'link-button'); button.type = 'button';
        button.addEventListener('click', async () => { await browse(input.database, input.namespace); await inspectObject(input.database, input.namespace, 'table', input.name); });
        item.append(button);
      } else { item.append(element('span', label)); item.title = 'Not available in your active team and environment.'; }
      list.append(item);
    }
    card.append(list);
    if (producer.inputsTruncated) card.append(element('p', 'Showing the first 50 upstream tables.', 'hint'));
  }
  if (producer.url) {
    const link = element('a', `Open in ${producer.extension || producer.name}`, 'button quiet');
    link.href = producer.url; link.target = '_blank'; link.rel = 'noopener';
    card.append(link);
  }
  return card;
}

/* Accessible tab strip shared by the object detail views. */
function makeTabs(label) {
  const tabs = element('div', undefined, 'segmented catalog-tabs'); tabs.setAttribute('role', 'tablist'); tabs.setAttribute('aria-label', `${label} details`);
  const panel = element('section', undefined, 'catalog-panel'); panel.id = 'catalog-tab-panel'; panel.setAttribute('role', 'tabpanel'); panel.tabIndex = 0;
  const tabButtons = [];
  function tab(name, render) {
    const button = element('button', name); button.type = 'button'; button.id = `tab-${tabButtons.length}`;
    button.setAttribute('role', 'tab'); button.setAttribute('aria-controls', panel.id);
    const select = () => {
      tabButtons.forEach(b => { b.setAttribute('aria-selected', String(b === button)); b.tabIndex = b === button ? 0 : -1; });
      panel.setAttribute('aria-labelledby', button.id); panel.replaceChildren(); render(panel);
    };
    button.addEventListener('click', select); tabButtons.push(button); tabs.append(button); return select;
  }
  tabs.addEventListener('keydown', event => {
    const index = tabButtons.indexOf(document.activeElement);
    if (index < 0 || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault(); const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabButtons.length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabButtons.length) % tabButtons.length;
    tabButtons[next].focus(); tabButtons[next].click();
  });
  return {tabs, panel, tab};
}

function renderObjectDetails(detail, db, ns, name, version) {
  if (detail.kind === 'semantic-model') return renderSemanticModel(detail, db, ns, name);
  const host = $('#objects'), toolbar = element('div', undefined, 'catalog-actions');
  toolbar.append(element('span', detail.kind === 'table' ? 'Apache Iceberg table' : 'Apache Iceberg view', 'eyebrow'));
  toolbar.append(action('Query in SQL →', () => openInSql(db, ns, name), 'button quiet small'));
  toolbar.append(action('Copy identifier', async () => { await navigator.clipboard.writeText([db, ...ns, name].map(p => '"' + p.replaceAll('"', '""') + '"').join('.')); notice('Identifier copied.'); }));
  const {tabs, panel, tab} = makeTabs(detail.kind);
  const overview = tab('Overview', p => {
    if (detail.comment) p.append(element('p', detail.comment, 'catalog-comment'));
    if (detail.producer) p.append(producerCard(detail.producer));
    const entries = [['Format version', detail.formatVersion], ['Schema ID', detail.schemaId], ['UUID', detail.uuid], ['Location', detail.location]];
    if (detail.kind === 'table') {
      entries.unshift(['Current snapshot', detail.currentSnapshotId], ['Last updated', timestamp(detail.updatedAt)]);
      const current = detail.currentSnapshot;
      p.append(facts(entries));
      p.append(element('h3', 'Current snapshot statistics'));
      p.append(facts([['Rows', detail.rowCount === null ? 'Unknown from metadata' : recordCount(detail.rowCount)], ['Data file records', recordCount(current?.summary['total-records'])], ['Data files', current?.summary['total-data-files']], ['Data file size', byteSize(current?.summary['total-files-size'])], ['Delete files', current?.summary['total-delete-files']]]));
      p.append(element('p', 'Statistics come from snapshot metadata. Rows are the data file records minus the rows that position deletes remove, such as those a dbt rebuild replaced. With equality deletes, only reading the table tells.', 'hint'));
    } else { entries.unshift(['Current version', detail.currentVersionId]); p.append(facts(entries)); }
  });
  tab('Schema', p => p.append(dataGrid(['ID', 'Column', 'Type', 'Required', 'Description'], detail.columns.map(c => [c.id, c.name, c.type, c.required ? 'Yes' : 'No', c.doc]), 'Schema columns')));
  if (detail.kind === 'table') {
    let selectedSnapshot = detail.currentSnapshotId;
    // The newest entries come with the details; each older page is read, and its access checked, when asked for.
    const older = (what, noun, add) => {
      const box = element('div', undefined, 'share-actions'), state = detail.older[what];
      const draw = () => {
        box.replaceChildren(); if (state.total <= detail[what].length && !state.next) return;
        box.append(element('span', `${detail[what].length.toLocaleString('en-US')} of ${state.total.toLocaleString('en-US')} ${noun} shown`, 'hint'));
        if (state.next) box.append(action(`Show older ${noun}`, async () => {
          const query = new URLSearchParams({database: db, name, what, before: state.next}); ns.forEach(part => query.append('namespace', part));
          const page = await api(`/details/history?${query}`);
          detail[what].push(...page.items); state.total = page.total; state.next = page.next;
          if (box.isConnected) { add(page.items); draw(); }
        }, 'button quiet small'));
      };
      draw(); return box;
    };
    const preview = tab('Preview', p => {
      const controls = element('div', undefined, 'preview-controls');
      const label = element('label', 'Snapshot', 'field'), picker = element('select'); picker.setAttribute('aria-label', 'Preview snapshot');
      const addOptions = items => items.forEach(s => { if ([...picker.options].some(o => o.value === s.id)) return; const option = element('option', `${s.id === detail.currentSnapshotId ? 'Current · ' : ''}${timestamp(s.timestamp)} · ${s.id}`); option.value = s.id; picker.append(option); });
      addOptions(detail.snapshots); if (detail.currentSnapshot) addOptions([detail.currentSnapshot]);
      if (!detail.snapshots.length) { const option = element('option', 'Empty table'); option.value = ''; picker.append(option); }
      picker.value = selectedSnapshot || ''; label.append(picker);
      const output = element('div'); output.setAttribute('aria-live', 'polite');
      picker.addEventListener('change', () => { selectedSnapshot = picker.value || null; output.replaceChildren(); });
      controls.append(label, action('Load preview', async () => {
        const snapshot = picker.value || null; picker.disabled = true;
        output.replaceChildren(element('p', 'Reading up to 100 rows…', 'catalog-empty'));
        try {
          const result = await api('/preview', 'POST', {database: db, namespace: ns, table: name, snapshot_id: snapshot, limit: 100});
          if (version !== browseVersion || !output.isConnected) return;
          output.replaceChildren(element('p', `${result.rows.length} rows shown · Snapshot ${result.snapshotId || 'none'}`, 'hint'), previewGrid(result.columns, result.rows, 'Table preview'));
          if (result.columnsTruncated || result.cellsTruncated) output.append(element('p', 'Display limited to 50 columns and 512 characters per cell.', 'hint'));
        } catch (error) { if (version === browseVersion && output.isConnected) output.replaceChildren(element('p', error.message, 'catalog-empty')); }
        finally { picker.disabled = false; }
      }, 'button primary'));
      p.append(element('p', 'Read up to 100 rows from a snapshot using your data permissions. Row order is unspecified.', 'hint'), controls, older('snapshots', 'snapshots', addOptions), output);
    });
    tab('Snapshots', p => {
      const snapshotRows = items => dataGrid(['Snapshot', 'Committed', 'Operation', 'Parent', ''], items.map(s => [s.id + (s.id === detail.currentSnapshotId ? ' · current' : ''), timestamp(s.timestamp), s.summary.operation, s.parentId, action('Preview snapshot', () => { selectedSnapshot = s.id; preview(); }, 'text-button')]), 'Snapshot history');
      const historyRows = items => dataGrid(['Became current', 'Snapshot'], items.map(h => [timestamp(h.timestamp), h.snapshotId]), 'Current snapshot history');
      const paged = (what, noun, rows) => { const grid = rows(detail[what]); p.append(grid, older(what, noun, items => grid.querySelector('tbody').append(...rows(items).querySelectorAll('tbody tr')))); };
      p.append(element('h3', 'Snapshots')); paged('snapshots', 'snapshots', snapshotRows);
      p.append(element('h3', 'Branches & tags'), dataGrid(['Name', 'Type', 'Snapshot', 'Keep snapshots', 'Snapshot age (ms)', 'Reference age (ms)'], detail.refs.map(r => [r.name, r.type, r.snapshotId, r.minSnapshotsToKeep, r.maxSnapshotAgeMs, r.maxRefAgeMs]), 'Branches and tags'));
      p.append(element('h3', 'Current snapshot history')); paged('history', 'entries', historyRows);
    });
    tab('Partitioning & sort', p => {
      p.append(element('p', 'Partition transforms and sort orders describe table layout. Historical specifications remain visible.', 'hint'));
      detail.partitionSpecs.forEach(spec => {
        p.append(element('h3', `Partition spec ${spec['spec-id']}${spec['spec-id'] === detail.defaultSpecId ? ' · default' : ''}`));
        p.append(spec.fields.length ? dataGrid(['Field ID', 'Name', 'Source ID', 'Transform'], spec.fields.map(f => [f['field-id'], f.name, f['source-id'], f.transform]), 'Partition specification') : element('p', 'Unpartitioned', 'catalog-empty'));
      });
      detail.sortOrders.forEach(order => {
        p.append(element('h3', `Sort order ${order['order-id']}${order['order-id'] === detail.defaultSortOrderId ? ' · default' : ''}`));
        p.append(order.fields.length ? dataGrid(['Source ID', 'Transform', 'Direction', 'Null order'], order.fields.map(f => [f['source-id'], f.transform, f.direction, f['null-order']]), 'Sort order') : element('p', 'Unsorted', 'catalog-empty'));
      });
    });
  } else {
    tab('SQL definition', p => {
      const current = detail.versions.find(v => v.id === detail.currentVersionId);
      p.append(element('p', 'Execute this definition in an engine that supports its SQL dialect and referenced objects.', 'hint'));
      (current?.representations || []).forEach(r => { p.append(element('h3', r.dialect || 'SQL'), element('pre', r.sql, 'view-sql')); });
      p.append(facts([['Default catalog', current?.defaultCatalog], ['Default namespace', current?.defaultNamespace.join('.')]]));
    });
    tab('Versions', p => {
      detail.versions.forEach(v => {
        const section = element('details', undefined, 'catalog-disclosure'); section.append(element('summary', `Version ${v.id}${v.id === detail.currentVersionId ? ' · current' : ''} · ${timestamp(v.timestamp)}`));
        section.append(facts([['Schema ID', v.schemaId], ['Default catalog', v.defaultCatalog], ['Default namespace', v.defaultNamespace.join('.')]]));
        v.representations.forEach(r => section.append(element('h3', r.dialect), element('pre', r.sql, 'view-sql'))); p.append(section);
      });
    });
  }
  tab('Properties', p => p.append(propertyGrid(detail.properties)));
  host.replaceChildren(toolbar, tabs, panel); overview();
}

/* Apache Ossie semantic models stored in Polaris. Read-only here; example notebook 06 in Notebooks publishes one. */
function expressionText(expressions) {
  return (expressions || []).map(e => (expressions.length > 1 && e.dialect ? `${e.dialect}: ` : '') + e.expression).join('\n');
}

/* The stored JSON as YAML, which reads more easily: block style, multi-line text such as AI
   instructions as literal blocks, and quotes wherever YAML would read a string as something else. */
function yamlScalar(value) {
  if (value === null || value === undefined) return 'null';
  if (typeof value !== 'string') return String(value);
  // A leading digit, sign or dot could read as a number, date or time (YAML 1.1 reads 1_000 and 12:30 as numbers).
  const plain = value !== '' && !/^[\s\d.+-]|\s$|^[?:,[\]{}#&*!|>'"%@`]|: |\s#|:$|[\n\r\t]/.test(value)
    && !/^(true|false|yes|no|on|off|y|n|null|~)$/i.test(value);
  return plain ? value : JSON.stringify(value);
}
function yamlLines(value, pad) {
  const block = v => v !== null && typeof v === 'object' && Object.keys(v).length > 0;
  const entry = (prefix, v, inner) => {
    if (v !== null && typeof v === 'object') return [prefix + (Array.isArray(v) ? '[]' : '{}')];
    if (typeof v === 'string' && v.includes('\n') && !/^[ \n]|\r|\t|\n\n$/.test(v)) {
      return [prefix + (v.endsWith('\n') ? '|' : '|-'), ...v.replace(/\n$/, '').split('\n').map(line => line && inner + line)];
    }
    return [prefix + yamlScalar(v)];
  };
  if (Array.isArray(value)) return value.flatMap(item => {
    if (!block(item)) return entry(`${pad}- `, item, `${pad}  `);
    const lines = yamlLines(item, `${pad}  `);
    return [`${pad}- ${lines[0].slice(pad.length + 2)}`, ...lines.slice(1)];
  });
  return Object.entries(value).flatMap(([key, v]) => block(v)
    ? [`${pad}${yamlScalar(key)}:`, ...yamlLines(v, `${pad}  `)]
    : entry(`${pad}${yamlScalar(key)}: `, v, `${pad}  `));
}
function toYaml(value) {
  return value !== null && typeof value === 'object' && Object.keys(value).length ? yamlLines(value, '').join('\n') : yamlScalar(value);
}

async function openDataset(db, ns, dataset) {
  if (dataset.table.namespace.join('\x1f') !== ns.join('\x1f')) await browse(db, dataset.table.namespace);
  await inspectObject(db, dataset.table.namespace, 'table', dataset.table.name);
}

function renderSemanticModel(detail, db, ns, name) {
  const host = $('#objects'), toolbar = element('div', undefined, 'catalog-actions');
  toolbar.append(element('span', 'Semantic model · Apache Ossie', 'eyebrow'));
  // The Polaris name, as notebooks and MCP tools address it; a model is not a SQL relation.
  toolbar.append(action('Copy name', async () => { await navigator.clipboard.writeText([db, ...ns, name].join('.')); notice('Name copied.'); }));
  const conversational = (state.extensions || []).find(e => e.id === 'conversationalbi');
  if (conversational) {
    // The extension checks access again; the link only preselects the model.
    const ask = element('a', 'Ask in Conversational BI', 'button quiet');
    ask.href = conversational.origin + '/#/ask?' + new URLSearchParams({database: db, namespace: JSON.stringify(ns), model: name});
    ask.target = '_blank'; ask.rel = 'noopener'; ask.dataset.extension = 'conversationalbi';
    toolbar.append(ask);
  }
  const {tabs, panel, tab} = makeTabs(detail.kind);
  const m = detail.model, datasets = m?.datasets || [];
  // Dataset-scoped metrics are named DATASET.metric, as queries name them.
  const metrics = m ? [...m.metrics, ...datasets.flatMap(d => d.metrics.map(x => ({...x, name: `${d.name}.${x.name}`})))] : [];
  const overview = tab('Overview', p => {
    p.append(facts([['Ossie spec version', detail.specVersion], ['Entity version', detail.entityVersion], ['Datasets', datasets.length], ['Metrics', metrics.length], ['Relationships', m?.relationships.length || 0]]));
    if (!m) p.append(element('p', 'This document is not an Apache Ossie 0.3.0.dev0 semantic model that the portal can show. See the Definition tab for exactly what is stored.', 'hint'));
    else {
      p.append(element('h3', m.name));
      if (m.description) p.append(element('p', m.description));
      if (m.aiContext.length) {
        // Instructions are prose with line breaks; give each entry the full width.
        const context = facts(m.aiContext.map(c => [c.label, c.value])); context.classList.add('catalog-facts-text');
        context.querySelectorAll(':scope > div').forEach(item => item.classList.add('catalog-fact-wide'));
        p.append(element('h3', 'AI context'), context);
      }
    }
    p.append(element('p', 'Semantic models describe what tables mean: fields, relationships and agreed metric definitions. Polaris stores and protects them; it never runs them. Example notebook 06 in Notebooks publishes one; notebook 07 reads it.', 'hint'));
  });
  if (datasets.length) tab('Diagram', p => p.append(semanticDiagram(m, {onOpenTable: d => openDataset(db, ns, d)})));
  tab('Datasets & fields', p => {
    p.append(element('p', 'A dataset maps to an Iceberg table. Its fields read the table\'s columns; keys, relationships and metrics name fields. Expressions are SQL in the named dialect; OSSIE_SQL_2026 is Apache Ossie\'s portable SQL.', 'hint'));
    if (!datasets.length) p.append(element('p', 'No datasets.', 'catalog-empty'));
    datasets.forEach(d => {
      p.append(element('h3', d.name));
      p.append(facts([['Source', d.source], ['Primary key', d.primaryKey.join(', ')], ...(d.uniqueKeys.length ? [['Unique keys', d.uniqueKeys.map(k => k.join(', ')).join('; ')]] : []), ['Description', d.description], ...d.aiContext.map(c => [c.label, c.value])]));
      if (d.table) p.append(action('Open table →', () => openDataset(db, ns, d), 'text-button'));
      p.append(dataGrid(['Field', 'Label', 'Type', 'Dimension', 'Expression', 'Description'], d.fields.map(f => [f.name, f.label, f.datatype, f.timeDimension ? 'Time' : f.dimension ? 'Yes' : 'No', expressionText(f.expressions), [f.description, ...f.synonyms.length ? [`Also called: ${f.synonyms.join(', ')}.`] : [], ...f.aiContext.map(c => `${c.label}: ${c.value}`)].filter(Boolean).join(' ')]), `Fields of ${d.name}`));
    });
  });
  tab('Metrics & relationships', p => {
    p.append(element('h3', 'Metrics'));
    p.append(dataGrid(['Metric', 'Type', 'Expression', 'Description'], metrics.map(x => [x.name, x.datatype, expressionText(x.expressions), x.description]), 'Metrics'));
    p.append(element('h3', 'Relationships'));
    p.append(dataGrid(['Name', 'From', 'To', 'Fields'], (m?.relationships || []).map(r => [r.name, r.from, r.to, `${r.fromColumns.join(', ')} → ${r.toColumns.join(', ')}`]), 'Relationships'));
  });
  tab('Definition', p => {
    let stored;
    try { stored = JSON.parse(detail.definition); } catch { stored = undefined; }
    // YAML by default for reading; JSON is exactly what Polaris stores. Text that is not JSON is shown as stored.
    const formats = stored === undefined ? {Stored: detail.definition} : {YAML: toYaml(stored), JSON: detail.definition};
    const box = element('pre', undefined, 'view-sql'), buttons = element('div', undefined, 'share-actions'), formatChoice = element('div', undefined, 'segmented');
    formatChoice.setAttribute('role', 'group'); formatChoice.setAttribute('aria-label', 'Format');
    const choices = Object.keys(formats).map(name => { const b = element('button', name); b.type = 'button'; b.addEventListener('click', () => show(name)); return b; });
    let current;
    function show(name) { current = name; box.textContent = formats[name]; choices.forEach(b => b.setAttribute('aria-pressed', String(b.textContent === name))); }
    if (choices.length > 1) { formatChoice.append(...choices); buttons.append(formatChoice); }
    buttons.append(action('Copy', async () => { await navigator.clipboard.writeText(formats[current]); notice(`Definition copied as ${current}.`); }, 'button quiet'));
    p.append(element('p', stored === undefined ? 'The document exactly as Polaris stores it.' : 'The document Polaris stores, as YAML for reading or as the stored JSON.', 'hint'), buttons, box);
    show(Object.keys(formats)[0]);
  });
  host.replaceChildren(toolbar, tabs, panel); overview();
}

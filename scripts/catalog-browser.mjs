// Browser checks against deterministic API fixtures; no running stack required.
import { chromium, expect } from '@playwright/test';
import { readFile, mkdir } from 'node:fs/promises';

const current = '9007199254740993', old = '9007199254740991';
const database = {id: 'warehouse-dev', name: 'Energy', team: 'analytics', environment: 'development'};
const columns = [{id: 1, name: 'meter_id', type: 'long', required: true, doc: 'Meter identifier'}, {id: 2, name: 'kwh', type: 'double', required: false, doc: '<script>alert(1)</script>'}];
const table = {
  kind: 'table', name: 'readings', uuid: '71f9a6ca-31c7-4f73-85d3-18aa0a0ad013', location: 's3://energy/analytics/readings', formatVersion: 2,
  schemaId: 0, columns, properties: {'write.parquet.compression-codec': 'zstd', owner: 'Energy analytics'},
  updatedAt: 1789506000000, currentSnapshotId: current,
  // The live row count leaves out the 120 rows that position deletes removed.
  rowCount: 26760,
  producer: {name: 'ingestion', version: null, extension: null, url: null, runId: null, runAt: null, revision: null, node: null,
    inputs: [], inputsTruncated: false, sourceSystem: {type: 'rest_api', name: 'energy-readings'}, quality: null},
  snapshots: [{id: current, parentId: old, timestamp: 1789506000000, summary: {operation: 'append', 'total-records': '26880', 'total-position-deletes': '120', 'total-data-files': '4', 'total-files-size': '185000'}}, {id: old, parentId: null, timestamp: 1789419600000, summary: {operation: 'append'}}],
  history: [{snapshotId: current, timestamp: 1789506000000}, {snapshotId: old, timestamp: 1789419600000}],
  refs: [{name: 'main', type: 'branch', snapshotId: current}, {name: 'daily-baseline', type: 'tag', snapshotId: old}],
  partitionSpecs: [{'spec-id': 0, fields: [{'field-id': 1000, name: 'day', 'source-id': 3, transform: 'day'}]}], defaultSpecId: 0,
  sortOrders: [{'order-id': 0, fields: []}], defaultSortOrderId: 0,
};
const view = {kind: 'view', uuid: 'view-uuid', formatVersion: 1, schemaId: 0, columns, properties: {}, currentVersionId: 1,
  versions: [{id: 1, schemaId: 0, timestamp: 1789506000000, defaultNamespace: ['analytics'], representations: [{dialect: 'spark', sql: 'SELECT meter_id, SUM(kwh) AS kwh\nFROM readings\nGROUP BY meter_id'}]}]};
const semantic = {
  kind: 'semantic-model', name: 'energy_model', namespace: ['analytics'], specVersion: '0.3.0.dev0', entityVersion: '3', definition: '{\n  "name": "Energy"\n}',
  model: {
    name: 'Energy', description: '<img src=x onerror=alert(1)>Energy use per meter', aiContext: [{label: 'Instructions', value: 'Report kWh per meter.\nExclude test meters.'}, {label: 'Synonyms', value: 'power'}],
    datasets: [{name: 'READINGS', description: '', source: 'analytics.readings', table: {namespace: ['analytics'], name: 'readings'}, primaryKey: ['meter_id'], uniqueKeys: [], aiContext: [],
      metrics: [{name: 'meters', description: 'Meters that reported', datatype: 'Integer', synonyms: [], aiContext: [], expressions: [{dialect: 'OSSIE_SQL_2026', expression: 'COUNT(DISTINCT meter_id)'}]}],
      fields: [{name: 'kwh', label: 'Energy', description: 'Energy', datatype: 'Decimal', dimension: false, timeDimension: false, synonyms: ['consumption'], aiContext: [{label: 'Instructions', value: 'Sum per meter.'}], expressions: [{dialect: 'OSSIE_SQL_2026', expression: 'kwh'}]}]},
      {name: 'METERS', description: '', source: '', table: null, primaryKey: ['id'], uniqueKeys: [], aiContext: [], metrics: [], fields: [{name: 'id', label: '', description: '', datatype: 'Integer', dimension: true, timeDimension: false, synonyms: [], aiContext: [], expressions: []}]}],
    relationships: [{name: 'readings_meter', from: 'READINGS', to: 'METERS', fromColumns: ['meter_id'], toColumns: ['id']}],
    metrics: [{name: 'total_kwh', description: 'Sum of energy', datatype: 'Decimal', synonyms: [], aiContext: [], expressions: [{dialect: 'OSSIE_SQL_2026', expression: 'SUM(READINGS.kwh)'}]}],
  },
};
let previewCalls = [], deny = false, oidc = true;
// Nothing may scroll sideways.
const noOverflow = async (page, label) => { const wide = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth); if (wide > 0) throw new Error(`Horizontal overflow of ${wide}px in ${label}`); };
const browser = await chromium.launch({headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined});
try {
  const page = await browser.newPage({viewport: {width: 1440, height: 1050}});
  const errors = []; page.on('pageerror', error => errors.push(error.message));
  await page.route('http://catalog.test/**', async route => {
    const url = new URL(route.request().url()), path = url.pathname;
    let body;
    if (path === '/api/session') body = {authenticated: true, ...(oidc ? {loginUrl: '/auth/login'} : {})};
    else if (path === '/api/workspace') body = {user: {name: 'Analyst'}, teams: [{id: 'analytics', name: 'Energy analytics', role: 'reader'}], databases: [database], activeTeam: 'analytics', activeRole: 'reader', activeEnvironment: 'development', environments: ['development', 'acceptance', 'production'], notebooks: [], extensions: [{id: 'conversationalbi', origin: 'http://bi.test', title: 'Conversational BI', purpose: 'Ask questions about your semantic models'}]};
    else if (path === '/api/contents') body = url.searchParams.has('namespace') ? {namespaces: [], tables: [{name: 'readings'}], views: [{name: 'daily_energy'}], semanticModels: [{name: 'energy_model'}]} : {namespaces: [['analytics']], tables: [], views: []};
    else if (path === '/api/details') body = ({database: {kind: 'database', database}, namespace: {kind: 'namespace', properties: {owner: 'Energy analytics'}}, table, view, 'semantic-model': semantic})[url.searchParams.get('kind')];
    else if (path === '/api/preview') {
      const input = route.request().postDataJSON(); previewCalls.push(input);
      if (deny) return route.fulfill({status: 403, json: {error: 'This content is unavailable with your permissions.'}});
      body = {columns: [{name: 'meter_id', type: 'BIGINT'}, {name: 'kwh', type: 'DECIMAL(10,2)'}, {name: 'note', type: 'VARCHAR'}, {name: 'postcode', type: 'VARCHAR'}], rows: [['9007199254740993', '1.25', 'NULL', '10'], ['2', null, 'Reading taken after the meter was replaced; the first value after a swap is an estimate.', '9'], ['9007199254740992', '-3.50', null, '007']], snapshotId: input.snapshot_id, limit: 100};
    }
    if (body) return route.fulfill({json: body});
    const asset = path === '/' ? 'user_portal/public/index.html' : path.startsWith('/fonts/') || /^\/(favicon\.svg|design-system\.css|(apps|account)-menu\.(js|css))$/.test(path) ? `public${path}` : `user_portal/public${path}`;
    const mime = path.endsWith('.js') ? 'text/javascript' : path.endsWith('.css') ? 'text/css' : path.endsWith('.ttf') ? 'font/ttf' : path.endsWith('.svg') ? 'image/svg+xml' : 'text/html';
    await route.fulfill({body: await readFile(asset), contentType: mime});
  });
  await mkdir('test-results/catalog', {recursive: true});
  await page.goto('http://catalog.test');
  await page.locator('#databases button').click();
  await expect(page.locator('.catalog-summary')).toContainText('Energy analytics');
  await page.getByText('Connect from your computer', {exact: true}).click();
  const connect = page.locator('.connect-panel');
  await expect(connect.getByRole('link', {name: 'Download iceberg_connect.py'})).toHaveAttribute('href', '/iceberg_connect.py');
  await expect(connect.locator('pre')).toHaveCount(3);
  await expect(connect.locator('pre').nth(1)).toHaveText('uv run iceberg_connect.py shell warehouse-dev');
  await page.screenshot({path: 'test-results/catalog/connect-dark.png', fullPage: true});
  await page.getByText('Connect from your computer', {exact: true}).click();
  // Password-mode portals have no Keycloak device login, so the helper is not offered.
  oidc = false;
  await page.reload();
  await expect(page.locator('.catalog-summary')).toContainText('Energy analytics');
  await expect(page.locator('.connect-panel')).toHaveCount(0);
  oidc = true;
  await page.reload();
  await expect(page.locator('.connect-panel')).toHaveCount(1);
  await page.getByRole('button', {name: 'Open →', exact: true}).click();
  await page.getByRole('searchbox', {name: 'Filter objects'}).fill('no match');
  await expect(page.getByText('No matching objects.', {exact: true})).toBeVisible();
  await page.getByRole('searchbox', {name: 'Filter objects'}).fill('');
  await page.locator('.object-row').filter({hasText: 'readings'}).getByRole('button').click();
  await expect(page.getByRole('tabpanel')).toContainText(current);
  const tableUrl = page.url();
  await page.reload();
  await expect(page.locator('#namespace-title')).toHaveText('readings');
  await expect(page.getByRole('tabpanel')).toContainText(current);
  expect(page.url()).toBe(tableUrl);
  await expect(page.locator('.producer-source')).toHaveText('Source system: rest_api · energy-readings');
  const fact = name => page.locator('.catalog-facts > div').filter({has: page.locator('dt', {hasText: new RegExp(`^${name}$`)})}).locator('dd');
  await expect(fact('Rows')).toHaveText('26,760');
  await expect(fact('Data file records')).toHaveText('26,880');
  // A size reads in binary units; the exact byte count is its tooltip.
  const size = page.locator('.catalog-facts > div').filter({has: page.locator('dt', {hasText: /^Data file size$/})}).locator('dd');
  await expect(size).toHaveText('180.7 KiB');
  await expect(size.locator('span')).toHaveAttribute('title', '185,000 bytes');
  await expect(page.getByRole('tabpanel')).not.toContainText('(bytes)');
  expect(await page.evaluate(() => [0, 1023, 1024, 48339354, '9007199254740993', undefined, 'n/a'].map(value => { const size = byteSize(value); return size instanceof Node ? `${size.textContent} | ${size.title}` : size; }))).toEqual([
    '0 B | 0 bytes', '1023 B | 1,023 bytes', '1.0 KiB | 1,024 bytes', '46.1 MiB | 48,339,354 bytes', '8.0 PiB | 9,007,199,254,740,993 bytes', '—', 'n/a']);
  await page.screenshot({path: 'test-results/catalog/table-dark.png', fullPage: true});
  await page.setViewportSize({width: 1280, height: 800});
  for (const name of ['Overview', 'Schema', 'Snapshots', 'Partitioning & sort', 'Properties', 'Preview']) {
    await page.getByRole('tab', {name, exact: true}).click();
    await noOverflow(page, `${name} at 1280×800`);
  }
  expect(await page.evaluate(() => document.querySelector('header').getBoundingClientRect().height)).toBe(64);
  await page.getByRole('tab', {name: 'Overview', exact: true}).click();
  await page.setViewportSize({width: 1440, height: 1050});
  await page.getByRole('tab', {name: 'Schema', exact: true}).click();
  await expect(page.getByRole('tabpanel')).toContainText('<script>alert(1)</script>');
  await expect(page.locator('#catalog-tab-panel script')).toHaveCount(0);
  await page.getByRole('tab', {name: 'Schema', exact: true}).press('ArrowRight');
  await expect(page.getByRole('tab', {name: 'Preview', exact: true})).toHaveAttribute('aria-selected', 'true');
  if (previewCalls.length) throw new Error('Preview ran without an explicit click');
  await page.getByRole('tab', {name: 'Snapshots', exact: true}).click();
  await expect(page.getByRole('tabpanel')).toContainText('daily-baseline');
  await page.screenshot({path: 'test-results/catalog/snapshots-dark.png', fullPage: true});
  await page.getByRole('button', {name: 'Preview snapshot', exact: true}).last().click();
  await expect(page.getByRole('combobox', {name: 'Preview snapshot', exact: true})).toHaveValue(old);
  await page.getByRole('button', {name: 'Load preview', exact: true}).click();
  await expect(page.getByRole('tabpanel')).toContainText('3 rows shown');
  const grid = page.getByRole('region', {name: 'Table preview', exact: true});
  // Types under the names, numbers aligned right, null apart from the text NULL.
  await expect(grid.locator('th').first()).toContainText('BIGINT');
  await expect(grid.locator('th.number')).toHaveCount(2);
  await expect(grid.locator('.null-value')).toHaveCount(2);
  await expect(grid.locator('tbody tr').first().locator('td').nth(2)).toHaveText('NULL');
  await expect(grid.locator('tbody tr').first().locator('.null-value')).toHaveCount(0);
  // A sort by value: exact beyond 2^53, nulls last, then back to the order the rows were read in.
  const firstColumn = () => grid.locator('tbody tr td:first-child').allTextContents();
  const meter = grid.getByRole('button', {name: /^meter_id/});
  await meter.click();
  await expect(grid.locator('th').first()).toHaveAttribute('aria-sort', 'ascending');
  if ((await firstColumn()).join() !== '2,9007199254740992,9007199254740993') throw new Error(`Ascending sort: ${await firstColumn()}`);
  await meter.click();
  if ((await firstColumn()).join() !== '9007199254740993,9007199254740992,2') throw new Error(`Descending sort: ${await firstColumn()}`);
  await meter.click();
  await expect(grid.locator('th').first()).toHaveAttribute('aria-sort', 'none');
  if ((await firstColumn()).join() !== '9007199254740993,2,9007199254740992') throw new Error(`Original order: ${await firstColumn()}`);
  await grid.getByRole('button', {name: /^kwh/}).click();
  const kwh = await grid.locator('tbody tr td:nth-child(2)').allTextContents();
  if (kwh.join() !== '-3.50,1.25,NULL') throw new Error(`Numeric sort with nulls last: ${kwh}`);
  // Codes are text: leading zeros stay, and they sort as text, not as numbers.
  await grid.getByRole('button', {name: /^postcode/}).click();
  const codes = await grid.locator('tbody tr td:nth-child(4)').allTextContents();
  if (codes.join() !== '007,10,9') throw new Error(`Text sort keeps leading zeros: ${codes}`);
  // A long value is one line, and opens in full.
  await grid.getByRole('button', {name: 'note, row 2: show the full value', exact: true}).click();
  await expect(page.getByRole('dialog', {name: 'note', exact: true})).toContainText('the first value after a swap is an estimate.');
  await page.screenshot({path: 'test-results/catalog/preview-value-dark.png'});
  await page.getByRole('dialog').getByRole('button', {name: 'Close', exact: true}).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await page.screenshot({path: 'test-results/catalog/preview-dark.png', fullPage: true});
  if (previewCalls[0].snapshot_id !== old || previewCalls[0].limit !== 100) throw new Error('Preview snapshot or limit changed');
  await expect(page.getByRole('cell', {name: current, exact: true})).toBeVisible();
  deny = true;
  await page.getByRole('button', {name: 'Load preview', exact: true}).click();
  await expect(page.getByRole('tabpanel')).toContainText('unavailable with your permissions');
  await expect(page.getByRole('region', {name: 'Table preview', exact: true})).toHaveCount(0);
  await page.getByRole('button', {name: 'Refresh catalog', exact: true}).click();
  await expect(page.locator('#namespace-title')).toHaveText('readings');
  await expect(page.getByRole('tab', {name: 'Overview', exact: true})).toHaveAttribute('aria-selected', 'true');
  await page.locator('.account-toggle').click(); await page.getByRole('button', {name: 'Switch to light mode', exact: true}).click(); await page.keyboard.press('Escape');
  await page.screenshot({path: 'test-results/catalog/table-light.png', fullPage: true});
  await page.setViewportSize({width: 390, height: 844});
  for (const name of ['Overview', 'Schema', 'Snapshots', 'Partitioning & sort', 'Properties', 'Preview']) {
    await page.getByRole('tab', {name, exact: true}).click();
    await noOverflow(page, `${name} at 390×844`);
  }
  await page.screenshot({path: 'test-results/catalog/table-mobile.png', fullPage: true});
  await page.locator('#breadcrumbs').getByRole('button', {name: 'analytics', exact: true}).click();
  await page.locator('.object-row').filter({hasText: 'daily_energy'}).getByRole('button').click();
  await page.getByRole('tab', {name: 'SQL definition', exact: true}).click();
  await expect(page.locator('.view-sql')).toContainText('SUM(kwh)');
  await expect(page.getByRole('tab', {name: 'Snapshots', exact: true})).toHaveCount(0);
  await expect(page.getByRole('tab', {name: 'Preview', exact: true})).toHaveCount(0);
  await page.screenshot({path: 'test-results/catalog/view-mobile.png', fullPage: true});
  await page.getByRole('tab', {name: 'Versions', exact: true}).click();
  await page.getByText('Version 1 · current', {exact: false}).click();
  await expect(page.locator('.view-sql')).toBeVisible();
  // Semantic models sit beside tables and views and open in their own tabs.
  await page.setViewportSize({width: 1440, height: 1050});
  await page.locator('#breadcrumbs').getByRole('button', {name: 'Energy', exact: true}).click();
  // The database root has no semantic models, so it does not count them.
  await expect(page.locator('.catalog-summary')).toContainText('Namespaces');
  await expect(page.locator('.catalog-summary')).not.toContainText('Semantic models');
  await page.getByRole('button', {name: 'Open →', exact: true}).click();
  await expect(page.locator('.catalog-summary')).toContainText('Semantic models');
  await page.getByRole('searchbox', {name: 'Filter objects'}).fill('energy_');
  await expect(page.locator('.object-row:not([hidden])')).toHaveCount(1);
  await page.getByRole('searchbox', {name: 'Filter objects'}).fill('');
  const modelRow = page.locator('.object-row').filter({hasText: 'energy_model'});
  await expect(modelRow).toContainText('Semantic model');
  await modelRow.getByRole('button').click();
  await expect(page.locator('#namespace-title')).toHaveText('energy_model');
  await expect(page.getByRole('tabpanel')).toContainText('0.3.0.dev0');
  await expect(page.getByRole('tabpanel')).toContainText('Energy use per meter');
  // Descriptions are user-written text, never markup.
  await expect(page.locator('#catalog-tab-panel img')).toHaveCount(0);
  await expect(page.getByRole('tabpanel')).toContainText('<img src=x onerror=alert(1)>');
  await expect(page.locator('.catalog-facts-text')).toContainText('Exclude test meters.');
  await expect(page.getByRole('button', {name: 'Copy name', exact: true})).toBeVisible();
  // With Conversational BI registered, a model links to it with the model preselected.
  const ask = page.getByRole('link', {name: 'Ask in Conversational BI'});
  await expect(ask).toHaveAttribute('href', 'http://bi.test/#/ask?database=warehouse-dev&namespace=%5B%22analytics%22%5D&model=energy_model');
  await expect(ask).toHaveAttribute('rel', 'noopener');
  await page.locator('.apps-toggle').click();
  await expect(page.locator('.apps-menu a.apps-link strong')).toHaveText('Conversational BI');
  await page.keyboard.press('Escape');
  const modelUrl = page.url();
  await page.reload();
  await expect(page.locator('#namespace-title')).toHaveText('energy_model');
  expect(page.url()).toBe(modelUrl);
  await page.screenshot({path: 'test-results/catalog/semantic-dark.png', fullPage: true});
  // The diagram draws each dataset as a box and each relationship as an edge between them.
  await page.getByRole('tab', {name: 'Diagram', exact: true}).click();
  await expect(page.locator('.sd-box')).toHaveCount(2);
  await expect(page.locator('.sd-edge')).toHaveCount(1);
  await expect(page.locator('.sd-box.sd-open')).toHaveCount(1);
  await page.locator('.sd-box', {hasText: 'READINGS'}).hover();
  await expect(page.locator('.sd-box.sd-on')).toHaveCount(2);
  await page.screenshot({path: 'test-results/catalog/semantic-diagram-dark.png', fullPage: true});
  await page.getByRole('tab', {name: 'Datasets & fields', exact: true}).click();
  const readings = page.getByRole('region', {name: 'Fields of READINGS', exact: true});
  await expect(readings).toContainText('kwh');
  await expect(readings).toContainText('Also called: consumption.');
  await expect(readings).toContainText('Instructions: Sum per meter.');
  await page.getByRole('tab', {name: 'Metrics & relationships', exact: true}).click();
  await expect(page.getByRole('tabpanel')).toContainText('SUM(READINGS.kwh)');
  // A dataset's own metric is listed as queries name it, DATASET.metric.
  await expect(page.getByRole('tabpanel')).toContainText('READINGS.meters');
  await expect(page.getByRole('tabpanel')).toContainText('meter_id → id');
  await page.getByRole('tab', {name: 'Definition', exact: true}).click();
  // YAML by default; JSON is the stored document.
  await expect(page.locator('.view-sql')).toHaveText('name: Energy');
  await expect(page.getByRole('button', {name: 'YAML', exact: true})).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', {name: 'JSON', exact: true}).click();
  await expect(page.locator('.view-sql')).toContainText('"name": "Energy"');
  for (const name of ['Overview', 'Diagram', 'Datasets & fields', 'Metrics & relationships', 'Definition']) {
    await page.getByRole('tab', {name, exact: true}).click();
    for (const [width, height] of [[390, 844], [1280, 800]]) {
      await page.setViewportSize({width, height});
      await noOverflow(page, `semantic ${name} at ${width}×${height}`);
    }
    await page.setViewportSize({width: 1440, height: 1050});
  }
  await page.getByRole('tab', {name: 'Datasets & fields', exact: true}).click();
  await page.getByRole('button', {name: 'Open table →', exact: true}).click();
  await expect(page.locator('#namespace-title')).toHaveText('readings');
  await expect(page.getByRole('tab', {name: 'Snapshots', exact: true})).toBeVisible();
  // The SQL workbench loads with the SQL page: nothing before it waits, and a query opened meanwhile is kept.
  const sqlRequests = []; let answerBundle = route => route.abort();
  const workbench = `window.IcebergSql = {mount: host => { host.textContent = 'Workbench'; }, update() {}, unmount() {}, openQuery: (...query) => { (window.opened ??= []).push(query); }};`;
  await page.route(/\/sql\/sql-workbench\.js/, route => { sqlRequests.push(route.request().url()); return answerBundle(route); });
  await page.clock.install();
  await page.reload();
  await expect(page.locator('#namespace-title')).toHaveText('readings');
  expect(sqlRequests).toHaveLength(0);
  const failure = page.locator('#sql-root').getByRole('alert'), retry = failure.getByRole('button', {name: 'Try again', exact: true});
  const toSql = page.getByRole('button', {name: 'Query in SQL →', exact: true});
  await toSql.click();
  await expect(failure).toContainText('The SQL workbench did not load.');
  await page.screenshot({path: 'test-results/catalog/sql-not-loaded.png'});
  // A request that hangs says so after 30 seconds, and the rest of the portal keeps working.
  let release; answerBundle = route => new Promise(resolve => { release = () => resolve(route.fulfill({body: workbench, contentType: 'text/javascript'})); });
  await retry.click();
  await expect(page.locator('#sql-root').getByRole('status')).toHaveText('Loading the SQL workbench…');
  await page.clock.fastForward(30000);
  await expect(failure).toBeVisible();
  await page.locator('header').getByRole('button', {name: 'Catalog', exact: true}).click();
  await expect(page.locator('#namespace-title')).toHaveText('readings');
  await toSql.click();
  release();
  await expect(page.locator('#sql-root')).toHaveText('Workbench');
  expect(await page.evaluate(() => window.opened)).toEqual([['SELECT *\nFROM Energy.analytics.readings\nLIMIT 100;\n', 'Energy', 'readings']]);
  expect(new Set(sqlRequests).size).toBe(2);
  if (errors.length) throw new Error(errors.join('\n'));
  console.log('PASS: the SQL workbench loading on demand with a kept query and a retry, byte sizes in binary units with the exact count as tooltip, no sideways scrolling at 1280×800 and 390×844, catalog navigation/filtering, connect panel only with OIDC, schema escaping, keyboard tabs, precise snapshot selection, bounded on-demand previews with types, sorting, nulls and full values, permission errors, refresh, views, dark/light/mobile layouts, semantic models listed, filtered, opened by URL, rendered as text and drawn as a diagram, linked to Conversational BI');
} finally { await browser.close(); }

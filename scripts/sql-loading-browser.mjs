// The SQL workbench loads on its own, after the page: what a person sees and keeps meanwhile. No running stack required.
import { chromium, expect } from '@playwright/test';
import { readFile, mkdir } from 'node:fs/promises';

const teams = [{id: 'team-a', name: 'Analytics', role: 'writer'}, {id: 'team-b', name: 'Sales', role: 'writer'}];
// Records what the portal asks of the workbench, in place of the 1 MB bundle.
const workbench = `window.calls = []; window.IcebergSql = {
  mount(host, props) { host.textContent = 'Workbench'; window.calls.push(['mount', props.userId, props.team, props.environment]); },
  update() {}, unmount() { window.calls.push(['unmount']); }, openQuery(...query) { window.calls.push(['query', ...query]); }};`;
const browser = await chromium.launch({headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined});
const errors = [];
// A signed-in portal whose workbench bundle answers as the check says: 'ok', 'fail' or 'hold' until release().
async function open(bundle, {hash = '', connection} = {}) {
  const context = await browser.newContext({viewport: {width: 1280, height: 800}}), page = await context.newPage();
  const server = {bundle, user: 'user-1', team: 'team-a', environment: 'development', requests: [], held: []};
  server.release = async () => { server.bundle = 'ok'; await Promise.all(server.held.splice(0).map(go => go())); };
  page.on('pageerror', error => errors.push(error.message));
  if (connection) await page.addInitScript(value => Object.defineProperty(navigator, 'connection', {value}), connection);
  await page.clock.install();
  await page.route('http://sql.test/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname;
    const databases = [{id: `db-${server.team}-${server.environment}`, name: 'sales', team: server.team, environment: server.environment}];
    const workspace = () => ({user: {id: server.user, name: server.user}, teams, databases, activeTeam: server.team, activeRole: 'writer', activeEnvironment: server.environment, environments: ['development', 'acceptance', 'production'], notebooks: [], extensions: []});
    if (path === '/api/session') {
      if (request.method() === 'DELETE') server.user = null;
      if (request.method() === 'POST') server.user = request.postDataJSON().username;
      return route.fulfill({json: {authenticated: Boolean(server.user)}});
    }
    if (path === '/api/team') server.team = request.postDataJSON().team;
    if (path === '/api/environment') server.environment = request.postDataJSON().environment;
    if (['/api/workspace', '/api/team', '/api/environment'].includes(path)) return route.fulfill({json: workspace()});
    if (path === '/sql/sql-workbench.css') return route.fulfill({body: '', contentType: 'text/css'});
    if (path === '/sql/sql-workbench.js') {
      server.requests.push(url.pathname + url.search);
      const answer = () => route.fulfill({body: workbench, contentType: 'text/javascript'});
      if (server.bundle === 'fail') return route.abort();
      return server.bundle === 'hold' ? new Promise(resolve => server.held.push(() => answer().then(resolve))) : answer();
    }
    const shared = path.startsWith('/fonts/') || /^\/(favicon\.svg|design-system\.css|sign-in\.css|(apps|account)-menu\.(js|css))$/.test(path);
    const asset = path === '/' ? 'user_portal/public/index.html' : `${shared ? '' : 'user_portal/'}public${path}`;
    const contentType = {js: 'text/javascript', css: 'text/css', ttf: 'font/ttf', svg: 'image/svg+xml'}[path.split('.').pop()] || 'text/html';
    return route.fulfill({body: await readFile(asset), contentType});
  });
  await page.goto(`http://sql.test/${hash}`);
  await expect(page.locator('#workspace-screen')).toBeVisible();
  return {page, server, root: page.locator('#sql-root'), calls: () => page.evaluate(() => window.calls), done: () => context.close()};
}
const show = (page, name) => page.locator('header').getByRole('button', {name, exact: true}).click();
const openQuery = page => page.evaluate(() => openInSql(state.databases[0].id, ['main'], 'orders'));
const query = ['query', 'SELECT *\nFROM sales.main.orders\nLIMIT 100;\n', 'sales', 'orders'];
const loading = 'Loading the SQL workbench…', failure = /The SQL workbench did not load/;
try {
  await mkdir('test-results/sql-loading', {recursive: true});
  // Fetched once the first page is idle, but not run before the SQL page opens.
  let portal = await open('ok');
  await portal.page.clock.runFor(1000);
  await expect.poll(() => portal.server.requests).toEqual(['/sql/sql-workbench.js']);
  expect(await portal.page.evaluate(() => 'IcebergSql' in window)).toBe(false);
  await openQuery(portal.page);
  await expect(portal.root).toHaveText('Workbench');
  expect(await portal.calls()).toEqual([['mount', 'user-1', 'team-a', 'development'], query]);
  expect(new Set(portal.server.requests).size).toBe(1);
  await portal.done();
  // Not fetched ahead on a slow or data-saving connection, where it loads with the SQL page.
  for (const connection of [{saveData: true, effectiveType: '4g'}, {saveData: false, effectiveType: '3g'}, {saveData: false, effectiveType: 'slow-2g'}]) {
    portal = await open('ok', {connection});
    await portal.page.clock.runFor(60000);
    expect(portal.server.requests).toEqual([]);
    await show(portal.page, 'SQL');
    await expect(portal.root).toHaveText('Workbench');
    await portal.done();
  }
  // The address already names the SQL page.
  portal = await open('ok', {hash: '#sql'});
  await expect(portal.root).toHaveText('Workbench');
  await portal.done();
  // A fetch ahead that fails is tried again, under a new address, when the SQL page opens.
  portal = await open('fail');
  await portal.page.clock.runFor(1000);
  await expect.poll(() => portal.server.requests.length).toBe(1);
  portal.server.bundle = 'ok';
  await show(portal.page, 'SQL');
  await expect(portal.root).toHaveText('Workbench');
  expect(portal.server.requests).toEqual(['/sql/sql-workbench.js', '/sql/sql-workbench.js?attempt=2']);
  await portal.done();
  // A load that fails says so, the rest of the portal keeps working, and a retry opens the query that was asked for.
  portal = await open('fail');
  await openQuery(portal.page);
  await expect(portal.root.getByRole('alert')).toHaveText(failure);
  await portal.page.screenshot({path: 'test-results/sql-loading/failed.png'});
  await show(portal.page, 'Databases');
  await expect(portal.page.locator('#managed-databases')).toContainText('sales');
  await show(portal.page, 'SQL');
  portal.server.bundle = 'ok';
  await portal.root.getByRole('button', {name: 'Try again', exact: true}).click();
  await expect(portal.root).toHaveText('Workbench');
  expect((await portal.calls()).at(-1)).toEqual(query);
  await portal.done();
  // A request that hangs says so after 30 seconds, and the workbench still opens when the file arrives.
  portal = await open('hold');
  await openQuery(portal.page);
  await expect(portal.root).toHaveText(loading);
  await portal.page.clock.fastForward(30000);
  await expect(portal.root.getByRole('alert')).toHaveText(failure);
  await portal.server.release();
  await expect(portal.root).toHaveText('Workbench');
  expect((await portal.calls()).at(-1)).toEqual(query);
  await portal.done();
  // Another team or environment meanwhile: the workbench opens for the new one, without the old one's query.
  for (const [control, value, mounted] of [['#team', 'team-b', ['mount', 'user-1', 'team-b', 'development']], ['#environment', 'production', ['mount', 'user-1', 'team-a', 'production']]]) {
    portal = await open('hold');
    await openQuery(portal.page);
    await expect(portal.root).toHaveText(loading);
    await portal.page.locator(control).selectOption(value);
    await expect(portal.page).toHaveURL(new RegExp(value));
    await portal.server.release();
    await expect(portal.root).toHaveText('Workbench');
    expect(await portal.calls()).toEqual([mounted]);
    await portal.done();
  }
  // Signed out meanwhile: nothing opens on the sign-in page, and the next person does not get the first one's query.
  portal = await open('hold');
  await openQuery(portal.page);
  await expect(portal.root).toHaveText(loading);
  await portal.page.evaluate(() => signOut());
  await expect(portal.page.locator('#login-screen')).toBeVisible();
  await portal.server.release();
  await portal.page.waitForFunction(() => window.IcebergSql);
  await expect(portal.root).toHaveText('');
  expect(await portal.calls()).toEqual([]);
  await portal.page.locator('#login [name=username]').fill('user-2');
  await portal.page.locator('#login [name=secret]').fill('not-a-secret');
  await portal.page.locator('#login button').click();
  await expect(portal.page.locator('#workspace-screen')).toBeVisible();
  await show(portal.page, 'SQL');
  await expect(portal.root).toHaveText('Workbench');
  expect(await portal.calls()).toEqual([['mount', 'user-2', 'team-a', 'development']]);
  await portal.done();
  expect(errors).toEqual([]);
  console.log('PASS: the SQL workbench is fetched when idle but not on slow or data-saving connections, runs with the SQL page, keeps a query opened meanwhile, shows failed and hanging loads with a retry, and follows a team or environment switch or a sign-out while it loads');
} finally { await browser.close(); }

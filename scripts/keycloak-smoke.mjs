// Real browser OIDC and per-user SQL workbench data access. No tokens in output or arguments.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { chromium } from '@playwright/test';

const env = Object.fromEntries(readFileSync('.env', 'utf8').split('\n')
  .filter(line => line && !line.startsWith('#')).map(line => {
    const split = line.indexOf('='); return [line.slice(0, split), line.slice(split + 1)];
  }));
const adminURL = env.PORTAL_ORIGIN, usersURL = env.USER_ORIGIN;
const prefix = 'demo';
const headers = {'X-Portal-Request': '1', 'Content-Type': 'application/json'};
const browser = await chromium.launch({headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined});
const contexts = [];
const namespace = 'oidc_smoke_' + Date.now();

async function signin(account, baseURL) {
  const context = await browser.newContext(); contexts.push(context);
  const page = await context.newPage(); page.setDefaultTimeout(20000);
  await page.goto(baseURL);
  await page.getByRole('link', {name: 'Sign in with Keycloak'}).click();
  await page.locator('#username').fill(prefix + '-' + account);
  await page.locator('#password').fill(env[`DEMO_${account.toUpperCase()}_PASSWORD`]);
  await page.locator('#kc-login').click();
  await page.waitForURL(url => url.origin === baseURL);
  return {context, page};
}

async function runSql(context, sql, mode = 'read', defaultDatabase = null) {
  return context.request.post(usersURL + '/api/sql/queries', {
    headers,
    data: {sql, mode, ...(defaultDatabase ? {defaultDatabase} : {})},
  });
}

try {
  const admin = await signin('admin', adminURL);
  assert.equal((await admin.context.request.get(adminURL + '/api/overview')).status(), 200);
  const overview = await (await admin.context.request.get(adminURL + '/api/overview')).json();
  const privateDB = overview.databases.find(d => d.name === prefix + '-private').id;
  await admin.page.goto(usersURL + '/auth/login');
  await admin.page.waitForURL(usersURL + '/');
  assert.equal((await admin.context.request.get(usersURL + '/api/session')).status(), 200);
  assert.equal((await (await admin.context.request.get(usersURL + '/api/session')).json()).authenticated, true);
  console.log('PASS: admin role and SSO across both portals');

  const writer = await signin('writer', usersURL);
  const workspace = await (await writer.context.request.get(usersURL + '/api/workspace')).json();
  assert.deepEqual(workspace.databases.map(d => d.name), [prefix + '-demo']);
  const database = workspace.databases[0].id;
  const dbName = workspace.databases[0].name;

  for (const stmt of [
    `CREATE SCHEMA IF NOT EXISTS "${dbName}"."${namespace}"`,
    `CREATE TABLE "${dbName}"."${namespace}".events (value INTEGER)`,
    `INSERT INTO "${dbName}"."${namespace}".events VALUES (1), (2), (3)`,
  ]) {
    const res = await runSql(writer.context, stmt, 'write', dbName);
    assert.equal(res.status(), 200, `Writer SQL failed: ${await res.text()}`);
  }
  const sumRes = await runSql(writer.context, `SELECT sum(value) AS total FROM "${dbName}"."${namespace}".events`, 'read', dbName);
  assert.equal(sumRes.status(), 200);
  const sumData = await sumRes.json();
  assert.equal(Number(sumData.rows[0][0]), 6);
  console.log('PASS: writer SQL workbench creates and reads Iceberg data as the user');

  const reader = await signin('reader', usersURL);
  const readRes = await runSql(reader.context, `SELECT count(*) FROM "${dbName}"."${namespace}".events`, 'read', dbName);
  assert.equal(readRes.status(), 200);
  assert.equal(Number((await readRes.json()).rows[0][0]), 3);
  const deniedWrite = await runSql(reader.context, `CREATE SCHEMA "${dbName}"."${namespace}_denied"`, 'write', dbName);
  assert.equal(deniedWrite.status(), 403, 'Reader must not obtain SQL write access');
  const preview = await reader.context.request.post(usersURL + '/api/preview', {
    headers, data: {database, namespace: [namespace], table: 'events', limit: 3},
  });
  assert.equal(preview.status(), 200, 'Reader table preview must use the Keycloak token');
  assert.equal((await reader.context.request.get(usersURL + '/api/contents?database=' + privateDB)).status(), 403);
  await reader.page.goto(adminURL + '/auth/login');
  await reader.page.waitForURL(url => url.origin === adminURL);
  assert.equal((await reader.context.request.get(adminURL + '/api/teams')).status(), 401);
  console.log('PASS: reader can read and preview; writes, other-team access and admin login are denied');

  const outsider = await signin('outsider', usersURL);
  assert.equal((await outsider.context.request.get(usersURL + '/api/workspace')).status(), 401);
  console.log('PASS: unlinked Keycloak identity is denied');

  await runSql(writer.context, `DROP TABLE "${dbName}"."${namespace}".events`, 'write', dbName);
  await runSql(writer.context, `DROP SCHEMA "${dbName}"."${namespace}"`, 'write', dbName);
  const oldCookies = await reader.context.cookies();
  const logout = await reader.context.request.delete(usersURL + '/api/session', {headers, data: {}});
  assert.equal(logout.status(), 200);
  await reader.context.addCookies(oldCookies);
  assert.equal((await reader.context.request.get(usersURL + '/api/workspace')).status(), 401);
  console.log('PASS: local logout invalidates replayed session cookies');
  const logoutUrl = new URL((await logout.json()).logoutUrl);
  assert.ok(logoutUrl.searchParams.get('id_token_hint'), 'Sign-out must name the session, so Keycloak asks no confirmation');
  await reader.page.goto(logoutUrl.href);
  await reader.page.waitForURL(usersURL + '/');
  await reader.page.goto(usersURL + '/auth/login');
  await reader.page.locator('#username').waitFor({state: 'visible'});
  console.log('PASS: Keycloak logout without a confirmation page ends SSO and requires a new login');
} finally {
  for (const context of contexts) {
    await context.request.delete(usersURL + '/api/session', {headers, data: {}}).catch(() => {});
    await context.request.delete(adminURL + '/api/session', {headers, data: {}}).catch(() => {});
  }
  await browser.close();
}

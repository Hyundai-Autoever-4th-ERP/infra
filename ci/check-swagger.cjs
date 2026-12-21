const { setTimeout: sleep } = require('node:timers/promises');
const assert = require('node:assert/strict');

const base = process.env.DEV_GATEWAY_URL || 'https://cog-erp.duckdns.org';
const rollback = process.env.ERP_SWAGGER_ROLLBACK === 'true';
const lists = [
  { docs: '/docs/procurement', path: '/api/vendors', legacy: '/api/v1/vendors' },
  { docs: '/docs/procurement', path: '/api/purchase-orders', legacy: '/api/v1/purchase-orders' },
  { docs: '/docs/sales', path: '/api/sales-orders', legacy: '/api/v1/sales-orders' },
  { docs: '/docs/item', path: '/api/items', legacy: '/api/v1/items' },
  { docs: '/docs/notification', path: '/api/notifications', legacy: '/api/v1/notifications' },
];

function dnsCode(error) {
  const message = error?.message || '';
  return message.match(/(?:getaddrinfo |net::)(ENOTFOUND|EAI_AGAIN|ERR_NAME_NOT_RESOLVED|ERR_NAME_RESOLUTION_FAILED|ERR_DNS_[A-Z0-9_]+)\b/)?.[1];
}

async function retryDns(label, run, delays = [500, 1000]) {
  for (let i = 0; ; i++) {
    try {
      return await run();
    } catch (error) {
      const code = dnsCode(error);
      if (!code) throw error;
      console.error('Swagger ' + label + ' phase=dns attempt=' + (i + 1) + ' error=' + code);
      if (i >= delays.length) throw new Error('DNS unavailable during ' + label);
      await sleep(delays[i]);
    }
  }
}

async function login(client) {
  const employeeNumber = process.env.HQ_STAFF_EMPLOYEE_NUMBER;
  const password = process.env.HQ_STAFF_PASSWORD;
  assert.ok(employeeNumber && password, 'Missing HQ_STAFF login credentials');
  const response = await retryDns('login', () => client.post('/api/auth/login', {
    data: { employeeNumber, password },
    maxRedirects: 0,
    timeout: 10000,
  })).catch(() => { throw new Error('Could not reach Auth login'); });
  assert.equal(response.status(), 200, 'HQ_STAFF login failed (HTTP ' + response.status() + ')');
  const body = await response.json().catch(() => { throw new Error('Invalid Auth login response'); });
  const user = body.data ?? body;
  assert.ok(body.success !== false && user.employeeNumber === employeeNumber && user.role === 'HQ_STAFF',
    'Auth must return the configured HQ_STAFF account');
  assert.ok(typeof user.accessToken === 'string' && /^\S+$/.test(user.accessToken), 'Auth returned no valid access token');
  return user.accessToken;
}

async function checkList(response) {
  assert.equal(response.status(), 200);
  const body = await response.json().catch(() => { throw new Error('Expected a JSON list response'); });
  assert.ok(body && typeof body === 'object', 'Expected a list response');
  let page = body;
  if ('data' in body || 'success' in body || 'error' in body) {
    assert.ok(body.success === true && body.error === null, 'Expected a successful list response');
    page = body.data;
  }
  assert.ok(Array.isArray(page?.content), 'Expected a content list');
}

async function execute(page, token, { docs, path, legacy }) {
  await page.goto(new URL('/swagger-ui/index.html', base).href);
  await page.locator('.topbar select').selectOption(docs);
  const list = route => page.locator('.opblock-get').filter({
    has: page.locator(`[data-path="${route}"]`),
  });
  if (legacy) {
    await list(path).or(list(legacy)).first().waitFor();
    if (rollback && !await list(path).count()) path = legacy;
    if (path !== legacy) {
      const old = page.locator(`[data-path="${legacy}"], [data-path^="${legacy}/"]`);
      assert.equal(await old.count(), 0, 'Unexpected legacy Swagger path ' + legacy);
    }
  }
  const operation = list(path);
  await operation.waitFor();
  await page.locator('.auth-wrapper button.authorize').click();
  const dialog = page.locator('.dialog-ux');
  const scheme = dialog.locator('.auth-container').filter({ hasText: 'bearerAuth' });
  await scheme.locator('input').fill(token).catch(() => { throw new Error('Could not fill Swagger bearer token'); });
  await scheme.locator('button[type=submit]').click();
  await dialog.getByRole('button', { name: 'Close', exact: true }).click();
  await operation.locator('.opblock-summary').click();
  await operation.getByText('Try it out', { exact: true }).click();
  const [result] = await Promise.all([
    page.waitForResponse(r => r.request().method() === 'GET' && r.url().split('?')[0] === base + path),
    operation.getByRole('button', { name: 'Execute', exact: true }).click(),
  ]);
  const authorization = await result.request().headerValue('authorization');
  assert.ok(authorization === 'Bearer ' + token, 'Swagger did not send the HQ_STAFF access token');
  await checkList(result);
  console.log('Swagger Execute: GET ' + path + ' 200');
}

async function browserList(browser, token, list) {
  const page = await browser.newPage();
  // Swagger can lose its specification or a script before the Playwright locator times out.
  let dnsFailure;
  page.on('requestfailed', req => {
    const code = dnsCode({ message: req.failure()?.errorText });
    if (code && new URL(req.url()).origin === new URL(base).origin) {
      dnsFailure = new Error('net::' + code);
    }
  });
  try {
    await execute(page, token, list);
  } catch (error) {
    if (dnsFailure || dnsCode(error)) throw dnsFailure || error;
    assert.ok(browser.isConnected() && !page.isClosed());
    console.error('Swagger ' + list.docs + ' browser check failed');
    return false;
  } finally {
    await page.close();
  }
  return true;
}

async function verifyList(browser, client, token, list) {
  for (let attempt = 1; attempt <= 2; attempt++) {
    if (await retryDns(list.path, () => browserList(browser, token, list))) return true;
    // Only two reproducible UI failures with healthy dependencies justify rollback.
    const direct = await retryDns('list recheck', () => client.get(list.legacy +
      (list.docs === '/docs/sales' ? '?size=10' : '?size=1'), {
      headers: { Authorization: 'Bearer ' + token }, maxRedirects: 0, timeout: 10000,
    }));
    await checkList(direct);
    for (const path of ['/swagger-ui/index.html', list.docs]) {
      const response = await retryDns(path, () => client.get(path, { maxRedirects: 0, timeout: 10000 }));
      assert.equal(response.status(), 200);
    }
  }
  return false;
}

async function checkSwagger() {
  const { chromium, request } = require('playwright');
  const client = await request.newContext({ baseURL: base });
  try {
    const token = await login(client);
    const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN });
    try {
      for (const list of lists) {
        if (!await verifyList(browser, client, token, list)) {
          process.exitCode = 42;
          return;
        }
      }
    } finally {
      await browser.close();
    }
  } finally {
    await client.dispose();
  }
}

module.exports = { retryDns, login, verifyList };
if (!module.parent) {
  checkSwagger().catch(error => {
    // Playwright exceptions may contain request headers.
    console.error('Swagger verification incomplete:', error.name);
    process.exitCode = 1;
  });
}

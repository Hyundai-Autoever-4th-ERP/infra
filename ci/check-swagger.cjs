const { chromium, request } = require('playwright');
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

async function login(client) {
  const employeeNumber = process.env.HQ_STAFF_EMPLOYEE_NUMBER;
  const password = process.env.HQ_STAFF_PASSWORD;
  assert.ok(employeeNumber && password, 'Missing HQ_STAFF login credentials');
  const response = await client.post('/api/auth/login', {
    data: { employeeNumber, password },
    maxRedirects: 0,
    timeout: 10000,
  }).catch(() => { throw new Error('Could not reach Auth login'); });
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

async function checkSwagger() {
  const client = await request.newContext({ baseURL: base });
  let token;
  try {
    token = await login(client);
  } finally {
    await client.dispose();
  }
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN });
  try {
    for (const list of lists) {
      for (let attempt = 1; attempt <= 2; attempt++) {
        const page = await browser.newPage();
        try {
          await execute(page, token, list);
          break;
        } catch (error) {
          console.error(list.docs, error.message);
          // A failing browser or unavailable service cannot establish a Gateway regression.
          assert.ok(browser.isConnected() && !page.isClosed());
          const direct = await page.request.get(base + list.legacy + (list.docs === '/docs/sales' ? '?size=10' : '?size=1'), {
            headers: { Authorization: 'Bearer ' + token },
            maxRedirects: 0,
            timeout: 10000,
          }).catch(() => { throw new Error('Could not reach list during recheck'); });
          await checkList(direct);
          for (const path of ['/swagger-ui/index.html', list.docs]) {
            const response = await page.request.get(base + path);
            assert.equal(response.status(), 200);
          }
          if (attempt === 2) {
            process.exitCode = 42;
            return;
          }
        } finally {
          await page.close();
        }
      }
    }
  } finally {
    await browser.close();
  }
}
checkSwagger().catch(error => { console.error(error); process.exitCode = 1; });

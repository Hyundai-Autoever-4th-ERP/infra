const { chromium, request } = require('playwright');
const assert = require('node:assert/strict');

const base = process.env.DEV_GATEWAY_URL || 'https://cog-erp.duckdns.org';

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
  const body = await response.json();
  const user = body.data ?? body;
  assert.ok(body.success !== false && user.employeeNumber === employeeNumber && user.role === 'HQ_STAFF',
    'Auth must return the configured HQ_STAFF account');
  assert.ok(typeof user.accessToken === 'string' && /^\S+$/.test(user.accessToken), 'Auth returned no valid access token');
  return user.accessToken;
}

async function checkVendorList(response) {
  assert.equal(response.status(), 200);
  const body = await response.json();
  assert.ok(body && typeof body === 'object', 'Expected a vendor list response');
  let page = body;
  if ('data' in body || 'success' in body || 'error' in body) {
    assert.ok(body.success === true && body.error === null, 'Expected a successful vendor response');
    page = body.data;
  }
  assert.ok(Array.isArray(page?.content), 'Expected a vendor content list');
}

async function execute(page, token) {
  await page.goto(new URL('/swagger-ui/index.html', base).href);
  const definitions = page.locator('.topbar select');
  await definitions.selectOption('/docs/procurement');
  const vendors = page.locator('.opblock-get').filter({
    has: page.locator('[data-path="/api/v1/vendors"]'),
  });
  await vendors.waitFor();
  await page.locator('.auth-wrapper button.authorize').click();
  const dialog = page.locator('.dialog-ux');
  const scheme = dialog.locator('.auth-container').filter({ hasText: 'bearerAuth' });
  await scheme.locator('input').fill(token).catch(() => { throw new Error('Could not fill Swagger bearer token'); });
  await scheme.locator('button[type=submit]').click();
  await dialog.getByRole('button', { name: 'Close', exact: true }).click();
  await vendors.locator('.opblock-summary').click();
  await vendors.getByText('Try it out', { exact: true }).click();
  const [result] = await Promise.all([
    page.waitForResponse(r => r.url().split('?')[0] === base + '/api/v1/vendors'),
    vendors.getByRole('button', { name: 'Execute', exact: true }).click(),
  ]);
  const authorization = await result.request().headerValue('authorization');
  assert.ok(authorization === 'Bearer ' + token, 'Swagger did not send the HQ_STAFF access token');
  await checkVendorList(result);
  console.log('Swagger Execute: GET /api/v1/vendors 200');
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
    for (let attempt = 1; attempt <= 2; attempt++) {
      const page = await browser.newPage();
      try {
        await execute(page, token);
        return;
      } catch (error) {
        console.error(error.message);
        // An unreachable environment or a failed browser cannot establish a UI regression.
        assert.ok(browser.isConnected() && !page.isClosed());
        const direct = await page.request.get(base + '/api/v1/vendors?size=1', {
          headers: { Authorization: 'Bearer ' + token },
          maxRedirects: 0,
          timeout: 10000,
        }).catch(() => { throw new Error('Could not reach vendor list during recheck'); });
        await checkVendorList(direct);
        const ui = await page.request.get(base + '/swagger-ui/index.html');
        assert.equal(ui.status(), 200);
        if (attempt === 2) process.exitCode = 42;
      } finally {
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
}
checkSwagger().catch(error => { console.error(error); process.exitCode = 1; });

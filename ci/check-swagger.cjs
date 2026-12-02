const { chromium } = require('playwright');
const assert = require('node:assert/strict');

const base = process.env.DEV_GATEWAY_URL || 'https://3.35.239.80';

async function execute(page) {
  await page.goto(new URL('/swagger-ui/index.html', base).href);
  const definitions = page.locator('.topbar select');
  await definitions.selectOption('/docs/procurement');
  const vendors = page.locator('.opblock-get').filter({
    has: page.locator('[data-path="/api/v1/vendors"]'),
  });
  await vendors.locator('.opblock-summary').click();
  await vendors.getByText('Try it out', { exact: true }).click();
  const [result] = await Promise.all([
    page.waitForResponse(r => r.url().split('?')[0] === base + '/api/v1/vendors'),
    vendors.getByRole('button', { name: 'Execute', exact: true }).click(),
  ]);
  assert.equal(result.status(), 200);
  assert.ok(Array.isArray((await result.json()).content));
  console.log('Swagger Execute: GET /api/v1/vendors 200');
}

async function checkSwagger() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN });
  try {
    for (let attempt = 1; attempt <= 2; attempt++) {
      const page = await browser.newPage();
      try {
        await execute(page);
        return;
      } catch (error) {
        console.error(error.message);
        // An unreachable environment or a failed browser cannot establish a UI regression.
        assert.ok(browser.isConnected() && !page.isClosed());
        const direct = await page.request.get(base + '/api/v1/vendors?size=1');
        assert.equal(direct.status(), 200);
        assert.ok(Array.isArray((await direct.json()).content));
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

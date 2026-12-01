const { chromium } = require('playwright');
const assert = require('node:assert/strict');

async function checkSwagger() {
  const base = process.env.DEV_GATEWAY_URL || 'https://3.35.239.80';
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN });
  try {
    const page = await browser.newPage();
    await page.goto(new URL('/swagger-ui/index.html', base).href);
    const definitions = page.locator('.topbar select');
    await definitions.selectOption({ label: '구매 (Procurement) · 백상준' });
    const vendors = page.locator('.opblock-get').filter({
      has: page.locator('[data-path="/api/v1/vendors"]'),
    });
    await vendors.locator('.opblock-summary').click();
    await vendors.getByText('Try it out', { exact: true }).click();
    const response = page.waitForResponse(r => r.url().split('?')[0] === base + '/api/v1/vendors');
    await vendors.getByRole('button', { name: 'Execute', exact: true }).click();
    const result = await response;
    assert.equal(result.status(), 200);
    assert.ok(Array.isArray((await result.json()).content));
    console.log('Swagger Execute: GET /api/v1/vendors 200');
  } finally {
    await browser.close();
  }
}
checkSwagger().catch(error => { console.error(error); process.exitCode = 1; });

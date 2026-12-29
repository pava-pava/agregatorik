const assert = require('node:assert/strict');
const puppeteer = require('puppeteer-core');

const [baseUrl, executablePath] = process.argv.slice(2);
if (!baseUrl || !executablePath) {
  console.error('Usage: node scripts/verify_preview.cjs BASE_URL BROWSER_PATH');
  process.exit(2);
}
const {origin} = new URL(baseUrl);
const headers = process.env.PREVIEW_DEV_TUNNEL === '1' ? {'X-Tunnel-Skip-AntiPhishing-Page': '1'} : {};

async function submit(page, action) {
  const [response] = await Promise.all([page.waitForNavigation({waitUntil:'domcontentloaded'}), action()]);
  assert.equal(response?.status(), 200, response?.url());
}

async function main() {
  const browser = await puppeteer.launch({browser:'chrome', executablePath, headless:true});
  try {
    const visit = await browser.createBrowserContext();
    const page = await visit.newPage();
    page.setDefaultTimeout(15000);
    await page.setExtraHTTPHeaders(headers);
    const external = [];
    page.on('request', req => { if (/^https?:/.test(req.url()) && new URL(req.url()).origin !== origin) external.push(new URL(req.url()).origin); });
    const response = await page.goto(`${origin}/demo/`, {waitUntil:'networkidle0'});
    assert.equal(response?.status(), 200);
    assert.match(await page.$eval('.lead', el => el.textContent), /вымышлены/iu);
    assert.equal(await page.evaluate(() => [...document.styleSheets].some(sheet => sheet.href?.includes('shopping.css') && sheet.cssRules.length > 10)), true);
    const cell = '#comparison-products td[headers="product-1 store-lenta"]';
    await page.click(`${cell} .purchase-substitute-action`);
    assert.match(await page.$eval(`${cell} .purchase-substitute-option`, el => el.innerText), /[↓▼]\s*[−-]?\s*60\s*₽/u);
    assert.ok(await page.$eval(`${cell} .price-change-down`, el => {
      const color = document.createElement('canvas').getContext('2d');
      color.fillStyle = getComputedStyle(el).color;
      color.fillRect(0, 0, 1, 1);
      const [red, green] = color.getImageData(0, 0, 1, 1).data;
      return green > red;
    }));
    await page.click(`${cell} .purchase-substitute-option`);
    await submit(page, () => page.click(`${cell} .demo-substitute-confirm`));
    assert.match(await page.$eval('#store-lenta .store-total', el => el.textContent), /1180 ₽/u);
    await submit(page, () => page.click(`${cell} .undo-substitution-form button`));
    assert.match(await page.$eval('#store-lenta .store-total', el => el.textContent), /1240 ₽/u);

    assert.equal((await page.goto(`${origin}/`, {waitUntil:'domcontentloaded'})).status(), 200);
    await page.$eval('#text', el => { el.value = 'молоко 1 л\nбананы 1 кг'; });
    await page.$eval('#address', el => { el.value = 'Тверская, 13'; });
    await submit(page, () => page.$eval('.input-section', form => form.requestSubmit(form.querySelector('.actions button:last-child'))));
    await submit(page, () => page.click('form.new-purchase button'));
    const saved = page.url();
    assert.match(saved, /\/purchases\/\d+\/comparison\//u);
    assert.ok(await page.$('#comparison-products'));
    const stranger = await browser.createBrowserContext();
    const unrelated = await stranger.newPage();
    await unrelated.setExtraHTTPHeaders(headers);
    assert.equal((await unrelated.goto(saved, {waitUntil:'domcontentloaded'})).status(), 404);
    assert.deepEqual(external, []);
    console.log('HTTP 200, loaded CSS, current price difference, apply and undo, guest list save, 404 for another guest, no external retailer requests');
  } finally { await browser.close(); }
}

main().catch(err => { console.error(err); process.exitCode = 1; });

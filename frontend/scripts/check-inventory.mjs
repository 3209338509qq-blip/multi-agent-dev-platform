// Drive the exported inventory UI and its real API through the same Compose origin.
import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { realpath } from "node:fs/promises";
import { join } from "node:path";
import { chromium } from "playwright";

const [directory, address, ...extra] = process.argv.slice(2);
if (!directory || !/^http:\/\/127\.0\.0\.1:\d{1,5}\/?$/.test(address) || extra.length) {
  throw new Error("Usage: node check-inventory.mjs <directory> <http://127.0.0.1:port>");
}
const root = await realpath(directory);
const origin = new URL(address).origin;
const sku = "UI" + randomBytes(4).toString("hex").toUpperCase();
const item = { sku, name: "靛蓝墨水 <BL-07>", minimum: 7 };
const moves = "/api/items/" + sku + "/moves";

const browser = await chromium.launch();
try {
  const page = await browser.newPage({
    viewport: { width: 1280, height: 850 }, serviceWorkers: "block",
  });
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.context().routeWebSocket("**/*", socket => socket.close());
  await page.context().route("**/*", route =>
    new URL(route.request().url()).origin === origin ? route.continue() : route.abort());

  async function submit(button, path, body, status, stock) {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === origin + path && r.request().method() === "POST"),
      page.locator(button).click(),
    ]);
    assert.deepEqual(response.request().postDataJSON(), body);
    assert.equal(response.status(), status, "POST " + path);
    if (response.ok()) {
      const result = await response.json();
      for (const [field, value] of Object.entries({ ...item, stock })) {
        assert.equal(result[field], value, "Unexpected " + field + " after POST " + path);
      }
    }
  }

  async function read(path) {
    const response = await page.request.get(origin + path, { maxRedirects: 0 });
    assert.equal(response.status(), 200, "GET " + path);
    const data = await response.json();
    assert.ok(Array.isArray(data), "Expected list from " + path);
    return data;
  }

  async function waitForQuantity(selector, value) {
    // Table cells have no separator in textContent. Use the visible, delimited text.
    await page.waitForFunction(([selector, value]) => {
      const numbers = document.querySelector(selector)?.innerText.match(/\d+/g) ?? [];
      return numbers.includes(String(value));
    }, [selector, value]);
  }

  async function move(delta, stock) {
    await page.locator("#move-sku").fill(sku);
    await page.locator("#delta").fill(String(delta));
    await submit("#apply", moves, { delta }, stock === undefined ? 409 : 200, stock);
    if (stock === undefined) {
      // A failed write can trigger follow-up GETs. Wait until those finish so
      // the error cannot just flash briefly, or a stale GET satisfy the reload.
      await page.waitForLoadState("networkidle");
      const error = page.locator("#error");
      assert.ok(await error.isVisible(), "Stock error disappeared after background refresh");
      const message = await error.innerText();
      assert.match(message, /库存|余量|不足|超卖|超额/, "Expected an insufficient-stock message");
      assert.doesNotMatch(message, /网络错误|网络异常|连接失败/);
      return;
    }
    // The UI may format negative quantities as positive values next to an outbound label.
    await waitForQuantity("#history", Math.abs(delta));
  }

  const low = page.locator("#low");
  async function waitForItem(expected) {
    // A client-side filter may hide existing rows instead of removing them.
    await page.waitForFunction(({ sku, name, expected }) => {
      const list = document.querySelector("#items");
      const text = list?.getClientRects().length ? list.innerText : "";
      return expected ? text.includes(sku) && text.includes(name) : !text.includes(sku);
    }, { ...item, expected });
  }

  async function checkLow(expected) {
    await low.check();
    await waitForItem(expected);
    const filtered = await read("/api/items?low=true");
    assert.equal(filtered.some(row => row.sku === sku), expected);
  }

  await page.goto(origin + "/");
  for (const [id, value] of Object.entries(item)) await page.locator("#" + id).fill(String(value));
  await submit("#create", "/api/items", item, 201, 0);
  await waitForItem(true);
  await move(23, 23);
  await waitForQuantity("#items", 23);
  await page.screenshot({ path: join(root, "desktop.png"), fullPage: true });

  await page.setViewportSize({ width: 390, height: 844 });
  await checkLow(false);
  // Hold an unfiltered response while the user switches back. Neither a
  // dropped filter change nor a late, stale response should reveal the SKU.
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const delayList = async route => {
    await gate;
    await route.continue();
  };
  await page.route(origin + "/api/items", delayList);
  try {
    await low.uncheck();
    if (await low.isEnabled()) await low.check();
  } finally {
    release();
  }
  await page.waitForLoadState("networkidle");
  await page.unroute(origin + "/api/items", delayList);
  await checkLow(false);
  // Keep the filter active. The withdrawal must make the previously hidden item reappear.
  await move(-16, 7);
  await checkLow(true); // Exactly at the minimum must count as low.
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Mobile page overflows");
  await page.screenshot({ path: join(root, "mobile.png"), fullPage: true });
  await move(-8); // Insufficient stock must not change either balance or ledger.
  // Observe requests before reload. Waiting for framenavigated first can miss
  // a fast inline fetch, while matching only responses can pick up a stale GET.
  let reloading = false;
  const [request] = await Promise.all([
    page.waitForRequest(r => {
      if (r.isNavigationRequest() && r.frame() === page.mainFrame()) reloading = true;
      return reloading && r.method() === "GET" && new URL(r.url()).pathname === "/api/items";
    }),
    page.reload(),
  ]);
  const response = await request.response();
  assert.ok(response, "Inventory request after reload did not receive a response");
  assert.equal(response.status(), 200);
  assert.equal((await response.json()).find(row => row.sku === sku)?.stock, 7);
  await waitForItem(true);
  const history = await read(moves);
  assert.deepEqual(history.map(({ delta, balance }) => [delta, balance]), [[-16, 7], [23, 23]]);
  assert.deepEqual(errors, []);
  console.log("Chromium inventory verified", sku, "0 → 23 → 7, low stock, 409, reload and ledger");
} finally {
  await browser.close();
}

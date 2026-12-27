// Extra checks specific to the reviewed example. Never run this on a user's ledger.
import assert from "node:assert/strict";
import { realpath } from "node:fs/promises";
import { join } from "node:path";
import { browserType } from "../e2e/browser.mjs";

const [directory, address, ...extra] = process.argv.slice(2);
if (!directory || !/^http:\/\/127\.0\.0\.1:\d{1,5}\/?$/.test(address) || extra.length) {
  throw new Error("Usage: node check-fulfillment-ux.mjs <directory> <http://127.0.0.1:port>");
}
const root = await realpath(directory);
const origin = new URL(address).origin;
const dashboard = origin + "/api/dashboard";
const id = browserType.name() === "webkit" ? "UXW" : "UXC";
const sku = id + "CANVASPRO2026", order = id + "00527";
const receipt = { ref: id + "IN042", sku, qty: 8 };

const browser = await browserType.launch();
try {
  const page = await browser.newPage({
    viewport: { width: 320, height: 740 }, colorScheme: "dark", serviceWorkers: "block",
  });
  page.setDefaultTimeout(10000);
  const errors = [];
  let expectedPost, failRead = false;
  page.on("pageerror", error => errors.push(error.message));
  await page.context().routeWebSocket("**/*", socket => {
    errors.push("Unexpected WebSocket");
    return socket.close();
  });
  await page.context().route("**/*", async route => {
    const request = route.request();
    let interrupt = false;
    try {
      assert.equal(new URL(request.url()).origin, origin, "External request");
      if (request.method() === "POST") {
        assert.equal(request.url(), expectedPost?.url, "Unexpected or duplicate POST");
        if (expectedPost.body) assert.deepEqual(request.postDataJSON(), expectedPost.body);
        interrupt = expectedPost.interrupt;
        expectedPost = undefined;
      } else {
        assert.equal(request.method(), "GET");
        if (failRead && request.url() === dashboard) {
          failRead = false;
          return route.fulfill({ status: 503, json: { detail: "temporarily unavailable" } });
        }
      }
      const response = await route.fetch({ maxRedirects: 0 });
      assert.ok(response.ok(), "Unexpected HTTP " + response.status());
      if (interrupt) failRead = true;
      return route.fulfill({ response });
    } catch (error) {
      errors.push(error.message);
      return route.abort();
    }
  });
  const field = selector => page.locator(selector);
  async function checkWidth(width) {
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Overflow at " + width);
  }
  async function snapshot(action, status = 200) {
    const [reply] = await Promise.all([page.waitForResponse(dashboard), action()]).catch(error => {
      assert.deepEqual(errors, []);
      throw error;
    });
    assert.equal(reply.status(), status);
    assert.deepEqual(errors, []);
    return reply.json();
  }
  async function write(selector, path, body, status, interrupt = false) {
    const url = origin + "/api/" + path;
    expectedPost = { url, body, interrupt };
    const [reply, data] = await Promise.all([
      page.waitForResponse(r => r.url() === url && r.request().method() === "POST"),
      snapshot(() => interrupt
        ? field(selector).evaluate(button => { button.click(); button.click(); })
        : field(selector).click(), interrupt ? 503 : 200),
    ]);
    assert.equal(reply.status(), status, "POST " + path);
    return data;
  }
  function checkStock(data, on_hand, reserved) {
    assert.deepEqual(data.stock.filter(row => row.sku === sku), [
      { sku, on_hand, reserved, available: on_hand - reserved },
    ]);
  }

  const initial = await snapshot(() => page.goto(origin));
  assert.ok(!initial.stock.some(row => row.sku === sku), "Use a fresh test ledger");
  const lines = field("#lines .line");
  for (let i = 1; i < 8; i++) await field("#add-line").click();
  assert.equal(await lines.count(), 8);
  await checkWidth(320);
  assert.ok(await field("#add-line").isDisabled());
  assert.deepEqual(await field('input:not([type="hidden"])').evaluateAll(inputs => inputs
    .filter(input => ![...input.labels].some(label => label.textContent.trim()))
    .map(input => input.id)), [], "Missing input labels");
  for (let i = 7; i > 0; i--) {
    await lines.last().locator("button.remove").press("Enter");
    assert.equal(await lines.count(), i);
    await field("#lines :focus, #add-line:focus").waitFor();
  }

  async function fillReceipt(ref, qty) {
    await field("#receipt-ref").fill(ref);
    await field("#receipt-sku").fill(sku);
    await field("#receipt-qty").fill(qty);
  }
  for (const [ref, qty, invalid] of [["bad", "8", "ref"], [receipt.ref, "1.5", "qty"]]) {
    await fillReceipt(ref, qty);
    await field("#receive").click();
    await field("#receipt-" + invalid + ":focus").waitFor();
    const error = field("#error").filter({ hasText: /[\u4e00-\u9fff]/ });
    await error.waitFor();
    assert.doesNotMatch(await error.innerText(), /"(detail|msg|loc|input)"\s*:/);
    assert.deepEqual(errors, []);
  }
  // Two immediate clicks, one durable write, a lost refresh, then a read-only retry.
  await fillReceipt(receipt.ref, "8");
  await write("#receive", "receipts", receipt, 201, true);
  await field("#error").filter({ hasText: "已提交" }).waitFor();
  checkStock(await snapshot(() => field("#refresh").click()), 8, 0);
  await field("#stock tr").filter({ hasText: sku }).waitFor();
  await field("#error").filter({ hasText: /\S/ }).waitFor({ state: "hidden" });
  await fillReceipt(receipt.ref, "8");
  checkStock(await write("#receive", "receipts", receipt, 200), 8, 0);
  await field("#success").filter({ hasText: "未重复" }).waitFor();

  await field("#stock-search").fill(sku.toLowerCase());
  assert.equal(await field("#stock tbody tr").count(), 1);
  await field("#out-of-stock").check();
  assert.equal(await field("#stock tbody tr").count(), 0);
  await field("#stock-message button").click();
  assert.equal(await field("#stock-search").inputValue(), "");
  await field("#stock .sku-link").filter({ hasText: sku }).click();
  assert.equal(await lines.locator("input.sku").inputValue(), sku);
  await lines.locator("input.qty:focus").waitFor();
  await field("#order-ref").fill(order);
  await lines.locator("input.qty").fill("6");
  const reserved = await write("#reserve", "orders", { ref: order, items: [{ sku, qty: 6 }] }, 201);
  checkStock(reserved, 8, 6);
  const card = field('[data-order="' + order + '"]');
  const cards = field("#orders [data-order]:visible"), search = field("#order-search");
  await card.waitFor();
  await field("#success button").click();
  assert.equal(await search.inputValue(), order);
  for (const query of [order.toLowerCase(), sku]) {
    await search.fill(query);
    await card.waitFor();
    assert.equal(await cards.count(), 1);
  }
  await field('[data-filter="pending"]').click();
  assert.ok(await card.isVisible());
  await field('[data-filter="shipped"]').click();
  await card.waitFor({ state: "hidden" });
  assert.equal(await cards.count(), 0);
  await field("#clear-filter").click();
  assert.equal(await search.inputValue(), "");
  assert.equal(await field('[data-filter="all"]').getAttribute("aria-pressed"), "true");
  assert.equal(await cards.count(), reserved.orders.length);
  assert.ok(!(await field("#clear-filter").isVisible()));

  checkStock(await write('[data-ship="' + order + '"]', "orders/" + order + "/ship", null, 200), 2, 0);
  async function prepareReturn(remaining) {
    await card.locator(".refund-item").click();
    await field("#return-ref:focus").waitFor();
    assert.equal(await field("#return-order").inputValue(), order);
    assert.equal(await field("#return-sku").inputValue(), sku);
    assert.equal(await field("#return-qty").inputValue(), String(remaining));
  }
  await prepareReturn(6);
  const refund = { ref: id + "RT1", order, sku, qty: 2 };
  await field("#return-ref").fill(refund.ref);
  await field("#return-qty").fill("2");
  checkStock(await write("#refund", "returns", refund, 201), 4, 0);
  await card.filter({ hasText: "部分退货" }).waitFor();
  await search.fill(refund.ref.toLowerCase());
  assert.equal(await cards.count(), 1);
  await card.waitFor();
  await field("#returns .return-row").filter({ hasText: refund.ref }).locator("button").click();
  assert.equal(await search.inputValue(), order);
  await field('[data-order="' + order + '"]:focus').waitFor();
  await prepareReturn(4);
  for (const width of [320, 360, 380, 381, 390, 430, 540, 700, 701, 768, 900, 901, 1024, 1040, 1041, 1280, 1440]) {
    if (width === 701) await page.emulateMedia({ colorScheme: "light" });
    await page.setViewportSize({ width, height: 1050 });
    await checkWidth(width);
  }
  await search.fill(order);
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: join(root, "ux.png") });
  assert.deepEqual(errors, []);
  console.log(browserType.name(), "verified labels, keyboard edits, validation, refresh recovery, replay, search, assisted returns and 17 widths");
} finally {
  await browser.close();
}

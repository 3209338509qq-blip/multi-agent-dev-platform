// Only the delivered UI writes data. Independent GETs verify every transition.
import assert from "node:assert/strict";
import { realpath } from "node:fs/promises";
import { join } from "node:path";
import { browserType } from "../e2e/browser.mjs";

const [directory, address, ...extra] = process.argv.slice(2);
if (!directory || !/^http:\/\/127\.0\.0\.1:\d{1,5}\/?$/.test(address) || extra.length) {
  throw new Error("Usage: node check-fulfillment.mjs <directory> <http://127.0.0.1:port>");
}
const root = await realpath(directory);
const origin = new URL(address).origin;
const labels = { pending: "待发货", shipped: "已发货", cancelled: "已取消", partial: "部分退货", returned: "全部退货" };
const prefix = browserType.name() === "webkit" ? "UIW" : "UIC";

// This function runs in the page. Match values within a visible record, whether
// the renderer uses a table, a list, or a stack of cards on narrow screens.
function visibleState({ stock, orders, returns, labels }) {
  const visible = el => el instanceof HTMLElement && el.getClientRects().length &&
    getComputedStyle(el).visibility === "visible";
  const all = (parent, selector) => [...parent.querySelectorAll(selector)].filter(visible);
  const stocks = document.querySelector("#stock"), sales = document.querySelector("#orders");
  const refunds = document.querySelector("#returns");
  if (!stocks || !sales || !refunds) return false;

  // Earlier API checks leave A, A1 and 16-character codes ending in a digit.
  // Match whole codes and never count an identifier's digits as quantities.
  const code = /[A-Z][A-Z0-9]*/g;
  const codes = text => text.match(code) ?? [];
  const numbers = text => (text.replace(code, " ").replace(/(\d)[,，](?=\d{3}(?!\d))/g, "$1")
    .match(/-?\d+/g) ?? []).map(Number);
  function record(parent, key, keys, matches, inline = false) {
    return [parent, ...all(parent, "*")].some(el => {
      // Use a table's actual row, not a joined text copy that has lost its headers.
      if (!visible(el) || el.querySelector("tr")) return false;
      const text = el.innerText;
      const ids = codes(text);
      if (!ids.includes(key)) return false;
      const others = keys.filter(other => other !== key && ids.includes(other));
      if (!others.length && (parent !== el || inline)) return matches(text, el);
      if (inline && !el.children.length) {
        // Some renderers put all line items in a single text node.
        const tokens = [...text.matchAll(code)].filter(token => keys.includes(token[0]));
        const i = tokens.findIndex(token => token[0] === key);
        return matches(text.slice(tokens[i].index, tokens[i + 1]?.index), el);
      }
      return text.split("\n").some(value => codes(value).includes(key) &&
        !others.some(other => codes(value).includes(other)) && matches(value, el));
    });
  }

  for (const item of stock) {
    const balances = { 在库: item.on_hand, 预留: item.reserved, 可用: item.available };
    if (!record(stocks, item.sku, stock.map(row => row.sku), (text, row) => {
      const header = row.closest("table")?.tHead?.rows[0];
      if (header && row.cells?.length === header.cells.length) {
        const columns = Object.keys(balances).map(key => [...header.cells].findIndex(c => c.innerText.includes(key)));
        if (!columns.includes(-1)) return columns.every((i, n) => visible(row.cells[i]) &&
          numbers(row.cells[i].innerText)[0] === Object.values(balances)[n]);
      }
      const values = numbers(text), names = text.match(/在库|预留|可用/g) ?? [];
      if (values.length !== 3) return false;
      return names.length === 3 && new Set(names).size === 3
        ? names.every((name, index) => balances[name] === values[index])
        : Object.values(balances).every((value, index) => values[index] === value);
    })) return false;
  }

  const cards = all(sales, "[data-order]");
  if (cards.length !== orders.length) return false;
  for (const order of orders) {
    const card = cards.find(row => row.dataset.order === order.ref);
    if (!card || !codes(card.innerText).includes(order.ref) || !card.innerText.includes(labels[order.status])) return false;
    for (const action of ["ship", "cancel"]) {
      const controls = all(card, "button[data-" + action + "]:enabled");
      if (controls.length !== (order.status === "pending" ? 1 : 0) ||
          controls.some(button => button.dataset[action] !== order.ref)) return false;
    }
    for (const { sku, qty, returned } of order.items) {
      if (!record(card, sku, order.items.map(item => item.sku), text => {
        const values = numbers(text);
        const marked = text.match(/已退(?:货)?(?:数量|量)?[：:\s]*(\d+)/);
        if (marked && Number(marked[1]) !== returned) return false;
        return values.includes(qty) && values.includes(returned) &&
          (qty !== returned || values.filter(n => n === qty).length >= 2);
      }, true)) return false;
    }
  }
  // A1 is both an order number and one of its return numbers. Other returns
  // referencing that order may legitimately contain A1 in their own row.
  return returns.every(({ ref, order, sku, qty }) =>
    record(refunds, ref, returns.map(item => item.ref).filter(id => id !== order), text => {
      const ids = codes(text);
      return ids.includes(sku) && ids.filter(id => id === order).length >= (order === ref ? 2 : 1)
        && numbers(text).includes(qty);
    }));
}

const browser = await browserType.launch();
try {
  const page = await browser.newPage({ serviceWorkers: "block" });
  page.setDefaultTimeout(10000);
  const errors = [];
  const pending = new Set(), reads = new Set();
  let allowedWrite;
  // Observe page traffic only. The independent API checks below must not count
  // as a refresh by the application, even when the visible values didn't change.
  page.on("request", request => {
    if (request.isNavigationRequest()) reads.clear();
    if (new URL(request.url()).pathname.startsWith("/api/")) pending.add(request);
  });
  page.on("response", response => {
    const request = response.request();
    if (request.method() === "POST") reads.clear();
    if (request.method() === "GET" && response.status() === 200) reads.add(new URL(response.url()).pathname);
  });
  page.on("requestfinished", request => pending.delete(request));
  page.on("requestfailed", request => {
    if (pending.delete(request)) errors.push("Failed API request: " + new URL(request.url()).pathname);
  });
  page.on("pageerror", error => errors.push(error.message));
  page.on("dialog", async dialog => {
    errors.push("Unexpected " + dialog.type() + " dialog");
    await dialog.dismiss();
  });
  await page.context().routeWebSocket("**/*", socket => {
    errors.push("Unexpected WebSocket");
    return socket.close();
  });
  await page.context().route("**/*", async route => {
    const request = route.request(), url = new URL(request.url());
    if (url.origin !== origin) {
      errors.push("External resource requested");
      return route.abort();
    }
    if (!["GET", "HEAD"].includes(request.method())) {
      if (request.method() !== "POST" || url.pathname !== allowedWrite?.path) {
        errors.push("Unexpected or duplicate write");
        return route.abort();
      }
      allowedWrite.request = request;
      allowedWrite = undefined;
    }
    const response = await route.fetch({ maxRedirects: 0 });
    if (response.status() >= 300 && response.status() < 400) {
      errors.push("Unexpected redirect");
      return route.abort();
    }
    return route.fulfill({ response });
  });

  async function read(path) {
    const response = await page.request.get(origin + "/api/" + path, { maxRedirects: 0 });
    assert.equal(response.status(), 200, "GET " + path);
    const rows = await response.json();
    assert.ok(Array.isArray(rows));
    return rows;
  }
  const sorted = rows => rows.slice().sort((a, b) => a.sku.localeCompare(b.sku));
  async function readState() {
    const [stock, orders, returns] = await Promise.all(["stock", "orders", "returns"].map(read));
    return {
      stock: sorted(stock.map(({ sku, on_hand, reserved, available }) => ({ sku, on_hand, reserved, available }))),
      orders: orders.map(({ ref, status, items }) => ({
        ref, status, items: items.map(({ sku, qty, returned }) => ({ sku, qty, returned })),
      })),
      returns: returns.map(({ ref, order, sku, qty }) => ({ ref, order, sku, qty })),
    };
  }
  // The API acceptance records must already be visible on the first visit.
  const previous = await readState();
  const stock = [], orders = [], returns = [];
  async function check(step, refresh = true) {
    const deadline = performance.now() + 10000;
    // Let response handlers schedule follow-up reads and render the final state,
    // including any background refresh triggered by a rejected operation.
    for (;;) {
      await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
      assert.deepEqual(errors, []);
      if (!pending.size && (!refresh || reads.has("/api/dashboard") ||
          ["stock", "orders", "returns"].every(name => reads.has("/api/" + name)))) break;
      assert.ok(performance.now() < deadline, "Incomplete refresh after " + step + ": " + [...reads].join(", "));
    }
    const expected = {
      stock: sorted([...stock, ...previous.stock]), orders: [...orders, ...previous.orders],
      returns: [...returns, ...previous.returns],
    };
    assert.deepEqual(await readState(), expected, "Inventory, order or return mismatch after " + step);
    await page.waitForFunction(visibleState, { ...expected, labels }).catch(cause => {
      throw new Error("Visible lists did not reflect " + step + ": " + JSON.stringify(expected), { cause });
    });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Page overflows after " + step);
    assert.deepEqual(errors, []);
  }

  async function fill(fields) {
    for (const [id, value] of Object.entries(fields)) await page.locator("#" + id).fill(String(value));
  }
  async function submit(selector, path, body) {
    allowedWrite = { path: "/api/" + path };
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === origin + "/api/" + path && r.request().method() === "POST"),
      page.locator(selector).click(),
    ]);
    assert.equal(response.status(), body ? 201 : 200, "POST " + path);
    if (body) assert.deepEqual(response.request().postDataJSON(), body);
  }
  async function reject(selector, reason, list, body) {
    const attempt = { path: "/api/" + list };
    allowedWrite = attempt;
    await page.locator(selector).click();
    const message = page.locator("#error").filter({ hasText: reason });
    await message.waitFor();
    allowedWrite = undefined; // A client may also reject using freshly loaded stock.
    await check(reason, false);
    if (attempt.request) {
      const response = await attempt.request.response();
      assert.deepEqual(attempt.request.postDataJSON(), body);
      assert.equal(response.status(), 409, "POST " + list);
      assert.equal((await response.json()).detail, reason);
    }
    assert.ok(await message.isVisible(), "Error disappeared before the next action: " + reason);
    assert.equal((await message.innerText()).trim(), reason);
    assert.ok(!(await page.locator("#" + list).innerText()).includes(body.ref), "Rejected record is visible");
    return message;
  }
  const lines = page.locator("#lines .line");
  async function setLine(i, sku, qty) {
    await lines.nth(i).locator("input.sku").fill(sku);
    await lines.nth(i).locator("input.qty").fill(String(qty));
  }
  async function prepareOrder({ ref, items }, exerciseRemoval = false) {
    await fill({ "order-ref": ref });
    const count = await lines.count();
    assert.ok(count === 1 || count === 2);
    await setLine(0, items[0].sku, items[0].qty);
    if (count === 1) await page.locator("#add-line").click();
    if (exerciseRemoval) {
      await setLine(1, prefix + "DROP", 7);
      await page.locator("#add-line").click();
    }
    await setLine(exerciseRemoval ? 2 : 1, items[1].sku, items[1].qty);
    if (exerciseRemoval) {
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Line editor overflows");
      await lines.nth(1).locator("button.remove").click();
      await lines.nth(2).waitFor({ state: "detached" });
    }
    assert.equal(await lines.count(), 2);
  }

  for (const [width, height, file, code] of [[1280, 850, "desktop", "D"], [390, 844, "mobile", "M"]]) {
    const id = prefix + code;
    await page.setViewportSize({ width, height });
    await page.goto(origin + "/");
    await check("initial load at " + width);
    assert.equal(await lines.count(), 1);
    const a = id + "A", b = id + "B";
    const balance = (sku, on_hand, reserved) => ({ sku, on_hand, reserved, available: on_hand - reserved });
    for (const [sku, qty] of [[a, 10], [b, 4]]) {
      const ref = sku + "IN";
      await fill({ "receipt-ref": ref, "receipt-sku": sku, "receipt-qty": qty });
      await submit("#receive", "receipts", { ref, sku, qty });
      stock.push(balance(sku, qty, 0));
      await check("receipt " + ref);
    }
    const [first, second] = stock.slice(-2);
    const items = (x, y) => [{ sku: a, qty: x }, { sku: b, qty: y }];
    async function reserve(ref, rows, exerciseRemoval = false) {
      const body = { ref, items: rows };
      await prepareOrder(body, exerciseRemoval);
      await submit("#reserve", "orders", body);
      const order = { ref, status: "pending", items: rows.map(row => ({ ...row, returned: 0 })) };
      orders.unshift(order);
      for (const [index, item] of rows.entries()) {
        const row = [first, second][index];
        row.reserved += item.qty;
        row.available -= item.qty;
      }
      await check("reservation " + ref);
      return order;
    }
    const sale = await reserve(id + "SALE", items(6, 3), true);
    const otherRef = id + "HOLD";
    // The first item fits. The second exceeds available stock, but not physical stock.
    const oversized = { ref: otherRef, items: items(2, 2) };
    await prepareOrder(oversized);
    const shortage = await reject("#reserve", "可用库存不足", "orders", oversized);
    const hold = await reserve(otherRef, items(2, 1));
    assert.ok(!await shortage.isVisible(), "Stock error persisted after corrected submission");

    await submit('#orders button[data-ship="' + sale.ref + '"]:visible', "orders/" + sale.ref + "/ship");
    sale.status = "shipped";
    Object.assign(first, balance(a, 4, 2));
    Object.assign(second, balance(b, 1, 1));
    await check("shipment with another order pending");

    async function prepareReturn({ ref, sku, qty }) {
      await fill({ "return-ref": ref, "return-order": sale.ref, "return-sku": sku, "return-qty": qty });
    }
    async function refund(ref, index, qty, status) {
      const item = sale.items[index], row = [first, second][index];
      const body = { ref, order: sale.ref, sku: item.sku, qty };
      await prepareReturn(body);
      await submit("#refund", "returns", body);
      returns.unshift(body);
      item.returned += qty;
      sale.status = status;
      row.on_hand += qty;
      row.available += qty;
      await check("return " + ref);
    }
    await refund(id + "RA", 0, 2, "partial");
    const retry = { ref: id + "RB", order: sale.ref, sku: a, qty: 5 };
    await prepareReturn(retry);
    const over = await reject("#refund", "超过可退数量", "returns", retry);
    await refund(retry.ref, 0, 4, "partial");
    assert.ok(!await over.isVisible(), "Return error persisted after corrected submission");
    await submit('#orders button[data-cancel="' + hold.ref + '"]:visible', "orders/" + hold.ref + "/cancel");
    hold.status = "cancelled";
    Object.assign(first, balance(a, 10, 0));
    Object.assign(second, balance(b, 1, 0));
    await check("cancellation after partial returns");
    await refund(id + "RC", 1, 3, "returned");
    await page.reload();
    await check("reload at " + width);
    await page.screenshot({ path: join(root, file + ".png"), fullPage: true });
  }
  console.log(browserType.name(), "verified multi-line reservations, rollback, shipping, cancellation, partial and full returns, over-return and reload at 1280px and 390px");
} finally {
  await browser.close();
}

// Run both workflows against the delivered page, through its published Compose gateway.
import assert from "node:assert/strict";
import { realpath } from "node:fs/promises";
import { join } from "node:path";
import { browserType } from "../e2e/browser.mjs";

const [directory, address, ...extra] = process.argv.slice(2);
if (!directory || !/^http:\/\/127\.0\.0\.1:\d{1,5}\/?$/.test(address) || extra.length) {
  throw new Error("Usage: node check-transfer.mjs <directory> <http://127.0.0.1:port>");
}
const root = await realpath(directory);
const origin = new URL(address).origin;
const labels = { pending: "待收货", received: "已收货", cancelled: "已撤销" };
const browser = await browserType.launch();
try {
  const page = await browser.newPage({ serviceWorkers: "block" });
  page.setDefaultTimeout(10000);
  const errors = [];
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
    if (new URL(route.request().url()).origin !== origin) {
      errors.push("External resource requested");
      return route.abort();
    }
    const response = await route.fetch({ maxRedirects: 0 });
    if (response.status() >= 300 && response.status() < 400) {
      errors.push("Unexpected redirect");
      return route.abort();
    }
    return route.fulfill({ response });
  });

  async function read(path) {
    const response = await page.request.get(origin + path, { maxRedirects: 0 });
    assert.equal(response.status(), 200, "GET " + path);
    const rows = await response.json();
    assert.ok(Array.isArray(rows), "Expected list from " + path);
    return rows;
  }

  // Preserve the records the API tests created. Project only contracted fields.
  const byKey = row => row.warehouse + "/" + row.sku;
  const sorted = rows => rows.slice().sort((a, b) => byKey(a).localeCompare(byKey(b)));
  const readStock = async () => (await read("/api/stock")).map(({ warehouse, sku, on_hand, reserved, available }) =>
    ({ warehouse, sku, on_hand, reserved, available }));
  const readTransfers = async () => (await read("/api/transfers")).map(({ ref, source, target, sku, qty, status }) =>
    ({ ref, source, target, sku, qty, status }));
  const stock = await readStock(), transfers = await readTransfers();

  async function check() {
    assert.deepEqual(sorted(await readStock()), sorted(stock));
    assert.deepEqual(await readTransfers(), transfers);
    // Match each record in its own visible row. Accept cards as well as table cells.
    await page.waitForFunction(({ stock, transfers, labels }) => {
      const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === "visible";
      const rows = selector => [...document.querySelectorAll(selector + " *")].filter(el =>
        el instanceof HTMLElement && visible(el));
      const balances = rows("#stock"), orders = rows("#transfers");
      const numericText = el => el.innerText.replace(/(\d)[,，](?=\d{3}(?!\d))/g, "$1");
      const stocksMatch = stock.every(item => balances.some(row => {
        const text = numericText(row);
        if (!text.includes(item.warehouse) || !text.includes(item.sku)) return false;
        if (stock.some(other => other !== item && text.includes(other.warehouse) && text.includes(other.sku))) return false;
        // Our codes have no digits. Count repeated balances, and never borrow a
        // missing number from the next row. Use header/card labels when present.
        const values = { 在库: item.on_hand, 预留: item.reserved, 可用: item.available };
        const header = row.closest("table")?.tHead?.rows[0];
        if (header && row.cells?.length === header.cells.length) {
          const indexes = Object.keys(values).map(key => [...header.cells].findIndex(cell => cell.innerText.includes(key)));
          if (!indexes.includes(-1)) return indexes.every((i, n) =>
            visible(row.cells[i]) && numericText(row.cells[i]).match(/-?\d+/)?.[0] === String(Object.values(values)[n]));
        }
        const numbers = text.match(/-?\d+/g)?.map(Number);
        if (numbers?.length !== 3) return false;
        const names = text.match(/在库|预留|可用/g) ?? [];
        if (names.length === 3 && new Set(names).size === 3) {
          return names.every((name, index) => values[name] === numbers[index]);
        }
        return Object.values(values).every((value, i) => value === numbers[i]);
      }));
      return stocksMatch && transfers.every(({ ref, status }) => {
        const controls = ["receive", "cancel"].map(action =>
          [...document.querySelectorAll('#transfers button[data-' + action + '="' + ref + '"]:enabled')].filter(visible));
        if (controls.some(group => group.length !== (status === "pending" ? 1 : 0))) return false;
        return orders.some(row => row.innerText.includes(ref) && row.innerText.includes(labels[status]) &&
          !transfers.some(other => other.ref !== ref && row.innerText.includes(other.ref)) &&
          controls.flat().every(button => row.contains(button)));
      });
    }, { stock, transfers, labels }).catch(cause => {
      throw new Error("Visible balances or orders did not match " + JSON.stringify({ stock, transfers }), { cause });
    });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Page overflows");
    assert.deepEqual(errors, []);
  }

  async function submit(selector, path, body) {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === origin + path && r.request().method() === "POST"),
      page.locator(selector).click(),
    ]);
    assert.equal(response.status(), body ? 201 : 200, "POST " + path);
    if (body) assert.deepEqual(response.request().postDataJSON(), body);
  }

  async function fill(values) {
    for (const [id, value] of Object.entries(values)) await page.locator("#" + id).fill(String(value));
  }

  for (const [prefix, width, height, file] of [["UID", 1280, 850, "desktop"], ["UIM", 390, 844, "mobile"]]) {
    await page.setViewportSize({ width, height });
    await page.goto(origin + "/", { waitUntil: "networkidle" });
    await check();
    const source = prefix + "A", target = prefix + "B", sku = prefix + "K";
    const receipt = { ref: prefix + "R", warehouse: source, sku, qty: 27 };
    await fill({ "receipt-ref": receipt.ref, warehouse: source, "receipt-sku": sku, "receipt-qty": receipt.qty });
    await submit("#add", "/api/receipts", receipt);
    const balance = { warehouse: source, sku, on_hand: 27, reserved: 0, available: 27 };
    stock.push(balance);
    await check();

    async function reserve(ref, qty) {
      const body = { ref, source, target, sku, qty };
      await fill(body);
      await submit("#reserve", "/api/transfers", body);
      const order = { ...body, status: "pending" };
      transfers.unshift(order);
      balance.reserved += qty;
      balance.available -= qty;
      await check();
      return order;
    }
    const first = await reserve(prefix + "X", 11);
    const second = await reserve(prefix + "Y", 7);
    // Ten is less than physical stock but greater than the nine available.
    const rejected = prefix + "Z";
    await fill({ ref: rejected, source, target, sku, qty: 10 });
    await page.locator("#reserve").click();
    const message = page.locator("#error").filter({ hasText: "可用库存不足" });
    await message.waitFor();
    // A completed navigation's networkidle does not cover a later failed write.
    // Require the explanation to remain visible while background reads can settle.
    await page.waitForTimeout(500);
    await check();
    assert.ok(await message.isVisible(), "Insufficient-stock explanation disappeared after refresh");
    assert.ok(!(await page.locator("#transfers").innerText()).includes(rejected), "Rejected transfer is visible");

    await submit('button[data-receive="' + first.ref + '"]', "/api/transfers/" + first.ref + "/receive");
    first.status = "received";
    Object.assign(balance, { on_hand: 16, reserved: 7, available: 9 });
    stock.push({ warehouse: target, sku, on_hand: 11, reserved: 0, available: 11 });
    await check();
    assert.ok(!(await message.isVisible()), "Old stock error still visible after successful receipt");
    await submit('button[data-cancel="' + second.ref + '"]', "/api/transfers/" + second.ref + "/cancel");
    second.status = "cancelled";
    Object.assign(balance, { reserved: 0, available: 16 });
    await check();
    await page.reload({ waitUntil: "networkidle" });
    await check();
    await page.screenshot({ path: join(root, file + ".png"), fullPage: true });
  }
  console.log(browserType.name(), "verified receipts, overlapping reservations, stock errors, receive, cancel and reload at 1280px and 390px");
} finally {
  await browser.close();
}

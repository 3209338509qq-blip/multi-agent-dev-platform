// A read from one form can arrive after a second form has already settled an order.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { browserType } from "./browser.mjs";

const source = process.env.MADP_RAIL_PAGE || new URL("../../examples/rail/src/frontend/index.html", import.meta.url);
// The example uses crypto.randomUUID, as it would on a secure loopback origin.
const origin = "https://rail.test";
const leg = { train: "G1", seat: "B1", start: 1, end: 2 };
const held = { ref: "O1", legs: [leg], status: "held", version: 0, charged: 0, refunded: 0, net: 0,
  tickets: [{ ...leg, price: 500, state: "locked" }] };
const paid = { ...held, status: "paid", version: 1, charged: 500, net: 500,
  tickets: [{ ...leg, price: 500, state: "valid" }] };

async function checkRefresh(browser, html, lateError) {
  const page = await browser.newPage({ serviceWorkers: "block", acceptDownloads: false });
  page.setDefaultTimeout(6000);
  const errors = [], writes = [];
  const trains = [{ code: "G1", rate: 500 }];
  let order = held, release, delayed;
  const gate = new Promise(resolve => { release = resolve; });
  page.on("pageerror", error => errors.push(error.message));
  await page.context().routeWebSocket("**/*", socket => socket.close());
  await page.context().route("**/*", async route => {
    const request = route.request();
    const { origin: host, pathname: path } = new URL(request.url());
    if (host !== origin) return route.abort();
    if (request.method() === "GET" && path === "/") {
      return route.fulfill({ body: html, headers: { "content-type": "text/html; charset=utf-8" } });
    }
    if (request.method() === "GET" && path === "/api/desk") {
      const snapshot = { trains: [...trains], orders: [order], actions: [] };
      if (trains.length === 2 && !delayed) {
        delayed = request;
        await gate;
        // A serialized UI must finish its first read before the next gesture.
        if (lateError && order === paid) return route.fulfill({ status: 503, json: { detail: "旧读取失败" } });
      }
      return route.fulfill({ json: snapshot });
    }
    if (request.method() === "POST") {
      writes.push(path);
      if (path === "/api/trains") {
        const train = { code: "G2", rate: 800 };
        try { assert.deepEqual(request.postDataJSON(), train); }
        catch { errors.push("Expected registration of G2 at rate 800"); }
        trains.unshift(train);
        return route.fulfill({ status: 201, json: train });
      }
      if (path === "/api/orders/O1/pay") {
        order = paid;
        return route.fulfill({ json: paid });
      }
    }
    return route.abort();
  });

  try {
    await page.goto(origin);
    const pay = page.locator('[data-pay="O1"]');
    const settled = page.locator('[data-order="O1"]').filter({ hasText: "已收款" });
    await pay.waitFor().catch(error => {
      assert.deepEqual(errors, []);
      throw error;
    });
    await page.locator("#train-code").fill("G2");
    await page.locator("#rate").fill("800");
    const create = page.locator("#create-train");
    await Promise.all([page.waitForRequest("**/api/desk"), create.click()]);
    const serial = !await pay.isVisible() || await pay.isDisabled();
    if (serial) release();
    await pay.click();
    await settled.waitFor();
    assert.ok(delayed, "No post-write ledger refresh");
    release();
    // A UI that cancels the superseded fetch may have no response.
    await (await delayed.response())?.finished();
    await page.locator("#create-train:enabled").waitFor();
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    assert.deepEqual(errors, []);
    assert.deepEqual(writes, ["/api/trains", "/api/orders/O1/pay"]);
    const message = lateError ? "An old read failure hid the paid order" : "An old ledger reopened the paid order";
    assert.ok(await settled.isVisible(), message);
    assert.equal(await pay.isVisible(), false, message);
    assert.equal((await page.locator("#error").innerText()).trim(), "", message);
    return serial;
  } finally {
    release();
    await page.close();
  }
}

test("a late ledger or read error cannot undo a later payment on screen", async t => {
  const html = await readFile(source, "utf8");
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const serial = await checkRefresh(browser, html, false);
  if (serial) t.diagnostic("The page blocks concurrent payments while refreshing");
  else await checkRefresh(browser, html, true);
});

// The example serializes submissions. Exercise both overlapping paths in CI too,
// including a page that guards successful responses but still renders old errors.
test("the refresh check distinguishes obsolete success and failure handlers", async t => {
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const html = `<!doctype html><meta charset="utf-8">
    <input id="train-code"><input id="rate"><button id="create-train">Add</button>
    <div data-order="O1"></div><p id="error"></p>
    <script>
      const order = document.querySelector("[data-order]");
      let latest = 0;
      async function read() {
        const id = ++latest;
        const response = await fetch("/api/desk");
        if (!response.ok) {
          document.querySelector("#error").textContent = "Old error";
          return;
        }
        const desk = await response.json();
        if (id !== latest) return;
        if (desk.orders[0].status === "paid") order.textContent = "已收款";
        else {
          order.innerHTML = '<button data-pay="O1">Pay</button>';
          order.firstChild.onclick = () => fetch("/api/orders/O1/pay", { method: "POST" }).then(read);
        }
      }
      document.querySelector("#create-train").onclick = async function () {
        this.disabled = true;
        await fetch("/api/trains", { method: "POST", body: JSON.stringify({ code: "G2", rate: 800 }) });
        await read();
        this.disabled = false;
      };
      read();
    </script>`;
  assert.equal(await checkRefresh(browser, html, false), false);
  await assert.rejects(checkRefresh(browser, html, true), /old read failure/);
  const unguarded = html.replace("if (id !== latest) return;", "");
  await assert.rejects(checkRefresh(browser, unguarded, false), /old ledger reopened/);
});

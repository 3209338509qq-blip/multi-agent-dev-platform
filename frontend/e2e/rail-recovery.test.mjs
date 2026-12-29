// A delayed, valid-looking snapshot must not reopen a settled booking.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { browserType } from "./browser.mjs";

const pageSource = new URL("../../examples/rail/src/frontend/index.html", import.meta.url);
const leg = { train: "G1", seat: "B1", start: 1, end: 3 };
const trains = [{ code: "G1", rate: 500 }];
const held = { ref: "O1", status: "held", version: 0, charged: 0, refunded: 0, net: 0,
  legs: [leg], tickets: [{ ...leg, price: 1000, state: "locked" }] };
const paid = { ...held, status: "paid", version: 1, charged: 1000, net: 1000,
  tickets: [{ ...leg, price: 1000, state: "valid" }] };
const base = order => ({ trains, orders: [order], actions: [] });

test("payment confirmation and action drafts survive lag, old ledgers and in-flight edits", async t => {
  const [browser, html] = await Promise.all([browserType.launch(), readFile(pageSource, "utf8")]);
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  page.setDefaultTimeout(5000);
  const writes = [], errors = [];
  page.on("pageerror", e => errors.push(e.message));
  let snapshot = base(held);
  const ready = () => page.locator("#refresh:enabled").waitFor();
  const blocked = async () => {
    await ready();
    assert(await page.locator("#error").isVisible());
    assert(await page.locator("#hold").isDisabled());
    assert(await page.locator("#apply").isDisabled());
    assert(await page.locator("#create-train").isDisabled());
  };
  const refresh = async () => { await page.locator("#refresh").click(); await ready(); };
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  t.after(() => release());
  await page.route("**/*", async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    if (path === "/") return route.fulfill({ body: html, contentType: "text/html; charset=utf-8" });
    if (path === "/api/desk") return route.fulfill({ json: snapshot });
    if (request.method() === "POST") writes.push(path);
    if (path === "/api/orders/O1/pay") return route.fulfill({ json: paid });
    if (path === "/api/actions") {
      await gate;
      const change = { ...request.postDataJSON(), delta: 1000 };
      snapshot = { trains, orders: [{ ...paid, version: 2, charged: 2000, net: 2000,
        tickets: [{ ...leg, price: 2000, seat: "A1", state: "valid" }] }], actions: [change] };
      return route.fulfill({ status: 201, json: change });
    }
    return route.abort();
  });
  await page.goto("http://127.0.0.1:18091/");
  await ready();
  await page.locator("[data-pay]").click();
  await blocked();
  assert(await page.locator("[data-pay]").isDisabled());
  await refresh();
  await blocked();
  snapshot = base(paid);
  await refresh();
  assert(await page.locator("#hold").isEnabled());

  for (const stale of [{ trains: [], orders: [], actions: [] }, base(held),
    base({ ...paid, tickets: [{ ...paid.tickets[0], seat: "B2" }] })]) {
    snapshot = stale;
    await refresh();
    await blocked();
    assert.match(await page.locator("#orders").innerText(), /已收款/);
    assert.equal(await page.locator("[data-pay]").count(), 0);
  }
  snapshot = base(paid);
  await refresh();
  await page.locator("[data-handle]").click();
  await page.locator("#train").fill("G1");
  await page.locator("#seat").fill("A1");
  await Promise.all([page.waitForRequest("**/api/actions"), page.locator("#apply").click()]);
  await page.locator("#order-search").fill("O1");
  assert(await page.locator("[data-handle]").isDisabled(), "Filtering must not reopen the action form");
  for (const id of ["kind","order","action-ref","leg","train","seat","version","use-version"]) {
    assert(await page.locator("#" + id).isDisabled(), id + " should not change mid-write");
  }
  release();
  await ready();
  assert.equal(await page.locator("#version").inputValue(), "2");
  const current = snapshot;
  for (const stale of [base(paid), { ...current, actions: [{ ...current.actions[0], seat: "B2" }] }]) {
    snapshot = stale;
    await refresh();
    await blocked();
    assert.match(await page.locator("#orders").innerText(), /A1/);
  }
  assert.deepEqual(writes, ["/api/orders/O1/pay", "/api/actions"]);
  assert.deepEqual(errors, []);
});

// Extra interactions promised by the reviewed cold-chain example. Run on the
// same ledger as the general contract checks, which may have many prior orders.
import assert from "node:assert/strict";
import { realpath, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { browserType } from "../e2e/browser.mjs";
import { deskBrowser } from "./desk-browser.mjs";

const [directory, address, ...extra] = process.argv.slice(2);
if (!directory || !/^http:\/\/127\.0\.0\.1:\d{1,5}\/?$/.test(address) || extra.length) {
  throw new Error("Usage: node check-dispatch-ux.mjs <directory> <http://127.0.0.1:port>");
}
const root = await realpath(directory);
const origin = new URL(address).origin;
const desk = origin + "/api/desk", actions = origin + "/api/actions";
const widths = [320, 360, 375, 390, 430, 520, 521, 640, 740, 741, 768, 980, 981, 1024, 1130, 1131, 1280, 1440];
const engine = browserType.name(), browser = await browserType.launch();
try {
  const { page, settle, fill, submit, errors } = await deskBrowser(browser, origin);
  const field = selector => page.locator(selector);
  const press = selector => field(selector).press("Enter");
  const capture = name => page.screenshot({ path: join(root, "dispatch-ux-" + name + ".png"), animations: "disabled" });
  const writes = [];
  page.on("request", request => {
    if (request.method() === "POST") writes.push(new URL(request.url()).pathname);
  });

  async function snapshot(step, gesture, expectedStatus = 200) {
    const [response] = await Promise.all([page.waitForResponse(desk), gesture()]);
    assert.equal(response.status(), expectedStatus, step);
    await settle(step, expectedStatus !== 200);
    return response.json();
  }

  async function replaceNextRead(options) {
    await page.route(desk, route => route.request().method() === "GET"
      ? route.fulfill(options) : route.abort(), { times: 1 });
  }

  async function values(fields) {
    for (const [id, value] of Object.entries(fields)) {
      assert.equal(await field("#" + id).inputValue(), String(value), "Unexpected value of " + id);
    }
  }

  async function select({ truck, start, end }) {
    await press('[data-truck="' + truck + '"]');
    await values({ "query-truck": truck });
    await fill({ start, end });
    assert(await field("#add-leg").isDisabled(), "Can still append a stale query");
    assert.equal(await field("#free").innerText(), "—");
  }

  async function query(leg, free, cold) {
    await select(leg);
    const url = origin + "/api/trucks/" + leg.truck + "/space?start=" + leg.start + "&end=" + leg.end;
    const [response] = await Promise.all([page.waitForResponse(url), press("#search")]);
    assert.equal(response.status(), 200);
    assert.deepEqual(await response.json(), { free, cold_free: cold });
    await field("#add-leg:enabled").waitFor();
    assert.equal(await field("#free").innerText(), String(free));
    assert.equal(await field("#cold-free").innerText(), String(cold));
    assert.equal(await field("#route .hop.chosen").count(), leg.end - leg.start);
  }

  async function quote(legs, total) {
    await values({ legs: legs.map(t => [t.truck, t.start, t.end].join(",")).join(";") });
    assert.equal(await field("#quote").innerText(), "预计运费 " + total + " 分");
    assert.equal(await field("#leg-draft button").count(), legs.length);
  }

  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  const initial = await snapshot("initial desk", () => page.goto(origin));
  assert.deepEqual(await field("input, select, textarea").evaluateAll(nodes =>
    nodes.filter(n => ![...n.labels].some(label => label.textContent.trim())).map(n => n.id)), [], "Missing labels");
  const ids = [...initial.trucks.map(t => t.code), ...initial.orders.map(o => o.ref), ...initial.actions.map(a => a.ref)];
  let serial = 0, id = "Q";
  while (ids.some(key => key.startsWith(id))) id = "Q" + ++serial;
  const trucks = [
    { code: id + "A", capacity: 10, cold_limit: 4, rate: 100 },
    { code: id + "B", capacity: 8, cold_limit: 4, rate: 140 },
    { code: id + "C", capacity: 8, cold_limit: 2, rate: 80 },
  ];
  const [a, b, c] = trucks.map(t => t.code);
  const legs = [{ truck: a, start: 1, end: 2 }, { truck: b, start: 2, end: 4 }, { truck: a, start: 4, end: 5 }];
  const sale = { ref: (id + "TRANSFER12345678").slice(0, 16), dry: 3, cold: 2, legs };
  const pending = { ref: id + "NEXT", dry: 1, cold: 1, legs: [{ truck: a, start: 2, end: 4 }] };
  const handle = '[data-handle="' + sale.ref + '"]';
  const card = field('[data-order="' + sale.ref + '"]');
  await fill({ "truck-code": sale.ref + "X", capacity: 10, "cold-limit": 4, rate: 100 });
  await press("#create-truck");
  await settle("overlong ID", true);
  await values({ "truck-code": sale.ref + "X" });
  assert.match(await field("#error").innerText(), /编号/);
  assert.deepEqual(writes, []);
  for (const truck of trucks) {
    await fill({ "truck-code": truck.code, capacity: truck.capacity, "cold-limit": truck.cold_limit, rate: truck.rate });
    await snapshot("register " + truck.code, () => submit("#create-truck", "trucks", truck));
  }

  const fleet = field("#trucks [data-truck]");
  if (initial.trucks.length + trucks.length > 6) {
    assert.equal(await fleet.count(), 6);
    await press("#more-trucks");
    assert.equal(await fleet.count(), initial.trucks.length + trucks.length);
    await press("#more-trucks");
    const term = initial.trucks.at(-1).code;
    await fill({ "fleet-search": term.toLowerCase() });
    const matches = [...initial.trucks, ...trucks].filter(t => t.code.includes(term));
    assert.equal(await fleet.count(), Math.min(6, matches.length));
    await fill({ "fleet-search": "ZZNOTFOUND" });
    await field("#trucks").getByText("没有匹配的车次。").waitFor();
    await press("#clear-fleet");
    assert.equal(await fleet.count(), 6);
    assert(await field("#fleet-search").evaluate(el => el === document.activeElement));
  }

  // Finish an earlier availability read after a more recent one.
  await fill({ "order-ref": sale.ref, dry: sale.dry, cold: sale.cold });
  const delayed = origin + "/api/trucks/" + c + "/space?start=1&end=2";
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  await page.route(delayed, async route => {
    if (route.request().method() !== "GET") return route.abort();
    const response = await route.fetch({ maxRedirects: 0 });
    await gate;
    await route.fulfill({ response });
  }, { times: 1 });
  await select({ ...legs[0], truck: c });
  await Promise.all([page.waitForRequest(delayed), press("#search")]);
  try {
    await query(legs[0], 10, 4);
  } finally { release(); }
  await settle("out-of-order availability", true);
  assert.equal(await field("#free").innerText(), "10");
  assert.equal(await field("#cold-free").innerText(), "4");
  await fill({ cold: 5 });
  assert.match(await field("#space-note").innerText(), /冷藏余量不足，还差 1 箱/);
  await fill({ dry: 9, cold: 2 });
  assert.match(await field("#space-note").innerText(), /总余量不足，还差 1 箱/);
  await fill({ dry: 3 });
  await press("#add-leg");
  await quote([legs[0]], 700);
  await query(legs[2], 10, 4);
  await press("#add-leg");
  assert.match(await field("#error").innerText(), /相邻段/);
  await quote([legs[0]], 700);
  await query(legs[1], 8, 4);
  await press("#add-leg");
  await quote(legs.slice(0, 2), 2660);
  await press("#undo-leg");
  await quote([legs[0]], 700);
  await press("#add-leg");
  await query(legs[2], 10, 4);
  await press("#add-leg");
  await quote(legs, 3360);
  await press("#leg-draft button:nth-child(2)");
  assert.equal(await field("#legs").evaluate(el => el.value.slice(el.selectionStart, el.selectionEnd)), b + ",2,4");
  await snapshot("hold", () => submit("#hold", "orders", sale));
  assert.equal(await field("#free").innerText(), "5", "Availability did not refresh after booking");
  await query(pending.legs[0], 10, 4);
  await fill({ "order-ref": pending.ref, dry: 1, cold: 1, legs: "" });
  await press("#add-leg");
  await quote(pending.legs, 600);
  await snapshot("adjacent order", () => submit("#hold", "orders", pending));
  await snapshot("payment", () => submit('[data-pay="' + sale.ref + '"]', "orders/" + sale.ref + "/pay", null));
  assert.equal(await field("#orders [data-order]").count(), Math.min(8, initial.orders.length + 2));
  await field("#order-status").selectOption("held");
  assert.equal(await card.count(), 0);
  assert.equal(await field('[data-order="' + pending.ref + '"]').count(), 1);
  await fill({ "order-search": sale.ref.toLowerCase() });
  await field("#orders").getByText("未找到对应运单。").waitFor();
  await field("#order-status").selectOption("paid");
  assert.equal(await field("#orders [data-order]:visible").count(), 1);
  await fill({ "action-ref": id + "DRAFT", leg: 3, version: 7, truck: a });
  await press(handle);
  await values({ order: sale.ref, version: 1, leg: 1, kind: "send" });
  await press("#undo-handle");
  await values({ "action-ref": id + "DRAFT", leg: 3, version: 7, truck: a, kind: "move" });
  await press(handle);
  await press("#clear-search");
  assert.equal(await field("#orders [data-order]:visible").count(), initial.orders.length + 2);
  if (initial.orders.length + 2 > 8) {
    await press("#more-orders");
    assert.equal(await field("#orders [data-order]").count(), 8);
  }

  // Another operator dispatches leg 1 while this one prepares a cheaper leg 2.
  const move = { ref: id + "MOVE", order: sale.ref, version: 1, kind: "move", leg: 2, truck: c, lost_dry: 0, lost_cold: 0 };
  await field("#kind").selectOption("move");
  await fill({ "action-ref": move.ref, leg: move.leg, truck: c });
  assert.match(await field("#estimate").innerText(), /预计退 840 分 · 净收 2520 分/);
  const send = { ...move, ref: id + "SEND", kind: "send", leg: 1, truck: "" };
  const external = await page.request.post(actions, { data: send, maxRedirects: 0 });
  assert.equal(external.status(), 201);
  assert.deepEqual(await external.json(), { ...send, delta: 0 });
  await submit("#apply", "actions", move, "版本已变化");
  await settle("stale form", true);
  await snapshot("read without replacing manual version", () => press("#refresh"));
  await values({ version: 1 });
  assert.match(await field("#estimate").innerText(), /当前版本 2/);
  await press("#use-version");
  await values({ order: sale.ref, version: 2, "action-ref": move.ref, leg: 2, truck: c, kind: "move" });

  // Commit the move, lose its receipt, then fail the first read-only recovery.
  // This one route bypasses the normal write allow-list, so verify its body.
  const before = writes.length;
  const retry = { ...move, version: 2 };
  let receipt;
  await page.route(actions, async route => {
    const req = route.request();
    if (req.method() !== "POST") return route.abort();
    await field("#apply").evaluate(button => button.click());
    const response = await route.fetch({ maxRedirects: 0 });
    receipt = { body: req.postDataJSON(), status: response.status(), result: await response.json() };
    await route.fulfill({ status: 502, contentType: "text/plain", body: "Bad Gateway" });
  }, { times: 1 });
  await press("#apply");
  await field("#error").filter({ hasText: /尚未确认/ }).waitFor();
  await settle("lost receipt", true);
  assert.deepEqual(receipt, { body: retry, status: 201, result: { ...retry, delta: -840 } });
  const locked = ["#create-truck", "#hold", "#apply", '[data-pay="' + pending.ref + '"]', '[data-cancel="' + pending.ref + '"]'];
  const checkLock = async disabled => {
    for (const selector of locked) assert.equal(await field(selector).isDisabled(), disabled, selector);
  };
  await checkLock(true);
  await capture("recovery");
  await replaceNextRead({ status: 503, json: { detail: "unavailable" } });
  await snapshot("read failure", () => press("#recover"), 503);
  await checkLock(true);
  const moved = await snapshot("read-only refund recovery", () => press("#recover"));
  await checkLock(false);
  assert.match(await field("#message").innerText(), /原请求已生效/);
  assert.deepEqual(moved.actions, [receipt.result, { ...send, delta: 0 }, ...initial.actions]);
  assert.deepEqual(writes.slice(before), ["/api/actions"]);
  await query(legs[1], 8, 4);
  await query({ ...legs[1], truck: c }, 3, 0);
  await press(handle);
  await values({ kind: "receive", order: sale.ref, version: 3, leg: 1 });
  const receive = { ...send, ref: id + "RECV", version: 3, kind: "receive", lost_dry: 1, lost_cold: 1 };
  await fill({ "action-ref": receive.ref, "lost-dry": 4 });
  assert.match(await field("#estimate").innerText(), /货损超量/);
  await fill({ "lost-dry": 3, "lost-cold": 2 });
  assert.match(await field("#estimate").innerText(), /预计退 1820 分 · 净收 700 分 · 整单将记为全损/);
  await fill({ "lost-dry": 1, "lost-cold": 1 });
  assert.match(await field("#estimate").innerText(), /预计退 780 分 · 净收 1740 分/);

  // The receipt arrived, but the subsequent GET returned a cached desk.
  await replaceNextRead({ json: moved });
  await snapshot("snapshot behind receipt", () => submit("#apply", "actions", receive));
  await checkLock(true);
  assert.match(await field("#error").innerText(), /账本刷新失败/);
  const final = await snapshot("recover after stale snapshot", () => press("#refresh"));
  await checkLock(false);
  const paid = { ...sale, status: "paid", version: 4, charged: 3360, refunded: 1620, net: 1740, segments: [
    { ...legs[0], dry: 3, cold: 2, fee: 700, state: "received" },
    { ...legs[1], truck: c, dry: 2, cold: 1, fee: 640, state: "ready" },
    { ...legs[2], dry: 2, cold: 1, fee: 400, state: "ready" },
  ] };
  assert.deepEqual(final, {
    trucks: [...trucks.toReversed(), ...initial.trucks],
    orders: [{ ...pending, version: 0, status: "held", charged: 0, refunded: 0, net: 0,
      segments: [{ ...pending.legs[0], dry: 1, cold: 1, fee: 600, state: "locked" }] }, paid, ...initial.orders],
    actions: [{ ...receive, delta: -780 }, ...moved.actions],
  });
  assert.deepEqual(await snapshot("cold reload", () => page.reload()), final);
  assert.deepEqual(await card.locator("dd").allInnerTexts(), ["3360 分", "1620 分", "1740 分"]);
  assert.equal(await field("#total").innerText(), String(final.orders.reduce((n, o) => n + o.net, 0)));
  await query({ ...legs[1], truck: c }, 5, 1);
  await press(handle);
  await values({ kind: "send", version: 4, leg: 2 });
  const actionsShown = () => field("#actions [data-action]").evaluateAll(rows => rows.map(n => n.dataset.action));
  const refs = final.actions.map(a => a.ref);
  assert.deepEqual(await actionsShown(), refs.slice(0, 20));
  await press('[data-journal="' + sale.ref + '"]');
  assert.deepEqual(await actionsShown(), refs.slice(0, 3));
  assert(await field("#journal-search").evaluate(el => document.activeElement === el));
  await fill({ "journal-search": move.ref.toLowerCase() });
  assert.deepEqual(await actionsShown(), [move.ref]);
  await fill({ "journal-search": "ZZNOTFOUND" });
  await field("#actions").getByText("没有匹配的流水。").waitFor();
  await press("#clear-journal");
  if (refs.length > 20) {
    await press("#more-actions");
    assert.deepEqual(await actionsShown(), refs);
    await press("#more-actions");
  }
  await values({ kind: "send", version: 4, leg: 2 });
  assert.deepEqual(await actionsShown(), refs.slice(0, 20));
  for (const width of widths) {
    await page.setViewportSize({ width, height: width < 768 ? 844 : 1024 });
    const layout = await page.evaluate(() => {
      const controls = [...document.querySelectorAll("button, input, select, textarea, nav a")]
        .filter(el => el.getClientRects().length);
      const panels = [document.documentElement, ...document.querySelectorAll("form, #notice, .route-pane, [data-order], [data-action]")];
      const badTarget = el => {
        const r = el.getBoundingClientRect();
        return r.width < (el.tagName === "A" ? 24 : 39) || r.height < 39 || r.left < -1 || r.right > innerWidth + 1;
      };
      return {
        overflow: panels.filter(el => el.scrollWidth > el.clientWidth + 1).map(el => el.id || el.tagName),
        clippedOrSmall: controls.filter(badTarget).map(el => el.id || el.textContent.trim()),
      };
    });
    assert.deepEqual(layout, { overflow: [], clippedOrSmall: [] }, "Dispatch layout at " + width);
    if (width === 390) {
      await card.evaluate(el => el.scrollIntoView({ block: "center" }));
      await capture("mobile");
    }
  }
  await page.evaluate(() => window.scrollTo(0, 0));
  await capture("desktop");
  assert.deepEqual(errors, []);
  assert.deepEqual(writes.slice(before), ["/api/actions", "/api/actions"], "Recovery repeated a confirmed write");
  await writeFile(join(root, "dispatch-ux-" + engine + ".json"), JSON.stringify({
    engine, widths, writes, initialOrders: initial.orders.length, order: paid, receipts: final.actions.slice(0, 3),
  }, null, 2));
  console.log(engine, "verified cold-chain availability, keyboard drafting, version checks, two lost-response paths,",
    "filtered fleet and receipts, cargo loss estimates and responsive controls at", widths.length, "widths");
} finally {
  await browser.close();
}

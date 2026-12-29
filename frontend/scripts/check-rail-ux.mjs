// Exercise the enhanced desk on an isolated ledger, after the public rail checks.
import assert from "node:assert/strict";
import { realpath, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { browserType } from "../e2e/browser.mjs";
import { deskBrowser } from "./desk-browser.mjs";

const [directory, address, ...extra] = process.argv.slice(2);
if (!directory || !/^http:\/\/127\.0\.0\.1:\d{1,5}\/?$/.test(address) || extra.length) {
  throw new Error("Usage: node check-rail-ux.mjs <directory> <http://127.0.0.1:port>");
}
const root = await realpath(directory);
const origin = new URL(address).origin;
const desk = origin + "/api/desk", actions = origin + "/api/actions";
const widths = [320, 360, 365, 366, 375, 390, 430, 480, 481, 540, 640, 660, 661, 768, 820, 960, 961, 1024, 1280, 1440];
const engine = browserType.name(), browser = await browserType.launch();
try {
  const { page, errors, settle, submit, fill } = await deskBrowser(browser, origin);
  const field = selector => page.locator(selector);
  const pick = seat => field('#seat-map button[data-pick="' + seat + '"]');
  const card = ref => field('#orders [data-order="' + ref + '"]');
  const capture = name => page.screenshot({ path: join(root, "rail-ux-" + name + ".png"), animations: "disabled" });
  const refresh = () => field("#refresh").press("Enter");
  const writes = [];
  page.on("request", request => {
    if (request.method() === "POST") writes.push(new URL(request.url()).pathname);
  });

  async function snapshot(step, gesture, status = 200) {
    const [response] = await Promise.all([page.waitForResponse(desk), gesture()]).catch(error => {
      assert.deepEqual(errors, []);
      throw error;
    });
    assert.equal(response.status(), status, step);
    await settle(step, status !== 200);
    return response.json();
  }

  async function query({ train, start, end }, taken = []) {
    await fill({ "query-train": train, start, end });
    const [result] = await Promise.all([
      page.waitForResponse(r => {
        const url = new URL(r.url());
        return url.pathname === "/api/trains/" + train + "/seats" &&
          url.searchParams.get("start") === String(start) && url.searchParams.get("end") === String(end);
      }),
      field("#search").press("Enter"),
    ]);
    await settle("availability", true);
    const seats = ["A1", "A2", "A3", "B1", "B2", "B3"];
    assert.equal(result.status(), 200);
    assert.deepEqual(await result.json(), seats.filter(s => !taken.includes(s)));
    for (const seat of seats) {
      const button = pick(seat);
      const available = await button.isVisible() && await button.isEnabled();
      assert.equal(available, !taken.includes(seat), "Pick " + train + " " + seat + " for " + start + "–" + end);
    }
  }

  async function draft(legs, total) {
    const expected = legs.map(t => [t.train, t.seat, t.start, t.end].join(",")).join(";");
    assert.equal((await field("#legs").inputValue()).replace(/\s/g, ""), expected);
    const quote = (await field("#quote").innerText()).replace(/[,，]/g, "");
    assert((quote.match(/\d+/g) ?? []).map(Number).includes(total), "Expected " + total + " in " + quote);
  }

  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
  const initial = await snapshot("load", () => page.goto(origin));
  assert.deepEqual(await field("input:not([type=hidden]), select, textarea").evaluateAll(nodes =>
    nodes.filter(el => ![...el.labels].some(label => label.textContent.trim()) &&
      !el.getAttribute("aria-label")?.trim() && !el.getAttribute("aria-labelledby")?.split(/\s+/)
        .some(id => document.getElementById(id)?.textContent.trim())).map(el => el.id)
  ), [], "Unlabelled rail controls");
  const occupied = JSON.stringify(initial);
  // Public checks and contention tests may already have placed hundreds of bookings.
  let serial = 0;
  const prefix = engine === "webkit" ? "UXW" : "UXC";
  while (occupied.includes(prefix + serial)) serial++;
  const id = prefix + serial;
  const first = { code: (id + "EXPRESSTRAIN").slice(0, 16), rate: 1275 };
  const second = { code: id + "LOCAL", rate: 500 };
  const a = { train: first.code, seat: "A2", start: 1, end: 3 };
  const b = { train: second.code, seat: "B3", start: 3, end: 5 };
  const adjacent = { ...a, start: 3, end: 4 };
  const sale = { ref: (id + "TRANSFERLONG").slice(0, 16), legs: [a, b] };
  const pending = { ref: id + "NEXT", legs: [adjacent] };
  // Silent clipping or unrestricted uppercasing can redirect a pasted
  // identifier to a different real train or booking.
  for (const value of [first.code + "X", "Aß", "ıD"]) {
    await fill({ "train-code": value, rate: first.rate });
    assert.equal(await field("#train-code").inputValue(), value);
    await field("#create-train").click();
    await settle("invalid train code", true);
    assert.deepEqual(writes, []);
  }
  for (const train of [first, second]) {
    await fill({ "train-code": train.code, rate: train.rate });
    await snapshot("new train", () => submit("#create-train", "trains", train));
  }

  await fill({ "order-ref": sale.ref });
  await query(a);
  await pick(a.seat).press("Enter");
  await draft([a], 5100);
  await query(b);
  await pick("A3").press("Enter");
  await draft([a, { ...b, seat: "A3" }], 7100);
  await field("#undo-leg").press("Enter");
  await draft([a], 5100);
  assert.equal(await field("#order-ref").inputValue(), sale.ref);
  await query(b);
  await pick(b.seat).press("Enter");
  await draft(sale.legs, 6100);
  await snapshot("keyboard itinerary", () => submit("#hold", "orders", sale));
  await query({ ...a, start: 2, end: 4 }, ["A2"]);
  await query(adjacent);
  await fill({ "order-ref": pending.ref });
  await pick(adjacent.seat).press("Enter");
  await draft([adjacent], 2550);
  await snapshot("adjacent reuse", () => submit("#hold", "orders", pending));
  await snapshot("payment", () => submit('[data-pay="' + sale.ref + '"]', "orders/" + sale.ref + "/pay", null));
  await fill({ order: sale.ref + "X" });
  assert.equal(await field("#order").inputValue(), sale.ref + "X");
  await field("#order").clear();
  await field("#order-search").fill(sale.ref);
  await card(sale.ref).waitFor();
  assert.equal(await field("#orders [data-order]:visible").count(), 1);
  await card(sale.ref).locator('button[data-handle="' + sale.ref + '"]').press("Enter");
  assert.equal(await field("#order").inputValue(), sale.ref);
  assert.equal(await field("#version").inputValue(), "1");
  await field("#order-search").fill("");
  await card(pending.ref).waitFor();

  // A second clerk changes the booking while this operator is preparing a refund.
  const refund = { ref: id + "RETURN", order: sale.ref, version: 1, kind: "refund", leg: 2, train: "", seat: "" };
  await field("#kind").selectOption("refund");
  await fill({ "action-ref": refund.ref, leg: refund.leg });
  const change = { ...refund, ref: id + "SWAP", kind: "change", leg: 1, train: a.train, seat: "B1" };
  const external = await page.request.post(actions, { data: change, maxRedirects: 0 });
  assert.equal(external.status(), 201);
  assert.deepEqual(await external.json(), { ...change, delta: -2550 });
  await submit("#apply", "actions", refund, "版本已变化");
  const fresh = await snapshot("refresh with unsent draft", refresh);
  assert.deepEqual(fresh.actions, [{ ...change, delta: -2550 }, ...initial.actions]);
  assert.equal(await field("#version").inputValue(), "1", "Refresh silently upgraded a stale submission");
  await field("#use-version").press("Enter");
  assert.equal(await field("#version").inputValue(), "2");
  assert.equal(await field("#action-ref").inputValue(), refund.ref);
  assert.equal(await field("#leg").inputValue(), "2");

  // Commit for real, then lose the gateway response. Only this one route
  // bypasses deskBrowser's normal POST allow-list, so check its payload too.
  const retry = { ...refund, version: 2 };
  const before = writes.length;
  let receipt;
  await page.route(actions, async route => {
    const request = route.request();
    if (request.method() !== "POST") return route.abort();
    await field("#apply").evaluate(button => button.click());
    const response = await route.fetch({ maxRedirects: 0 });
    receipt = { body: request.postDataJSON(), status: response.status() };
    await route.fulfill({ status: 502, contentType: "text/plain", body: "Bad Gateway" });
  }, { times: 1 });
  const [gateway] = await Promise.all([page.waitForResponse(actions), field("#apply").press("Enter")]);
  assert.equal(gateway.status(), 502);
  await field("#error").filter({ hasText: /\S/ }).waitFor();
  await settle("lost write response", true);
  assert.doesNotMatch(await field("#error").innerText(), /版本已变化/);
  assert.deepEqual(receipt, { body: retry, status: 201 });
  const payment = '[data-pay="' + pending.ref + '"]';
  const locked = ["#create-train", "#hold", "#apply", payment, '[data-cancel="' + pending.ref + '"]'];
  for (const selector of locked) assert(await field(selector).isDisabled(), "Still enabled " + selector);
  await capture("recovery");
  await page.route(desk, route => route.fulfill({ status: 503, json: { detail: "unavailable" } }), { times: 1 });
  await snapshot("failed read", refresh, 503);
  for (const selector of locked) assert(await field(selector).isDisabled(), "Reopened too soon " + selector);
  const recovered = await snapshot("read-only recovery", refresh);
  assert.deepEqual(writes.slice(before), ["/api/actions"], "Recovery resubmitted the refund");
  assert(await field(payment).isEnabled(), "Successful refresh did not release the write lock");
  const paid = { ...sale, version: 3, status: "paid", charged: 6100, refunded: 3550, net: 2550,
    tickets: [{ ...a, seat: "B1", price: 2550, state: "valid" }, { ...b, price: 1000, state: "refunded" }] };
  assert.deepEqual(recovered, {
    trains: [second, first, ...initial.trains],
    orders: [{ ...pending, status: "held", version: 0, charged: 0, refunded: 0, net: 0,
      tickets: [{ ...adjacent, state: "locked", price: 2550 }] }, paid, ...initial.orders],
    actions: [{ ...retry, delta: -1000 }, ...fresh.actions],
  });
  assert.deepEqual(await snapshot("reload", () => page.reload()), recovered);
  await query(a, ["B1"]);
  await query(adjacent, ["A2"]);
  await query(b);

  const colors = () => page.evaluate(() => {
    const style = getComputedStyle(document.body);
    return [style.color, style.backgroundColor];
  });
  const dark = await colors();
  for (const width of widths) {
    if (width === 768) await page.emulateMedia({ colorScheme: "light" });
    await page.setViewportSize({ width, height: width < 768 ? 844 : 1024 });
    const layout = await page.evaluate(() => {
      const buttons = [...document.querySelectorAll("#seat-map button[data-pick]")];
      const rects = buttons.map(n => n.getBoundingClientRect());
      const intersects = (r, s) => r.left < s.right && r.right > s.left && r.top < s.bottom && r.bottom > s.top;
      const banner = document.querySelector(".mast").getBoundingClientRect();
      const scene = document.querySelector(".mast svg.scene");
      const box = scene.getBoundingClientRect();
      const { x, y, width, height } = scene.viewBox.baseVal;
      const corners = [new DOMPoint(x, y), new DOMPoint(x + width, y + height)]
        .map(p => p.matrixTransform(scene.getScreenCTM()));
      // A clipped train or text on top of the illustration doesn't cause page overflow.
      const clipped = [box, banner].some(r => corners[0].x < r.left - 1 || corners[0].y < r.top - 1 ||
        corners[1].x > r.right + 1 || corners[1].y > r.bottom + 1);
      return {
        overflow: [document.documentElement, ...document.querySelectorAll("#seat-map, #quote, form, [data-order]")]
          .filter(n => n.scrollWidth > n.clientWidth + 1).map(n => n.id || n.tagName),
        clipped: rects.some(r => !r.width || !r.height || r.left < -1 || r.right > innerWidth + 1),
        overlap: rects.some((r, i) => rects.slice(i + 1).some(s => intersects(r, s))),
        trainVisible: box.width > 100 && box.height > 0 && !clipped &&
          [".mast h1", ".mast p", ".mast .route"].every(s => !intersects(box, document.querySelector(s).getBoundingClientRect())),
        seats: new Set(buttons.map(n => n.dataset.pick)).size,
      };
    });
    assert.deepEqual(layout, { overflow: [], clipped: false, overlap: false, trainVisible: true, seats: 6 },
      "Rail illustration and seat map at " + width);
    if (width === 390) {
      await field("#seat-map").evaluate(el => el.scrollIntoView({ behavior: "instant", block: "center" }));
      await capture("mobile");
    }
  }
  assert.notDeepEqual(await colors(), dark, "Light and dark themes are identical");
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
  await capture("desktop");
  assert.deepEqual(writes.slice(before), ["/api/actions"]);
  assert.deepEqual(errors, []);
  await writeFile(join(root, "rail-ux-" + engine + ".json"), JSON.stringify({
    engine, widths, writes, order: paid, receipt: recovered.actions[0],
  }, null, 2));
  console.log(engine, "verified keyboard transfers, undo, adjacent reuse, version pinning, loss after commit,",
    "read-only recovery and seat layout at", widths.length, "widths");
} finally {
  await browser.close();
}

// Isolated checks for the reviewed ticket example. Never target a persistent ledger.
import assert from "node:assert/strict";
import { realpath, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { browserType } from "../e2e/browser.mjs";
import { deskBrowser } from "./desk-browser.mjs";

const [directory, address, ...extra] = process.argv.slice(2);
if (!directory || !/^http:\/\/127\.0\.0\.1:\d{1,5}\/?$/.test(address) || extra.length) {
  throw new Error("Usage: node check-ticket-ux.mjs <directory> <http://127.0.0.1:port>");
}
const root = await realpath(directory);
const origin = new URL(address).origin, desk = origin + "/api/desk";
const engine = browserType.name();
const widths = [320, 360, 375, 390, 430, 540, 579, 580, 581, 680, 768, 959, 960, 961, 1024, 1280, 1440];
const browser = await browserType.launch();
try {
  const { page, errors, submit, settle, fill } = await deskBrowser(browser, origin);
  const field = selector => page.locator(selector);
  const seat = code => field('button[data-seat="' + code + '"]');
  const card = ref => field('#orders [data-order="' + ref + '"]');
  const capture = name => page.screenshot({ path: join(root, "ticket-ux-" + name + ".png"), animations: "disabled" });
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
  async function select(show) {
    await field("#scene").selectOption(show.code);
    assert.equal(await field("#show").inputValue(), show.code);
    assert.equal(await field("button[data-seat]:visible").count(), 18);
  }
  async function state(code, value) {
    assert.equal(await seat(code).getAttribute("data-state"), value, "Seat state for " + code);
    assert.equal(await seat(code).getAttribute("aria-pressed"), String(value === "chosen"));
  }
  async function pick(code, keys, total) {
    await seat(code).press("Enter");
    assert.equal((await field("#seats").inputValue()).replace(/\s/g, ""), keys);
    await state(code, keys.split(",").includes(code) ? "chosen" : "free");
    if (total) {
      const text = (await field("#quote").innerText()).replace(/[,，]/g, "");
      assert((text.match(/\d+/g) ?? []).map(Number).includes(total), "Expected " + total + " in " + text);
    }
  }
  async function action(data) {
    await field("#kind").selectOption(data.kind);
    await fill({ "action-ref": data.ref, order: data.order, seat: data.seat, ...(data.target && { target: data.target }) });
    return submit("#apply", "actions", data);
  }

  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ colorScheme: "light", reducedMotion: "reduce" });
  const initial = await snapshot("initial load", () => page.goto(origin));
  const occupied = JSON.stringify(initial);
  const prefix = engine === "webkit" ? "XW" : "XC";
  let serial = 0;
  while (occupied.includes(prefix + String(serial).padStart(2, "0"))) serial++;
  const id = prefix + String(serial).padStart(2, "0");
  const matinee = { code: (id + "MATINEE20261228").slice(0, 16), base: 1275 };
  const evening = { code: id + "EVENING", base: 500 };
  const sale = { ref: (id + "MATINEEORDERMAX").slice(0, 16), show: matinee.code, seats: ["C1", "A1"] };
  const other = { ref: id + "HOLD", show: evening.code, seats: ["A1"] };
  const move = { ref: id + "MOVE", order: sale.ref, kind: "move", seat: "C1", target: "B2" };
  const refund = { ref: id + "REFUND", order: sale.ref, kind: "refund", seat: "B2", target: "" };

  assert.deepEqual(await field("input,select").evaluateAll(nodes => nodes.filter(el =>
    !el.getAttribute("aria-label")?.trim() && ![...el.labels].some(label => label.textContent.trim()) &&
    !el.getAttribute("aria-labelledby")?.split(/\s+/).some(key => document.getElementById(key)?.textContent.trim())
  ).map(el => el.id)), [], "Unlabelled example controls");
  // Pasting an overlong or non-ASCII identifier must not silently turn it
  // into another customer's valid identifier through truncation or casing.
  for (const invalid of [matinee.code + "Z", "Aß", "ıD"]) {
    await fill({ "show-code": invalid, base: 500 });
    assert.equal(await field("#show-code").inputValue(), invalid);
    await field("#create-show").click();
    await field("#error").filter({ hasText: /编号/ }).waitFor();
    assert.deepEqual(writes, [], "Invalid show submitted: " + invalid);
  }
  for (const show of [evening, matinee]) {
    await fill({ "show-code": show.code, base: show.base });
    await snapshot("create " + show.code, () => submit("#create-show", "shows", show));
    assert.equal(await field("#scene").inputValue(), show.code);
  }
  await fill({ "order-ref": sale.ref });
  await pick("B4", "B4", 2550);
  await select(evening);
  assert.equal(await field("#seats").inputValue(), "");
  assert.equal(await field("#order-ref").inputValue(), sale.ref);
  await select(matinee);
  await state("B4", "free");
  await pick("A1", "A1", 3825);
  await pick("A1", "", 0);
  await pick("C1", "C1", 1275);
  await pick("A1", "C1,A1", 5100);
  await snapshot("ordered keyboard selection", () => submit("#hold", "orders", sale));
  assert.equal(await field("#order-ref").inputValue(), "");
  assert.equal(await field("#seats").inputValue(), "");
  await state("A1", "locked");
  await state("C1", "locked");
  const pay = '[data-pay="' + sale.ref + '"]';
  await snapshot("pay", () => submit(pay, "orders/" + sale.ref + "/pay", null));
  assert.equal(await card(sale.ref).locator("[data-pay],[data-cancel]").count(), 0);
  await state("A1", "valid");
  await select(evening);
  await state("A1", "free");
  await fill({ "order-ref": other.ref });
  await pick("A1", "A1", 1500);
  await snapshot("same seat, independent show", () => submit("#hold", "orders", other));
  await state("A1", "locked");
  await select(matinee);
  await state("A1", "valid");
  const prepare = card(sale.ref).getByRole("button", { name: "办理 " + sale.ref + " C1", exact: true });
  await prepare.press("Enter");
  await field("#action-ref:focus").waitFor();
  assert.equal(await field("#order").inputValue(), sale.ref);
  assert.equal(await field("#seat").inputValue(), move.seat);
  await fill({ "action-ref": move.ref, target: move.target });
  await prepare.press("Enter");
  assert.equal(await field("#action-ref").inputValue(), move.ref, "Re-selecting a ticket lost its receipt draft");
  assert.equal(await field("#target").inputValue(), move.target, "Re-selecting a ticket lost the destination");
  assert.match(await field("#estimate").innerText(), /补.*1,?275/);
  const exchanged = await snapshot("move", () => submit("#apply", "actions", move));
  assert.deepEqual(exchanged.actions, [{ ...move, delta: 1275 }, ...initial.actions]);
  await state("C1", "free");
  await state("B2", "valid");
  await field("#notice").filter({ hasText: /\S/ }).waitFor();

  // Press again while the first write is in flight. A post-commit read failure
  // must leave the UI locked until it reconciles against a fresh snapshot.
  const before = writes.length;
  await page.route(origin + "/api/actions", async route => {
    await field("#apply").evaluate(button => button.click());
    await route.fallback();
  }, { times: 1 });
  await page.route(desk, route => route.fulfill({ status: 503, json: { detail: "read interrupted" } }), { times: 1 });
  await snapshot("lost refresh", () => action(refund), 503);
  await field("#retry").waitFor();
  await field("#error").filter({ hasText: /已写入/ }).waitFor();
  await capture("retry");
  await field("#search").fill(other.ref);
  await card(other.ref).waitFor();
  for (const selector of ["#quote", "#estimate"]) {
    const text = await field(selector).innerText();
    assert.match(text, /待刷新/);
    assert.doesNotMatch(text, /2,?550/, "Refunded money still shown as an estimate");
  }
  for (const selector of ["#apply", "#hold", "#create-show", '[data-pay="' + other.ref + '"]',
    '[data-cancel="' + other.ref + '"]']) {
    assert(await field(selector).isDisabled(), "A stale desk must block " + selector);
  }
  const recovered = await snapshot("read-only recovery", () => field("#retry").press("Enter"));
  assert.deepEqual(writes.slice(before), ["/api/actions"]);
  await field("#retry").waitFor({ state: "hidden" });
  assert.equal((await field("#error").textContent()).trim(), "");
  await state("B2", "free");
  const paid = { ...sale, status: "paid", charged: 6375, refunded: 2550, net: 3825,
    tickets: [{ seat: "B2", price: 2550, state: "refunded" }, { seat: "A1", price: 3825, state: "valid" }] };
  assert.deepEqual(recovered, {
    shows: [matinee, evening, ...initial.shows],
    orders: [
      { ...other, status: "held", tickets: [{ seat: "A1", price: 1500, state: "locked" }],
        charged: 0, refunded: 0, net: 0 },
      paid, ...initial.orders,
    ],
    actions: [{ ...refund, delta: -2550 }, ...exchanged.actions],
  });

  const cards = field("#orders [data-order]:visible");
  async function filter(status) {
    const button = field('button[data-status="' + status + '"]');
    await button.press("Enter");
    assert.equal(await button.getAttribute("aria-pressed"), "true");
  }
  await field("#search").fill(sale.ref.toLowerCase());
  await card(sale.ref).waitFor();
  assert.equal(await cards.count(), 1);
  await filter("held");
  assert.equal(await cards.count(), 0);
  await filter("paid");
  assert.equal(await cards.count(), 1);
  await field("#search").fill(other.ref);
  assert.equal(await cards.count(), 0);
  await filter("held");
  await card(other.ref).waitFor();
  assert.equal(await cards.count(), 1);
  await filter("cancelled");
  assert.equal(await cards.count(), 0);
  await seat("A1").press("Enter");
  await card(sale.ref).and(field(":focus")).waitFor();
  assert.equal(await field("#seats").inputValue(), "");
  await field("#search").fill("");
  await filter("");
  assert.equal(await cards.count(), recovered.orders.length);
  for (const [selector, key] of [["#income", "charged"], ["#outflow", "refunded"], ["#balance", "net"]]) {
    assert.equal(Number((await field(selector).innerText()).replace(/[,，]/g, "")),
      recovered.orders.reduce((sum, row) => sum + row[key], 0), "Desk " + key);
  }
  assert.deepEqual(await snapshot("manual refresh", () => field("#refresh").press("Enter")), recovered);
  assert.deepEqual(await snapshot("reload", () => page.reload()), recovered);
  await select(matinee);
  await pick("B2", "B2", 2550);
  await pick("C1", "B2,C1", 3825);

  const background = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  await field("#theme").press("Enter");
  await page.waitForFunction(previous => getComputedStyle(document.body).backgroundColor !== previous, background);
  for (const width of widths) {
    if (width === 680) {
      await field("#theme").click();
      await page.waitForFunction(previous => getComputedStyle(document.body).backgroundColor === previous, background);
    }
    await page.setViewportSize({ width, height: width < 680 ? 844 : 1050 });
    const layout = await page.evaluate(() => {
      const nodes = [...document.querySelectorAll("button[data-seat]")];
      const rects = nodes.map(n => n.getBoundingClientRect());
      return {
        overflow: [document.documentElement, ...document.querySelectorAll("[data-order], form, #quote")]
          .filter(n => n.scrollWidth > n.clientWidth + 1).map(n => n.id || n.tagName),
        seats: new Set(nodes.map(n => n.dataset.seat)).size,
        clipped: rects.filter(r => r.left < -1 || r.right > innerWidth + 1 || !r.width || !r.height).length,
        overlap: rects.some((r, i) => rects.slice(i + 1).some(s =>
          s.x < r.right && s.right > r.x && s.y < r.bottom && s.bottom > r.y)),
      };
    });
    assert.deepEqual(layout, { overflow: [], seats: 18, clipped: 0, overlap: false }, "Seat map at " + width + "px");
    if (width === 390) {
      await seat("B2").evaluate(el => el.scrollIntoView({ block: "center", behavior: "instant" }));
      await capture("mobile");
    }
  }
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
  await capture("desktop");
  assert.deepEqual(writes.slice(before), ["/api/actions"]);

  const pair = { ref: id + "TWO", show: matinee.code, seats: ["B2", "C1"] };
  await fill({ "order-ref": pair.ref });
  // A 200 gateway page is not a receipt. Keep the draft and only re-read.
  await page.route(origin + "/api/orders", route =>
    route.fulfill({ status: 200, contentType: "text/html", body: "<h1>Gateway</h1>" }), { times: 1 });
  await field("#hold").click();
  await field("#error").filter({ hasText: /提交结果未知/ }).waitFor();
  assert.equal(await field("#order-ref").inputValue(), pair.ref);
  assert.deepEqual(await snapshot("unknown response", () => field("#retry").click()), recovered);
  // A valid but out-of-date snapshot must not replace the screen after a write.
  await page.route(desk, route => route.fulfill({ json: initial }), { times: 1 });
  await submit("#hold", "orders", pair);
  await field("#error").filter({ hasText: /已写入/ }).waitFor();
  assert.equal(await field("#order-ref").inputValue(), pair.ref);
  await card(sale.ref).waitFor();
  const updated = await snapshot("late snapshot", () => field("#retry").click());
  assert.equal(updated.orders[0].ref, pair.ref);
  const settled = await snapshot("second payment", () => submit('[data-pay="' + pair.ref + '"]', "orders/" + pair.ref + "/pay", null));
  // A stale read can arrive on manual refresh too, after the write has
  // already been acknowledged. Never bring back pay/cancel or lose tickets.
  const damaged = structuredClone(settled);
  damaged.orders[0].tickets.pop();
  for (const old of [updated, recovered, damaged]) {
    await page.route(desk, route => route.fulfill({ json: old }), { times: 1 });
    await snapshot("backwards refresh", () => field("#refresh").click());
    assert.equal(await card(pair.ref).locator("[data-pay],[data-cancel]").count(), 0);
    assert.equal(await card(pair.ref).getByRole("button", { name: /办理/ }).count(), 2);
    assert(await field("#hold").isDisabled());
    assert.deepEqual(await snapshot("reconcile", () => field("#retry").click()), settled);
  }
  const check = { ref: id + "DOOR", order: pair.ref, kind: "check", seat: "B2", target: "" };
  await field("#kind").selectOption("check");
  await fill({ "action-ref": check.ref, order: pair.ref, seat: "B2" });
  // Another clerk refunds the original B2 ticket and exchanges C1 into B2.
  for (const data of [
    { ...check, ref: id + "BACK", kind: "refund" },
    { ...check, ref: id + "SWAP", kind: "move", seat: "C1", target: "B2" },
  ]) {
    const response = await page.request.post(origin + "/api/actions", { data, maxRedirects: 0 });
    assert.equal(response.status(), 201);
  }
  await submit("#apply", "actions", check, "座位已换票，请刷新后重新选择");
  const fresh = await snapshot("new occupant", () => field("#retry").click());
  assert.deepEqual(fresh.orders[0].tickets.map(t => t.state), ["refunded", "valid"]);
  assert.equal(await field("#action-ref").inputValue(), check.ref);
  await submit("#apply", "actions", check, "座位已换票，请刷新后重新选择");
  assert.deepEqual(await snapshot("old form remains pinned", () => field("#retry").click()), fresh);
  assert.deepEqual(errors, []);
  await writeFile(join(root, "ticket-ux-" + engine + ".json"),
    JSON.stringify({ engine, widths, writes, order: paid, receipt: recovered.actions[0] }, null, 2));
  console.log(engine, "verified ticket selection, two shows, exchange, double click, read-only retry, filters, themes and",
    widths.length, "widths");
} finally {
  await browser.close();
}

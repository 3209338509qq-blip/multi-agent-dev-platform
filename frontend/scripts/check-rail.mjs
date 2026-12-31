// Drive only the public page. Read the ledger separately to catch a stale UI,
// hidden double submissions and failures that changed another order.
import assert from "node:assert/strict";
import { realpath, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { browserType } from "../e2e/browser.mjs";
import { deskBrowser } from "./desk-browser.mjs";
import { labels, visibleDesk } from "./rail-screen.mjs";
import { saveReplay } from "./rail-replay.mjs";

const [directory, address, ...extra] = process.argv.slice(2);
if (!directory || !/^http:\/\/127\.0\.0\.1:\d{1,5}\/?$/.test(address) || extra.length) {
  throw new Error("Usage: node check-rail.mjs <directory> <http://127.0.0.1:port>");
}
const root = await realpath(directory);
const origin = new URL(address).origin;
const seats = ["A1", "A2", "A3", "B1", "B2", "B3"];
const leg = (train, seat, start, end) => ({ train, seat, start, end });
const fields = ["train-code", "rate", "query-train", "start", "end", "order-ref", "legs",
  "action-ref", "order", "version", "leg", "kind", "train", "seat"];

const browser = await browserType.launch(), engine = browserType.name();
try {
  const { page, errors, fill, submit, settle } = await deskBrowser(browser, origin);
  const steps = [];
  async function read() {
    const res = await page.request.get(origin + "/api/desk", { maxRedirects: 0 });
    assert.equal(res.status(), 200);
    const { trains, orders, actions } = await res.json();
    return {
      trains: trains.map(({ code, rate }) => ({ code, rate })),
      orders: orders.map(({ ref, legs, tickets, status, version, charged, refunded, net }) => ({
        ref, legs: legs.map(t => leg(t.train, t.seat, t.start, t.end)), status, version, charged, refunded, net,
        tickets: tickets.map(t => ({ ...leg(t.train, t.seat, t.start, t.end), price: t.price, state: t.state })),
      })),
      actions: actions.map(({ ref, order, version, kind, leg, train, seat, delta }) =>
        ({ ref, order, version, kind, leg, train, seat, delta })),
    };
  }
  const previous = await read();
  const ui = { trains: [], orders: [], actions: [] };
  const ids = [...previous.trains.map(t => t.code), ...previous.orders.map(o => o.ref), ...previous.actions.map(a => a.ref)];
  const prefix = ["TRIP", "RAIL", "LINE", "CITY", "RIDE"].find(p => ids.every(id => !id.includes(p)));
  assert(prefix, "Expected a fresh rail scenario");
  let current;
  async function verify(step, reason, query) {
    current = step;
    await settle(step, reason || query);
    const expected = Object.fromEntries(Object.keys(ui).map(k => [k, [...ui[k], ...previous[k]]]));
    assert.deepEqual(await read(), expected, "Ledger differs after " + step);
    await page.waitForFunction(visibleDesk, { ...ui, labels });
    const error = page.locator("#error");
    if (reason) {
      assert(await error.isVisible() && (await error.innerText()).includes(reason), "Missing persistent business error");
    } else {
      assert(!await error.isVisible() || !(await error.innerText()).trim(), "Stale error after " + step);
    }
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Overflow after " + step);
    assert.deepEqual(errors, []);
    steps.push({ width: page.viewportSize().width, step, reason, query, ...structuredClone(ui) });
  }

  async function journey(width, height, suffix, filename) {
    const id = prefix + (engine === "webkit" ? "W" : "C") + suffix;
    const slow = id + "S", fast = id + "F", main = id + "O", pending = id + "P", rival = id + "X";
    await page.setViewportSize({ width, height });
    await page.goto(origin);
    await verify("打开联程窗口");
    assert.deepEqual(await page.evaluate(ids => ids.filter(id => {
      const el = document.getElementById(id);
      return !el || !([...el.labels ?? []].some(n => n.textContent.trim()) || el.getAttribute("aria-label")?.trim() ||
        el.getAttribute("aria-labelledby")?.split(/\s+/).some(key => document.getElementById(key)?.textContent.trim()));
    }), fields), [], "Unlabelled fields");
    for (const [code, rate] of [[slow, 500], [fast, 800]]) {
      current = "新建车次 " + code;
      await fill({ "train-code": code, rate });
      await submit("#create-train", "trains", { code, rate });
      ui.trains.unshift({ code, rate });
      await verify(current);
    }
    async function query(train, start, end, blocked = []) {
      current = "查询 " + train + " 第 " + start + " 至 " + end + " 站";
      await fill({ "query-train": train, start, end });
      const [response] = await Promise.all([
        page.waitForResponse(r => {
          const u = new URL(r.url());
          return r.request().method() === "GET" && u.pathname === "/api/trains/" + train + "/seats" &&
            u.searchParams.get("start") === String(start) && u.searchParams.get("end") === String(end);
        }),
        page.locator("#search").click(),
      ]);
      const available = seats.filter(s => !blocked.includes(s));
      assert.equal(response.status(), 200);
      assert.deepEqual(await response.json(), available);
      await verify(current, undefined, { train, start, end, available });
      const result = page.locator("#available");
      assert(await result.isVisible());
      const text = await result.innerText();
      assert.deepEqual(text.match(/[AB][1-3]/g) ?? [], available, "Visible seat availability");
      if (!available.length) assert.match(text, /无余座/);
      else assert.doesNotMatch(text, /无余座/, "Stale sold-out message");
    }
    async function hold(ref, legs, reason) {
      current = "锁座 " + ref;
      await fill({ "order-ref": ref, legs: legs.map(t => [t.train, t.seat, t.start, t.end].join(",")).join(";") });
      await submit("#hold", "orders", { ref, legs }, reason);
      if (!reason) {
        const tickets = legs.map(t => ({ ...t, state: "locked",
          price: (t.end - t.start) * (t.train === slow ? 500 : 800) * (t.seat.startsWith("A") ? 2 : 1) }));
        ui.orders.unshift({ ref, legs, tickets, status: "held", version: 0, charged: 0, refunded: 0, net: 0 });
      }
      await verify(current + " · " + legs.map(t => t.seat).join("、"), reason);
    }
    async function finish(ref, verb) {
      const paid = verb === "pay";
      current = (paid ? "确认收款 " : "取消订单 ") + ref;
      await submit('#orders [data-order="' + ref + '"] button[data-' + verb + '="' + ref + '"]',
        "orders/" + ref + "/" + verb, null);
      const order = ui.orders.find(o => o.ref === ref);
      order.status = paid ? "paid" : "cancelled";
      order.version++;
      for (const ticket of order.tickets) ticket.state = paid ? "valid" : "released";
      if (paid) order.charged = order.net = order.tickets.reduce((total, t) => total + t.price, 0);
      await verify(current);
    }
    async function act(key, version, kind, pos, delta, train = "", seat = "", reason) {
      const ref = id + key;
      current = labels[kind] + " · 第 " + pos + " 段";
      const data = { ref, order: main, version, kind, leg: pos, train, seat };
      await page.locator("#kind").selectOption(kind);
      await fill({ "action-ref": ref, order: main, version, leg: pos });
      if (kind === "change") await fill({ train, seat });
      await submit("#apply", "actions", data, reason);
      if (!reason) {
        const order = ui.orders.find(o => o.ref === main), ticket = order.tickets[pos - 1];
        if (kind === "change") Object.assign(ticket, { train, seat, price: ticket.price + delta });
        if (kind === "board") ticket.state = "used";
        if (kind === "refund") {
          for (const t of order.tickets.slice(pos - 1)) if (t.state === "valid") t.state = "refunded";
        }
        order.charged += Math.max(delta, 0);
        order.refunded += Math.max(-delta, 0);
        order.net += delta;
        order.version++;
        ui.actions.unshift({ ...data, delta });
      }
      await verify(current + (reason ? "" : " · " + (delta > 0 ? "+" : "") + delta + " 分"), reason);
    }

    await query(slow, 1, 5);
    await hold(main, [leg(slow, "B1", 1, 3), leg(fast, "A2", 3, 4), leg(slow, "B1", 4, 5)]);
    await query(slow, 1, 5, ["B1"]);
    await query(slow, 3, 4);
    await hold(pending, [leg(fast, "B2", 1, 3), leg(slow, "B1", 3, 5)], "区间已占用");
    await query(fast, 1, 3);
    await hold(pending, [leg(slow, "B1", 3, 4)]);
    await finish(pending, "cancel");
    await finish(main, "pay");
    await act("K", 1, "board", 2, 0, "", "", "请按顺序验票");
    await hold(rival, [leg(slow, "A1", 3, 5)]);
    await act("M", 1, "change", 2, -600, slow, "A1", "区间已占用");
    await finish(rival, "cancel");
    await act("M", 1, "change", 2, -600, slow, "A1");
    await query(fast, 3, 4);
    await act("N", 1, "change", 1, 600, fast, "B3", "版本已变化");
    await act("N", 2, "change", 1, 600, fast, "B3");
    await page.screenshot({ path: join(root, filename + "-change.png"), fullPage: true });
    await act("K", 3, "board", 1, 0);
    await act("R", 4, "refund", 2, -1500);
    await act("Y", 5, "refund", 1, 0, "", "", "行程不可操作");
    await hold(id + "H", [leg(fast, "B3", 2, 3)], "区间已占用");
    await query(fast, 1, 3, ["B3"]);
    await query(slow, 1, 5);
    await hold(id + "H", [leg(slow, "A1", 3, 4), leg(slow, "B1", 4, 5)]);
    await page.reload();
    await verify("重新打开核对票款、验票与退程");
    await page.screenshot({ path: join(root, filename + ".png"), fullPage: true });
    // Drive a real sell-out through the UI. The six holds also belong to
    // the offline replay, so every frame can be checked without API fixtures.
    for (const seat of seats) await hold(id + "FULL" + seat, [leg(slow, seat, 1, 2)]);
    await query(slow, 1, 3, seats);
    await query(slow, 2, 3);
    await finish(id + "FULLB2", "cancel");
    await query(slow, 1, 3, seats.filter(seat => seat !== "B2"));
  }
  try {
    await journey(1280, 850, "L", "desktop");
    await journey(390, 844, "M", "mobile");
  } catch (e) {
    const file = join(root, "rail-ui-failure-" + engine);
    await page.screenshot({ path: file + ".png", fullPage: true });
    await writeFile(file + ".json", JSON.stringify({ current, completed: steps.length, errors }, null, 2));
    throw new Error("Rail UI failed at " + current + " after " + steps.length + " steps", { cause: e });
  }
  await writeFile(join(root, "rail-browser-" + engine + ".json"), JSON.stringify({ engine, steps }, null, 2));
  await saveReplay(browser, root, steps);
  console.log(engine, "verified", steps.length, "rail snapshots and offline replay");
} finally {
  await browser.close();
}

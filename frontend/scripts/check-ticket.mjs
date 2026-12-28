// Browser-only writes. Compare each screen with both an independent reading of
// the complete journal and the orders that the UI should have produced.
import assert from "node:assert/strict";
import { realpath, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { browserType } from "../e2e/browser.mjs";
import { deskBrowser } from "./desk-browser.mjs";
import { labels, visibleDesk } from "./ticket-screen.mjs";
import { saveReplay } from "./ticket-replay.mjs";

const [directory, address, ...extra] = process.argv.slice(2);
if (!directory || !/^http:\/\/127\.0\.0\.1:\d{1,5}\/?$/.test(address) || extra.length) {
  throw new Error("Usage: node check-ticket.mjs <directory> <http://127.0.0.1:port>");
}
const root = await realpath(directory);
const origin = new URL(address).origin;
const browser = await browserType.launch();
const engine = browserType.name();
try {
  const { page, errors, fill, submit, settle } = await deskBrowser(browser, origin);
  const steps = [];
  const read = async () => {
    const res = await page.request.get(origin + "/api/desk", { maxRedirects: 0 });
    assert.equal(res.status(), 200);
    const { shows, orders, actions } = await res.json();
    return {
      shows: shows.map(({ code, base }) => ({ code, base })),
      orders: orders.map(({ ref, show, seats, status, tickets, charged, refunded, net }) => ({
        ref, show, seats, status, tickets: tickets.map(({ seat, price, state }) => ({ seat, price, state })),
        charged, refunded, net,
      })),
      actions: actions.map(({ ref, order, kind, seat, target, delta }) => ({ ref, order, kind, seat, target, delta })),
    };
  };
  const previous = await read();
  const ui = { shows: [], orders: [], actions: [] };
  const ids = [...previous.shows.map(s => s.code), ...previous.orders.map(o => o.ref), ...previous.actions.map(a => a.ref)];
  const prefix = ["BOX", "LOG", "TIX", "ART", "NEW"].find(p => !ids.some(id => id.includes(p)));
  assert(prefix);
  let current;
  async function verify(step, reason) {
    current = step;
    await settle(step, reason);
    const expected = Object.fromEntries(Object.keys(ui).map(k => [k, [...ui[k], ...previous[k]]]));
    assert.deepEqual(await read(), expected, "Ticket ledger differs after " + step);
    await page.waitForFunction(visibleDesk, { ...ui, labels });
    const error = page.locator("#error");
    if (reason) {
      assert(await error.isVisible() && (await error.innerText()).includes(reason), "Missing persistent error");
    } else {
      assert(!await error.isVisible() || !(await error.innerText()).trim(), "Stale error after " + step);
    }
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Overflow after " + step);
    assert.deepEqual(errors, []);
    steps.push({ width: page.viewportSize().width, step, reason, ...structuredClone(ui) });
  }

  async function journey(width, height, suffix, filename) {
    const id = prefix + (engine === "webkit" ? "W" : "C") + suffix;
    const show = id + "S", other = id + "E", main = id + "O", pending = id + "P";
    await page.setViewportSize({ width, height });
    await page.goto(origin);
    await verify("打开票务台");
    const fields = ["show-code", "base", "order-ref", "show", "seats", "action-ref", "order", "kind", "seat", "target"];
    assert.deepEqual(await page.evaluate(ids => ids.filter(id => {
      const el = document.getElementById(id);
      return !el || !([...el.labels ?? []].some(n => n.textContent.trim()) || el.getAttribute("aria-label")?.trim() ||
        el.getAttribute("aria-labelledby")?.split(/\s+/).some(key => document.getElementById(key)?.textContent.trim()));
    }), fields), [], "Unlabelled fields");
    for (const [code, base] of [[show, 1000], [other, 500]]) {
      await fill({ "show-code": code, base });
      await submit("#create-show", "shows", { code, base });
      ui.shows.unshift({ code, base });
      await verify("新建场次 " + code);
    }
    async function hold(ref, code, seats, reason) {
      current = "锁座 " + ref;
      const data = { ref, show: code, seats };
      await fill({ "order-ref": ref, show: code, seats: seats.join(",") });
      await submit("#hold", "orders", data, reason);
      if (!reason) {
        const base = code === show ? 1000 : 500;
        const tickets = seats.map(seat => ({ seat, price: base * (3 - "ABC".indexOf(seat[0])), state: "locked" }));
        ui.orders.unshift({ ...data, status: "held", tickets, charged: 0, refunded: 0, net: 0 });
      }
      await verify(current + " · " + seats.join("、"), reason);
    }
    async function finish(ref, verb) {
      current = (verb === "pay" ? "确认收款 " : "取消订单 ") + ref;
      await submit('#orders [data-order="' + ref + '"] button[data-' + verb + '="' + ref + '"]',
        "orders/" + ref + "/" + verb, null);
      const order = ui.orders.find(o => o.ref === ref);
      const paid = verb === "pay";
      order.status = paid ? "paid" : "cancelled";
      for (const ticket of order.tickets) ticket.state = paid ? "valid" : "released";
      if (paid) order.charged = order.net = 4000;
      await verify(current);
    }
    async function act(letter, kind, seat, target, delta, reason) {
      const ref = id + letter;
      current = labels[kind] + " " + seat + (target ? " → " + target : "");
      const data = { ref, order: main, kind, seat, target };
      await page.locator("#kind").selectOption(kind);
      await fill({ "action-ref": ref, order: main, seat, ...(target && { target }) });
      await submit("#apply", "actions", data, reason);
      if (!reason) {
        const row = ui.orders.find(o => o.ref === main);
        const ticket = row.tickets.find(t => t.seat === seat && t.state === "valid");
        if (target) Object.assign(ticket, { seat: target, price: ticket.price + delta });
        else ticket.state = kind === "check" ? "used" : "refunded";
        row.charged += Math.max(0, delta);
        row.refunded += Math.max(0, -delta);
        row.net += delta;
        ui.actions.unshift({ ...data, delta });
      }
      await verify(current, reason);
    }

    await hold(main, show, ["A1", "C1"]);
    await hold(pending, show, ["B1", "A1"], "座位已占用");
    await hold(pending, show, ["B1"]);
    await hold(id + "D", other, ["A1"]);
    await finish(main, "pay");
    await act("M", "move", "A1", "B1", -1000, "座位已占用");
    await finish(pending, "cancel");
    await act("M", "move", "A1", "B1", -1000);
    await page.reload();
    await verify("刷新核对换座退款");
    await page.screenshot({ path: join(root, filename + "-exchange.png"), fullPage: true });
    await act("N", "move", "C1", "A1", 2000);
    await hold(id + "V", show, ["C1"]);
    await act("R", "refund", "B1", "", -2000);
    await act("G", "check", "A1", "", 0);
    await act("X", "refund", "A1", "", 0, "票不可操作");
    await hold(id + "F", show, ["A1"], "座位已占用");
    await hold(id + "F", show, ["B1"]);
    await page.reload();
    await verify("重载核对票款与核销状态");
    await page.screenshot({ path: join(root, filename + ".png"), fullPage: true });
  }
  try {
    await journey(1280, 850, "L", "desktop");
    await journey(390, 844, "M", "mobile");
  } catch (e) {
    const file = join(root, "ticket-ui-failure-" + engine);
    await page.screenshot({ path: file + ".png", fullPage: true });
    await writeFile(file + ".json", JSON.stringify({ current, completed: steps.length, errors }, null, 2));
    throw new Error("Ticket UI failed at " + current + " after " + steps.length + " steps", { cause: e });
  }
  await writeFile(join(root, "ticket-browser-" + engine + ".json"), JSON.stringify({ engine, steps }, null, 2));
  await saveReplay(browser, root, steps);
  console.log(engine, "verified", steps.length, "ticket snapshots and offline replay");
} finally {
  await browser.close();
}

// Python sends independent predictions. The delivered page must issue the
// writes, fetch its own snapshot and display the correct result at every step.
import assert from "node:assert/strict";
import { realpath, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { browserType } from "../e2e/browser.mjs";
import { deskBrowser } from "./desk-browser.mjs";
import { dispatchScreen } from "./dispatch-screen.mjs";
import { saveDispatchReplay } from "./dispatch-replay.mjs";

const [directory, address, ...extra] = process.argv.slice(2);
if (!directory || !/^http:\/\/127\.0\.0\.1:\d{1,5}\/?$/.test(address) || extra.length) {
  throw new Error("Usage: node check-dispatch.mjs <directory> <http://127.0.0.1:port> < plan.json");
}
const root = await realpath(directory);
const origin = new URL(address).origin;
let input = "";
process.stdin.setEncoding("utf8");
for await (const chunk of process.stdin) input += chunk;
const plan = JSON.parse(input);
assert.deepEqual([...new Set(plan.map(s => s.width))], [1280, 390]);
const fields = ["truck-code", "capacity", "cold-limit", "rate", "query-truck", "start", "end", "order-ref",
  "dry", "cold", "legs", "action-ref", "order", "kind", "version", "leg", "truck", "lost-dry", "lost-cold"];

function contract(actual, expected) {
  if (Array.isArray(expected)) {
    assert.equal(actual.length, expected.length);
    return actual.map((item, i) => contract(item, expected[i]));
  }
  if (expected && typeof expected === "object") {
    return Object.fromEntries(Object.keys(expected).map(k => [k, contract(actual[k], expected[k])]));
  }
  return actual;
}

const browser = await browserType.launch(), engine = browserType.name();
const log = [];
try {
  const { page, errors, submit, settle } = await deskBrowser(browser, origin);
  async function fill(values) {
    for (const [id, value] of Object.entries(values)) {
      const control = page.locator("#" + id);
      if (await control.evaluate(el => el.tagName === "SELECT")) await control.selectOption(String(value));
      else await control.fill(String(value));
    }
  }
  async function screen(step) {
    await settle(step.label, step.error || step.query);
    const response = await page.request.get(origin + "/api/desk", { maxRedirects: 0 });
    assert.equal(response.status(), 200);
    const current = contract(await response.json(), step.desk);
    assert.deepEqual(current, step.desk);
    let mismatch;
    const deadline = performance.now() + 4500;
    while ((mismatch = await page.evaluate(dispatchScreen, current))) {
      if (performance.now() > deadline) throw new Error("页面未反映账本变更 " + mismatch);
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(resolve)));
    }
    const error = page.locator("#error");
    if (step.error) assert(await error.isVisible() && (await error.innerText()).includes(step.error));
    else assert(!await error.isVisible() || !(await error.innerText()).trim(), "Stale business error");
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Horizontal overflow");
    assert.deepEqual(errors, []);
    return current;
  }
  async function act({ path, body, error, query, result }) {
    if (query) {
      await fill({ "query-truck": query.truck, start: query.start, end: query.end });
      const [response] = await Promise.all([page.waitForResponse(response => {
        const url = new URL(response.url());
        return url.pathname === "/api/trucks/" + query.truck + "/space" && response.request().method() === "GET" &&
          url.searchParams.get("start") === String(query.start) && url.searchParams.get("end") === String(query.end);
      }), page.locator("#search").click()]);
      assert.equal(response.status(), 200);
      assert.deepEqual(contract(await response.json(), result), result);
      await page.waitForFunction(({ free, cold_free }) => ["free", "cold-free"].every((key, i) => {
        const el = document.getElementById(key);
        return el?.getClientRects().length && el.innerText.trim() === String(i ? cold_free : free);
      }), result);
      return;
    }
    const target = path.slice("/api/".length);
    let button;
    if (target === "trucks") {
      await fill({ "truck-code": body.code, capacity: body.capacity, "cold-limit": body.cold_limit, rate: body.rate });
      button = "#create-truck";
    } else if (target === "orders") {
      const legs = body.legs.map(x => [x.truck, x.start, x.end].join(",")).join(";");
      await fill({ "order-ref": body.ref, dry: body.dry, cold: body.cold, legs });
      button = "#hold";
    } else if (target === "actions") {
      await fill({ "action-ref": body.ref, order: body.order, kind: body.kind, leg: body.leg, version: body.version });
      if (body.kind === "move") await fill({ truck: body.truck });
      if (body.kind === "receive") await fill({ "lost-dry": body.lost_dry, "lost-cold": body.lost_cold });
      button = "#apply";
    } else {
      const [, order, verb] = target.split("/");
      button = '#orders [data-order="' + order + '"] button[data-' + verb + '="' + order + '"]';
    }
    await submit(button, target, body, error);
  }
  let current;
  try {
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 880 });
      await page.goto(origin);
      await settle("first render");
      const missing = await page.evaluate(ids => ids.filter(id => !document.getElementById(id)?.labels?.length), fields);
      assert.deepEqual(missing, [], "Fields need associated labels");
      for (const step of plan.filter(s => s.width === width)) {
        current = step;
        await act(step);
        const desk = await screen(step);
        log.push({ ...step, desk });
      }
      await page.reload();
      await screen({ label: "reload", desk: current.desk });
      const file = "dispatch-" + engine + "-" + width + ".png";
      await page.screenshot({ path: join(root, file), fullPage: true, animations: "disabled" });
    }
    await page.setViewportSize({ width: 320, height: 680 });
    await screen({ label: "320px", desk: current.desk });
    await writeFile(join(root, "dispatch-browser-" + engine + ".json"), JSON.stringify(log));
    await saveDispatchReplay(browser, root, log);
    console.log(engine, log.length, "steps passed. Reload and 320px verified.");
  } catch (error) {
    console.error(engine, current?.width, current?.label, errors);
    await page.screenshot({ path: join(root, "dispatch-failure-" + engine + ".png"), fullPage: true }).catch(() => {});
    throw error;
  }
} finally {
  await browser.close();
}

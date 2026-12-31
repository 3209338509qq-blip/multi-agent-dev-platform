// Save a local, read-only replay of observed browser steps. Check the HTML
// that will actually be handed off, including every truck and order selector.
import assert from "node:assert/strict";
import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

function verifyFrame(step, frame) {
  assert.equal(frame.overflow, false, step.label);
  if (step.error) assert.ok(frame.note.includes(step.error));
  if (step.query) {
    assert.equal(frame.truck, step.query.truck);
    assert.ok(frame.note.includes("还可装 " + step.result.free + " 箱，其中冷货最多 " + step.result.cold_free + " 箱"));
  }
  assert.equal(frame.orders.length, step.desk.orders.length);
  for (const item of frame.orders) {
    const order = step.desk.orders.find(o => o.ref === item.ref);
    assert.ok(order);
    assert.deepEqual(item.totals, [order.charged, order.refunded, order.net]);
    assert.deepEqual(item.states, order.segments.map(s => s.state));
    assert.deepEqual(item.fees, order.segments.map(s => s.fee + " 分"));
    assert.deepEqual(item.loads, order.segments.map(s => "普货 " + s.dry + "　冷货 " + s.cold));
  }
  assert.equal(frame.vehicles.length, step.desk.trucks.length);
  for (const { code, bars } of frame.vehicles) {
    const t = step.desk.trucks.find(row => row.code === code);
    assert.equal(bars.length, 4);
    const active = step.desk.orders.flatMap(o => o.segments).filter(s => s.truck === code && s.state !== "released");
    for (let i = 0; i < 4; i++) {
      const loaded = active.filter(s => s.start <= i + 1 && s.end > i + 1);
      const free = t.capacity - loaded.reduce((n, s) => n + s.dry + s.cold, 0);
      const cold = Math.min(free, t.cold_limit - loaded.reduce((n, s) => n + s.cold, 0));
      assert.deepEqual(bars[i], [free + " / " + t.capacity, cold + " / " + t.cold_limit]);
    }
  }
}

export async function saveDispatchReplay(browser, root, steps) {
  assert.ok(steps.length);
  const engine = browser.browserType().name();
  const file = join(root, "dispatch-replay-" + engine + ".html");
  const template = await readFile(new URL("./dispatch-replay.html", import.meta.url), "utf8");
  const payload = JSON.stringify({ engine, steps }).replaceAll("<", "\\u003c");
  await writeFile(file, template.replace("__DISPATCH__", () => payload));
  const page = await browser.newPage({ viewport: { width: 1280, height: 940 } });
  page.setDefaultTimeout(4500);
  const errors = [];
  try {
    page.on("pageerror", e => errors.push(e.message));
    await page.route(/^https?:/, route => {
      errors.push("Network request in replay");
      return route.abort();
    });
    await page.goto(pathToFileURL(file).href);
    assert.deepEqual(errors, []);
    const menu = page.locator("#steps");
    assert.equal(await menu.locator("option").count(), steps.length);
    const selected = Number(await menu.inputValue());
    assert.equal(await page.locator("#net").textContent(), "1620");
    await page.screenshot({ path: join(root, "dispatch-replay-" + engine + ".png"), fullPage: true });
    await page.locator("#conflict").press("Enter");
    assert.equal(Number(await menu.inputValue()), steps.findIndex((s,i) => s.error && i > selected));
    await page.locator("#position").press("Home");
    assert(await page.locator("#prev").isDisabled());
    await page.locator("#next").press("Enter");
    assert.equal(await menu.inputValue(), "1");
    await page.locator("#position").press("End");
    assert(await page.locator("#next").isDisabled());
    for (const width of [320, 390, 840, 1280]) {
      await page.setViewportSize({ width, height: 800 });
      const frames = await page.evaluate(() => {
        const get = id => document.getElementById(id);
        const choose = (el, value) => {
          el.value = value;
          el.dispatchEvent(new Event("change"));
        };
        function every(id, read) {
          const input = get(id);
          if (input.disabled) return [];
          return [...input.options].map(o => {
            choose(input, o.value);
            return read(o.value);
          });
        }
        return every("steps", () => ({
          truck: get("truck").value,
          note: get("note").textContent,
          overflow: document.documentElement.scrollWidth > innerWidth ||
            [...document.querySelectorAll("button,select")].some(el => el.getBoundingClientRect().height < 44),
          orders: every("order", ref => ({
            ref, totals: [...document.querySelectorAll("dd")].map(n => Number(n.textContent)),
            states: [...document.querySelectorAll("#route li")].map(n => n.dataset.status),
            fees: [...document.querySelectorAll("#route li div:last-child b")].map(n => n.textContent),
            loads: [...document.querySelectorAll("#route li div:first-child small")].map(n => n.textContent),
          })),
          vehicles: every("truck", code => ({
            code, bars: [...document.querySelectorAll(".bars")].map(n => [n.children[2].textContent, n.children[5].textContent]),
          })),
        }));
      });
      assert.equal(frames.length, steps.length);
      frames.forEach((frame, i) => verifyFrame(steps[i], frame));
    }
    assert.deepEqual(errors, []);
    console.log("Offline replay verified:", file);
  } finally {
    await page.close();
  }
}

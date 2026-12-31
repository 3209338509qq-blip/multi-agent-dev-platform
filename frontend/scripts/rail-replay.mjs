// Build a self-contained replay and verify the actual file delivered with the evidence.
import assert from "node:assert/strict";
import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const seats = ["A1", "A2", "A3", "B1", "B2", "B3"];
function checkFrame({ trains, orders, step, query }, frame, width) {
  assert.equal(frame.overflow, false, "Overflow at " + width + "px on " + step);
  assert.ok(!trains.length || trains.some(row => row.code === frame.train), "Missing train on " + step);
  const order = orders.find(row => row.ref === frame.order);
  assert.ok(!orders.length || order, "Missing order on " + step);
  assert.deepEqual(frame.totals, ["charged", "refunded", "net"].map(key => order?.[key] ?? null), step);
  assert.equal(frame.legs, order?.tickets.length ?? 0, step);

  const expected = [];
  const free = [];
  for (const seat of seats) {
    const occupied = orders.flatMap(row => row.tickets
      .filter(t => t.train === frame.train && t.seat === seat && ["locked", "valid", "used"].includes(t.state))
      .map(t => ({ ...t, owner: row.ref })));
    for (let station = 1; station < 5; station++) {
      const active = occupied.filter(t => t.start <= station && station < t.end);
      assert.ok(active.length <= 1, "Double booking on " + step);
      expected.push([active[0]?.state ?? (trains.length ? "free" : "none"), active[0]?.owner ?? ""]);
    }
    if (query && occupied.every(t => query.end <= t.start || query.start >= t.end)) free.push(seat);
  }
  assert.deepEqual(frame.seats, expected, "Wrong train occupancy on " + step);
  if (query) {
    assert.equal(frame.train, query.train);
    assert.deepEqual(free, query.available, "Inconsistent availability on " + step);
    assert.ok(frame.query.includes(free.join(" · ") || "无余座"), "Missing query result on " + step);
  }
}

export async function saveReplay(browser, root, steps) {
  assert.ok(steps.length, "Expected rail snapshots");
  const engine = browser.browserType().name();
  const file = join(root, "rail-replay-" + engine + ".html");
  const template = await readFile(new URL("./rail-replay.html", import.meta.url), "utf8");
  const payload = JSON.stringify({ engine, steps }).replaceAll("<", "\\u003c");
  await writeFile(file, template.replace("__REPLAY__", () => payload));
  const page = await browser.newPage({ viewport: { width: 320, height: 780 }, colorScheme: "dark" });
  page.setDefaultTimeout(4000);
  const errors = [];
  try {
    // WebKit's offline mode also disables local file URLs.
    await page.route(/^https?:/, route => {
      errors.push("Network request in rail replay");
      return route.abort();
    });
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(pathToFileURL(file).href);
    assert.deepEqual(errors, []);
    const menu = page.locator("#steps");
    assert.equal(await menu.locator("option").count(), steps.length);
    assert.ok(await page.locator("button, select").evaluateAll(nodes =>
      nodes.every(el => el.getBoundingClientRect().height >= 44)), "Small replay controls");
    const initial = Number(await menu.inputValue());
    const conflicts = steps.flatMap((s,i) => s.reason ? [i] : []);
    if (conflicts.length) {
      const target = conflicts.find(i => i > initial) ?? conflicts[0];
      await page.locator("#conflict").press("Enter");
      assert.equal(await menu.inputValue(), String(target));
      assert.ok((await page.locator("#summary").textContent()).includes(steps[target].reason));
    } else assert.ok(await page.locator("#conflict").isDisabled());
    await page.locator("#position").press("Home");
    assert.ok(await page.locator("#prev").isDisabled());
    if (steps.length > 1) {
      await page.locator("#next").press("Enter");
      assert.equal(await menu.inputValue(), "1");
    }
    await page.locator("#position").press("End");
    assert.ok(await page.locator("#next").isDisabled());
    const multi = steps.findIndex(s => s.orders.some(o => o.tickets.length > 1));
    if (multi >= 0) {
      const order = steps[multi].orders.find(o => o.tickets.length > 1);
      await menu.selectOption(String(multi));
      await page.locator("#order").selectOption(order.ref);
      await page.locator(".leg").nth(1).press("Enter");
      const ticket = order.tickets[1];
      assert.equal(await page.locator("#train").inputValue(), ticket.train);
      assert.ok((await page.locator("#detail").textContent()).includes(ticket.seat));
      await page.locator(".cell").first().press("ArrowRight");
      await page.locator(".cell:focus").press("ArrowDown");
      assert.equal(await page.locator(".cell").nth(5).getAttribute("aria-pressed"), "true");
    }
    // Batch DOM reads so long recordings need only a few browser round trips.
    for (const width of [320, 390, 1280]) {
      await page.setViewportSize({ width, height: 820 });
      if (width === 390) await page.emulateMedia({ colorScheme: "light" });
      const frames = await menu.evaluate(select => Array.from(select.options, (_,i) => {
        select.selectedIndex = i;
        select.dispatchEvent(new Event("change"));
        return {
          train: document.querySelector("#train").value,
          order: document.querySelector("#order").value,
          query: document.querySelector("#query").textContent,
          totals: [...document.querySelectorAll("#total dd")].map(el =>
            el.textContent === "—" ? null : Number(el.textContent.replaceAll(",", ""))),
          seats: [...document.querySelectorAll(".cell")].map(el => [el.dataset.state, el.dataset.owner]),
          legs: document.querySelectorAll(".leg").length,
          overflow: document.documentElement.scrollWidth > innerWidth,
        };
      }));
      frames.forEach((frame,i) => checkFrame(steps[i], frame, width));
    }
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
}

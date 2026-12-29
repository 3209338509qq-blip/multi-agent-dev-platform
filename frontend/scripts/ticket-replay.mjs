// Render and test the exact standalone file that accompanies the browser evidence.
import assert from "node:assert/strict";
import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

export async function saveReplay(browser, root, steps) {
  assert.ok(steps.length, "Expected ticket snapshots");
  const engine = browser.browserType().name();
  const target = join(root, "ticket-replay-" + engine + ".html");
  const template = await readFile(new URL("./ticket-replay.html", import.meta.url), "utf8");
  const payload = JSON.stringify({ engine, steps }).replaceAll("<", "\\u003c");
  await writeFile(target, template.replace("__REPLAY__", () => payload));

  const page = await browser.newPage({ viewport: { width:320, height:780 }, colorScheme:"dark" });
  const errors = [];
  page.setDefaultTimeout(3000);
  try {
    // WebKit's offline mode disallows file: URLs too. Disallow only remote routes.
    await page.route(/^https?:/, route => {
      errors.push("Network request in offline replay");
      return route.abort();
    });
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(pathToFileURL(target).href);
    const selector = page.locator("#steps");
    assert.equal(await selector.locator("option").count(), steps.length);
    assert.ok(await page.locator("select, .tools button").evaluateAll(controls =>
      controls.every(el => el.getBoundingClientRect().height >= 44)), "Small timeline controls");
    const initial = Number(await selector.inputValue());
    const conflicts = steps.flatMap((step,i) => step.reason ? [i] : []);
    if (conflicts.length) {
      const index = conflicts.find(i=>i>initial) ?? conflicts[0];
      await page.locator("#conflict").press("Enter");
      assert.equal(await selector.inputValue(), String(index));
      assert.ok((await page.locator("#summary").innerText()).includes(steps[index].reason));
    } else assert.ok(await page.locator("#conflict").isDisabled());
    await page.locator("#position").press("Home");
    assert.ok(await page.locator("#prev").isDisabled());
    if (steps.length > 1) {
      await page.locator("#next").press("Enter");
      assert.equal(await selector.inputValue(), "1");
    }
    await page.locator("#position").press("End");
    assert.ok(await page.locator("#next").isDisabled());
    const multi = steps.findIndex(step => step.shows.length > 1);
    if (multi >= 0) {
      await selector.selectOption(String(multi));
      const current = await page.locator("#show").inputValue();
      const other = steps[multi].shows.find(row => row.code !== current);
      await page.locator("#show").selectOption(other.code);
      const orders = steps[multi].orders.filter(row => row.show === other.code);
      assert.deepEqual(await page.locator("#orders code").allTextContents(), orders.map(row=>row.ref));
      await page.locator(".seat").first().press("ArrowRight");
      assert.equal(await page.locator(".seat[aria-pressed=true]").textContent(), "A2");
    }
    // Batch DOM reads to avoid one browser round trip per step.
    for (const width of [320,390,1280]) {
      await page.setViewportSize({ width, height:800 });
      if (width === 390) await page.emulateMedia({ colorScheme:"light" });
      const frames = await page.evaluate(() => {
        const select = document.querySelector("#steps");
        return Array.from(select.options, (_,i) => {
          select.selectedIndex = i;
          select.dispatchEvent(new Event("change"));
          return {
            show:document.querySelector("#show").value,
            totals:[...document.querySelectorAll("#total dd")].map(el => Number(el.textContent.replaceAll(",",""))),
            seats:[...document.querySelectorAll(".seat:not(:disabled)")].map(el => el.dataset.state),
            overflow:document.documentElement.scrollWidth > innerWidth,
          };
        });
      });
      for (const [i,frame] of frames.entries()) {
        const { shows,orders,step } = steps[i];
        const rows = orders.filter(row=>row.show===frame.show);
        assert.ok(!shows.length || shows.some(row=>row.code===frame.show), "Missing show at " + step);
        assert.equal(frame.overflow, false, "Overflow at " + width + "px on " + step);
        assert.deepEqual(frame.totals, ["charged","refunded","net"].map(key=>rows.reduce((sum,row)=>sum+row[key],0)));
        const seats = shows.length ? Array(18).fill("free") : [];
        for (const order of rows) {
          for (const {seat,state} of order.tickets) {
            if (["refunded","released"].includes(state)) continue;
            const index = "ABC".indexOf(seat[0]) * 6 + Number(seat[1]) - 1;
            assert.equal(seats[index], "free", "Seat sold twice on " + step);
            seats[index] = state;
          }
        }
        assert.deepEqual(frame.seats, seats, "Incorrect visible seating on " + step);
      }
    }
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
}

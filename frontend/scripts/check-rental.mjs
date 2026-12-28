// Exercise the delivered UI. Only the browser may write, and only one expected
// operation at a time. A separate reader checks the whole ledger after each step.
import assert from "node:assert/strict";
import { readFile, realpath, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { browserType } from "../e2e/browser.mjs";

const [directory, address, ...extra] = process.argv.slice(2);
if (!directory || !/^http:\/\/127\.0\.0\.1:\d{1,5}\/?$/.test(address) || extra.length) {
  throw new Error("Usage: node check-rental.mjs <directory> <http://127.0.0.1:port>");
}
const root = await realpath(directory);
const origin = new URL(address).origin;
const labels = { booked: "已预订", active: "已领用", partial: "部分归还", closed: "已结清", cancelled: "已取消" };
const fields = {
  assets: ["code", "daily", "deposit"],
  rentals: ["ref", "start", "end", "codes", "status", "fee", "deposit", "held", "damage", "refund"],
  returns: ["ref", "rental", "code", "damage", "refund"],
};

// This runs in the page. Check each amount within its record, not in a joined
// copy of the whole list. Ignore digits in dates and IDs, but count repeated 0s.
function visibleDesk({ assets, rentals, returns, labels }) {
  const visible = el => el instanceof HTMLElement && el.getClientRects().length &&
    getComputedStyle(el).visibility === "visible";
  const dates = /\d{4}[-./年]\d{1,2}[-./月]\d{1,2}日?/g;
  const numbers = (text, amounts) => {
    const values = (text.replace(dates, " ").replace(/[A-Z][A-Z0-9]*/g, " ")
      .replace(/(\d)[,，](?=\d{3}(?!\d))/g, "$1").match(/\d+(?:\.\d+)?/g) ?? []).map(Number);
    return amounts.every(amount => {
      const i = values.indexOf(amount);
      if (i < 0) return false;
      values.splice(i, 1);
      return true;
    });
  };
  function records(selector, rows, key, matches) {
    const list = document.querySelector(selector);
    if (!rows.length) return true;
    if (!visible(list)) return false;
    const candidates = [list, ...list.querySelectorAll("*")].filter(visible);
    return rows.every(row => candidates.some(el => {
      const text = el.innerText;
      return text.includes(row[key]) && !rows.some(other => other !== row && text.includes(other[key])) &&
        matches(text, row);
    }));
  }
  if (!records("#assets", assets, "code", (text, row) => numbers(text, [row.daily, row.deposit]))) return false;
  if (!records("#returns", returns, "ref", (text, row) => text.includes(row.rental) &&
    text.includes(row.code) && numbers(text, [row.damage, row.refund]))) return false;
  const cards = [...document.querySelectorAll("#rentals [data-rental]")].filter(visible);
  return rentals.every(row => {
    const found = cards.filter(card => card.dataset.rental === row.ref);
    if (found.length !== 1) return false;
    const card = found[0], text = card.innerText;
    if (!text.includes(row.ref) || !text.includes(labels[row.status]) ||
      !row.codes.every(code => text.includes(code))) return false;
    const spans = (text.match(dates) ?? []).map(date => date.match(/\d+/g).map(Number).join("-"));
    if (![row.start, row.end].every(date => spans.includes(date.split("-").map(Number).join("-")))) return false;
    if (!numbers(text, [row.fee, row.deposit, row.held, row.damage, row.refund])) return false;
    return ["pickup", "cancel"].every(action => {
      const buttons = [...card.querySelectorAll("button[data-" + action + "]:enabled")].filter(visible);
      return buttons.length === (row.status === "booked" ? 1 : 0) &&
        buttons.every(button => button.dataset[action] === row.ref);
    });
  });
}

async function saveReplay(browser, engine, steps) {
  const template = await readFile(new URL("./rental-replay.html", import.meta.url), "utf8");
  const target = join(root, "rental-replay-" + engine + ".html");
  const data = JSON.stringify({ engine, steps, labels }).replaceAll("<", "\\u003c");
  await writeFile(target, template.replace("__REPLAY__", () => data));
  // WebKit's offline flag blocks file: navigation as well as HTTP. Block
  // remote requests explicitly and exercise the actual saved document.
  const page = await browser.newPage({ viewport: { width: 320, height: 650 } });
  page.setDefaultTimeout(5000);
  const errors = [];
  await page.route(/^https?:/, route => {
    errors.push("Replay must not contact a server");
    return route.abort();
  });
  page.on("pageerror", error => errors.push(error.message));
  await page.goto(pathToFileURL(target).href);
  const state = page.locator("#steps");
  assert.equal(await state.locator("option").count(), steps.length);
  const selected = steps.findIndex(step => step.rentals.some(row => row.status === "partial"));
  assert.equal(await state.inputValue(), String(selected));
  await page.locator("#conflict").click();
  assert.ok((await page.locator("#summary").innerText()).includes("已拦截"));
  await page.locator("#position").press("Home");
  assert(await page.locator("#prev").isDisabled());
  await page.locator("#next").press("Enter");
  assert.equal(await state.inputValue(), "1");
  await page.locator("#position").press("End");
  assert(await page.locator("#next").isDisabled());
  for (const width of [320, 390, 1280]) {
    await page.setViewportSize({ width, height: 820 });
    for (const [i, step] of steps.entries()) {
      await state.selectOption(String(i));
      const view = await page.evaluate(() => ({
        overflow: document.documentElement.scrollWidth > innerWidth,
        totals: [...document.querySelectorAll("#total dd")].map(n => Number(n.textContent.replaceAll(",", ""))),
        cards: document.querySelectorAll("#cards article").length,
      }));
      assert.equal(view.overflow, false, "Overflow at " + width + "px on " + step.step);
      assert.equal(view.cards, step.rentals.length);
      assert.deepEqual(view.totals, ["held", "damage", "refund"].map(key =>
        step.rentals.reduce((sum, rental) => sum + rental[key], 0)));
    }
  }
  assert.deepEqual(errors, []);
  await page.close();
}

const browser = await browserType.launch();
try {
  const page = await browser.newPage({ serviceWorkers: "block" });
  page.setDefaultTimeout(10000);
  const errors = [], steps = [], inputIssues = [], pending = new Set();
  let allowed, refreshed = false;
  page.on("pageerror", error => errors.push(error.message));
  page.on("dialog", async dialog => {
    errors.push("Unexpected " + dialog.type() + " dialog");
    await dialog.dismiss();
  });
  page.on("request", request => {
    if (request.isNavigationRequest()) refreshed = false;
    if (new URL(request.url()).pathname.startsWith("/api/")) pending.add(request);
  });
  page.on("response", response => {
    if (response.request().method() === "POST") refreshed = false;
    if (response.request().method() === "GET" && response.status() === 200 &&
        new URL(response.url()).pathname === "/api/desk") refreshed = true;
  });
  page.on("requestfinished", request => pending.delete(request));
  page.on("requestfailed", request => {
    if (pending.delete(request)) errors.push("Failed API request: " + new URL(request.url()).pathname);
  });
  await page.context().routeWebSocket("**/*", socket => {
    errors.push("Unexpected WebSocket");
    return socket.close();
  });
  await page.context().route("**/*", async route => {
    const request = route.request(), url = new URL(request.url());
    try {
      assert.equal(url.origin, origin, "External resource requested");
      if (!["HEAD", "GET"].includes(request.method())) {
        assert.ok(request.method() === "POST" && allowed?.path === url.pathname, "Unexpected or duplicate write");
        if (allowed.body) assert.deepEqual(request.postDataJSON(), allowed.body);
        allowed.request = request;
        allowed = undefined;
      }
      const response = await route.fetch({ maxRedirects: 0 });
      assert.ok(response.status() < 300 || response.status() >= 400, "Unexpected redirect");
      await route.fulfill({ response });
    } catch (error) {
      errors.push(error.message);
      await route.abort();
    }
  });

  async function read() {
    const response = await page.request.get(origin + "/api/desk", { maxRedirects: 0 });
    assert.equal(response.status(), 200);
    const state = await response.json();
    return Object.fromEntries(Object.entries(fields).map(([list, keys]) =>
      [list, state[list].map(row => Object.fromEntries(keys.map(key => [key, row[key]])))]));
  }
  const previous = await read();
  const ui = { assets: [], rentals: [], returns: [] };
  const base = browserType.name() === "webkit" ? "UIW" : "UIC";
  let prefix = base;
  const taken = [...previous.assets.map(a => a.code), ...previous.rentals.map(r => r.ref), ...previous.returns.map(r => r.ref)];
  for (let i = 1; taken.some(id => id.includes(prefix)); i++) prefix = base + i.toString(36).toUpperCase();
  assert.ok(prefix.length <= 14, "No free UI identifier prefix");

  async function check(step, reason) {
    // An independent GET must never substitute for an application refresh.
    const deadline = performance.now() + 10000;
    do {
      await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
      assert.deepEqual(errors, []);
      assert.ok(performance.now() < deadline, "Incomplete refresh after " + step);
    } while (pending.size || (!reason && !refreshed));
    const expected = Object.fromEntries(Object.keys(ui).map(k => [k, [...ui[k], ...previous[k]]]));
    assert.deepEqual(await read(), expected, "Ledger mismatch after " + step);
    await page.waitForFunction(visibleDesk, { ...ui, labels }).catch(async cause => {
      const actions = [];
      for (const { ref, status } of ui.rentals) {
        const card = page.locator('#rentals [data-rental="' + ref + '"]:visible');
        for (const key of ["pickup", "cancel"]) {
          const enabled = await card.locator("button[data-" + key + "]:visible:enabled")
            .evaluateAll((nodes, attr) => nodes.map(n => n.getAttribute(attr)), "data-" + key);
          if (status === "booked" ? enabled.length !== 1 || enabled[0] !== ref : enabled.length !== 0) {
            actions.push({ ref, status, action: key, enabled });
          }
        }
      }
      const name = "rental-ui-failure-" + browserType.name();
      await page.screenshot({ path: join(root, name + ".png") });
      await writeFile(join(root, name + ".json"), JSON.stringify({ step, actions, completedSteps: steps.length }, null, 2));
      throw new Error("Visible ledger differs after " + step + (actions.length
        ? ". Unexpected actions: " + JSON.stringify(actions) : ". Check visible dates, amounts and status."), { cause });
    });
    if (reason) {
      const error = page.locator("#error");
      assert.ok(await error.isVisible() && (await error.innerText()).includes(reason), "Lost error: " + reason);
    } else {
      for (const message of ["档期冲突", "设备未归还", "扣款超过押金"]) {
        assert.ok(!await page.locator("#error").filter({ hasText: message }).isVisible(), "Stale error: " + message);
      }
    }
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Overflow after " + step);
    assert.deepEqual(errors, []);
    steps.push({ width: page.viewportSize().width, step, reason, rentals: structuredClone(ui.rentals) });
  }

  async function fill(values) {
    for (const [id, value] of Object.entries(values)) await page.locator("#" + id).fill(String(value));
  }
  async function checkInputs() {
    const ids = ["asset-code", "daily", "deposit", "rental-ref", "start", "end", "codes",
      "return-ref", "rental", "code", "damage"];
    const issues = await page.evaluate(ids => {
      const found = [], named = element => !!element?.textContent.trim();
      for (const id of ids) {
        const field = document.getElementById(id);
        if (!field) {
          found.push("Missing #" + id);
          continue;
        }
        if (!field.getAttribute("aria-label")?.trim() && ![...(field.labels ?? [])].some(named) &&
            !field.getAttribute("aria-labelledby")?.split(/\s+/).some(ref => named(document.getElementById(ref)))) {
          found.push("Missing accessible label on #" + id);
        }
        if (["start", "end"].includes(id) && field.type !== "date") found.push("Expected date input #" + id);
      }
      return found;
    }, ids);
    // Missing labels need not hide independent errors later in the workflow.
    for (const issue of issues) {
      const message = page.viewportSize().width + "px: " + issue;
      console.warn(message);
      inputIssues.push(message);
    }
  }
  async function submit(selector, path, body, reason) {
    const attempt = { path: "/api/" + path, body };
    allowed = attempt;
    const button = page.locator(selector);
    if (reason) {
      // Client-side rejection is also valid when it uses the current snapshot.
      await button.click();
      await page.locator("#error").filter({ hasText: reason }).waitFor();
    } else {
      await Promise.all([
        page.waitForResponse(r => new URL(r.url()).pathname === attempt.path && r.request().method() === "POST"),
        button.click(),
      ]);
    }
    allowed = undefined;
    assert.deepEqual(errors, []);
    if (attempt.request) {
      const response = await attempt.request.response();
      assert.equal(response.status(), reason ? 409 : body ? 201 : 200, "POST " + path);
      if (reason) assert.equal((await response.json()).detail, reason);
    } else assert.ok(reason, "The UI did not submit " + path);
  }

  for (const [width, height, file, suffix] of [[1280, 850, "desktop", "D"], [390, 844, "mobile", "M"]]) {
    await page.setViewportSize({ width, height });
    await page.goto(origin + "/");
    await check("initial load");
    await checkInputs();
    const id = prefix + suffix, a = id + "A", b = id + "B";
    for (const asset of [{ code: a, daily: 1200, deposit: 5000 }, { code: b, daily: 300, deposit: 2000 }]) {
      await fill({ "asset-code": asset.code, daily: asset.daily, deposit: asset.deposit });
      await submit("#register", "assets", asset);
      ui.assets.unshift(asset);
      await check("register " + asset.code);
    }
    async function book(ref, start, end, codes, fee, deposit, reason) {
      await fill({ "rental-ref": ref, start, end, codes: codes.join(",") });
      const request = { ref, start, end, codes };
      await submit("#book", "rentals", request, reason);
      const row = { ...request, status: "booked", fee, deposit, held: 0, damage: 0, refund: 0 };
      if (!reason) ui.rentals.unshift(row);
      await check("book " + ref, reason);
      if (reason) assert.equal(await page.locator('#rentals [data-rental="' + ref + '"]:visible').count(), 0);
      return row;
    }
    async function act(row, action, reason) {
      const button = '#rentals [data-rental="' + row.ref + '"] button[data-' + action + '="' + row.ref + '"]:visible';
      await submit(button, "rentals/" + row.ref + "/" + action, null, reason);
      if (!reason) Object.assign(row, action === "pickup" ? { status: "active", held: row.deposit } : { status: "cancelled" });
      await check(action + " " + row.ref, reason);
    }
    async function giveBack(ref, row, code, damage, deposit, reason) {
      await fill({ "return-ref": ref, rental: row.ref, code, damage });
      const request = { ref, rental: row.ref, code, damage };
      await submit("#give-back", "returns", request, reason);
      if (!reason) {
        ui.returns.unshift({ ...request, refund: deposit - damage });
        row.held -= deposit;
        row.damage += damage;
        row.refund += deposit - damage;
        row.status = row.held ? "partial" : "closed";
      }
      await check("return " + ref, reason);
      if (reason) assert.ok(!(await page.locator("#returns").innerText()).includes(ref));
    }

    const first = await book(id + "F", "2028-02-28", "2028-03-02", [b, a], 4500, 7000);
    await book(id + "N", "2028-03-01", "2028-03-03", [a], 2400, 5000, "档期冲突");
    const next = await book(id + "N", "2028-03-02", "2028-03-03", [a], 1200, 5000);
    await act(first, "pickup");
    await act(next, "pickup", "设备未归还");
    await giveBack(id + "P", first, a, 5001, 5000, "扣款超过押金");
    await giveBack(id + "P", first, a, 250, 5000);
    await page.reload();
    await check("reload after partial settlement");
    await page.screenshot({ path: join(root, file + "-partial.png"), fullPage: true });
    await act(next, "pickup");
    const other = await book(id + "C", "2028-03-04", "2028-03-05", [a, b], 1500, 7000);
    await act(other, "cancel");
    await giveBack(id + "Q", first, b, 0, 2000);
    await giveBack(id + "R", next, a, 5000, 5000);
    await page.reload();
    await check("reload after final settlement");
    await page.screenshot({ path: join(root, file + ".png"), fullPage: true });
  }
  assert.deepEqual(errors, []);
  const engine = browserType.name();
  await writeFile(join(root, "rental-browser-" + engine + ".json"),
    JSON.stringify({ engine, inputIssues, steps, ...ui }, null, 2));
  assert.deepEqual(inputIssues, [], inputIssues.join("\n"));
  await saveReplay(browser, engine, steps);
  console.log(engine, "verified", steps.length, "rental snapshots including overlap, possession, damage, cancellation and settlement at 1280px and 390px");
} finally {
  await browser.close();
}

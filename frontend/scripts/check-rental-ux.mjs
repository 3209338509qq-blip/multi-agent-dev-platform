// Run only on the reviewed example's disposable database, after its contract checks.
import assert from "node:assert/strict";
import { realpath, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { browserType } from "../e2e/browser.mjs";

const [directory, address, ...extra] = process.argv.slice(2);
if (!directory || !/^http:\/\/127\.0\.0\.1:\d{1,5}\/?$/.test(address) || extra.length) {
  throw new Error("Usage: node check-rental-ux.mjs <directory> <http://127.0.0.1:port>");
}
const root = await realpath(directory);
const origin = new URL(address).origin;
const desk = origin + "/api/desk";
const engine = browserType.name(), id = engine === "webkit" ? "UXW" : "UXC";
const camera = { code: id + "STUDIOCAM2028", daily: 1275, deposit: 5400 };
const mic = { code: id + "BOOM", daily: 225, deposit: 1800 };
const spare = { code: id + "LIGHT", daily: 500, deposit: 2500 };
const rental = { ref: id + "ORDER", start: "2028-02-28", end: "2028-03-02", codes: [camera.code, mic.code] };
const receipt = { ref: id + "BACK", rental: rental.ref, code: camera.code, damage: 135 };
const widths = [320, 360, 390, 430, 540, 679, 680, 681, 768, 899, 900, 901, 1024, 1040, 1041, 1280, 1440];

const browser = await browserType.launch();
try {
  const page = await browser.newPage({
    viewport: { width: 390, height: 844 }, colorScheme: "dark", serviceWorkers: "block",
  });
  page.setDefaultTimeout(10000);
  const errors = [], writes = [];
  let expected, dropRead = false;
  page.on("pageerror", e => errors.push(e.message));
  page.on("dialog", async dialog => {
    errors.push("Unexpected " + dialog.type());
    await dialog.dismiss();
  });
  await page.context().routeWebSocket("**/*", socket => {
    errors.push("Unexpected WebSocket");
    return socket.close();
  });
  await page.context().route("**/*", async route => {
    const request = route.request();
    let interrupt = false;
    try {
      assert.equal(new URL(request.url()).origin, origin, "External request");
      if (request.method() === "POST") {
        assert.equal(request.url(), expected?.url, "Unexpected or duplicate write");
        if (expected.body) assert.deepEqual(request.postDataJSON(), expected.body);
        interrupt = expected.interrupt;
        writes.push(new URL(request.url()).pathname);
        expected = undefined;
      } else {
        assert.equal(request.method(), "GET");
        if (dropRead && request.url() === desk) {
          dropRead = false;
          return route.fulfill({ status: 503, json: { detail: "temporarily unavailable" } });
        }
      }
      const response = await route.fetch({ maxRedirects: 0 });
      assert.ok(response.ok(), "Unexpected HTTP " + response.status());
      if (interrupt) dropRead = true;
      return route.fulfill({ response });
    } catch (error) {
      errors.push(error.message);
      return route.abort();
    }
  });

  const field = selector => page.locator(selector);
  const capture = name => page.screenshot({ path: join(root, "rental-ux-" + name + ".png"), animations: "disabled" });
  const slot = item => field("#assets button.slot-name").filter({ hasText: item.code });
  const days = (item, state) => field('[data-asset="' + item.code + '"] [data-slot="' + state + '"]');
  const card = field('[data-rental="' + rental.ref + '"]');
  const cards = field("#rentals [data-rental]:visible");
  async function snapshot(action, status = 200) {
    const [response] = await Promise.all([page.waitForResponse(desk), action()]).catch(error => {
      assert.deepEqual(errors, []);
      throw error;
    });
    assert.equal(response.status(), status);
    assert.deepEqual(errors, []);
    return response.json();
  }
  async function post(button, path, body, interrupt = false) {
    const url = origin + "/api/" + path;
    expected = { url, body, interrupt };
    const [reply, data] = await Promise.all([
      page.waitForResponse(r => r.url() === url && r.request().method() === "POST"),
      snapshot(() => interrupt ? button.evaluate(node => { node.click(); node.click(); }) : button.click(),
        interrupt ? 503 : 200),
    ]);
    assert.equal(reply.status(), body ? 201 : 200);
    return data;
  }
  async function dates(start, end) {
    await field("#start").fill(start);
    await field("#end").fill(end);
    await field("#locate").click();
  }
  async function amounts(selector, ...expected) {
    const text = (await field(selector).innerText()).replace(/[,，]/g, "");
    const numbers = (text.match(/\d+/g) ?? []).map(Number);
    for (const n of expected) assert.ok(numbers.includes(n), "Missing " + n + " in " + text);
  }
  async function available(...items) {
    for (const item of [camera, mic, spare]) {
      await slot(item).waitFor({ state: items.includes(item) ? "visible" : "hidden" });
    }
  }

  const initial = await snapshot(() => page.goto(origin));
  const devices = [spare, mic, camera];
  assert.ok(!initial.assets.some(a => devices.some(d => d.code === a.code))
    && !initial.rentals.some(r => r.ref === rental.ref)
    && !initial.returns.some(r => r.ref === receipt.ref), "Use a fresh test ledger");
  assert.deepEqual(await field("input,select").evaluateAll(controls => controls
    .filter(el => !el.getAttribute("aria-label")?.trim() && ![...el.labels].some(l => l.textContent.trim()))
    .map(el => el.id)), [], "Missing input labels");
  for (const item of devices) {
    await field("#asset-code").fill(item.code);
    await field("#deposit").fill(String(item.deposit));
    if (item === spare) {
      await field("#daily").fill("100");
      for (const bad of [camera.code + "Z", "Aß"]) {
        await field("#asset-code").fill(bad);
        assert.equal(await field("#asset-code").inputValue(), bad, "Do not truncate pasted identifiers");
        await field("#register").click();
        await field('#asset-code[aria-invalid="true"]:focus').waitFor();
        assert.deepEqual(writes, []);
      }
      await field("#asset-code").fill(item.code);
      await field("#daily").fill("12.5");
      await field("#register").click();
      await field('#daily[aria-invalid="true"]:focus').waitFor();
      await field("#error").filter({ hasText: /整数/ }).waitFor();
      assert.deepEqual(writes, []);
    }
    await field("#daily").fill(String(item.daily));
    await post(field("#register"), "assets", item);
    await slot(item).waitFor();
  }
  await field("#rental-ref").fill(rental.ref);
  await dates(rental.start, rental.end);
  const week = await field("#period").innerText();
  await field("#next").click();
  assert.notEqual(await field("#period").innerText(), week);
  await field("#prev").click();
  assert.equal(await field("#period").innerText(), week);
  assert.equal(await field("#start").inputValue(), rental.start);
  assert.equal(await field("#end").inputValue(), rental.end);
  for (const [item, pressed, codes] of [[camera, true, [camera.code]], [camera, false, []],
    [camera, true, [camera.code]], [mic, true, rental.codes]]) {
    await slot(item).press("Enter");
    assert.equal(await slot(item).getAttribute("aria-pressed"), String(pressed));
    assert.equal((await field("#codes").inputValue()).replace(/\s/g, ""), codes.join(","));
  }
  await amounts("#quote", 3, 4500, 7200);
  const booked = await post(field("#book"), "rentals", rental);
  const quoted = { ...rental, fee: 4500, deposit: 7200, held: 0, damage: 0, refund: 0, status: "booked" };
  assert.deepEqual(booked.rentals, [quoted, ...initial.rentals]);
  await card.waitFor();
  assert.deepEqual(await snapshot(() => page.reload()), booked);
  await card.waitFor();
  assert.equal(await field("#start").inputValue(), rental.start);
  assert.equal(await field("#end").inputValue(), rental.end);
  assert.equal(await field("#period").innerText(), week);
  assert.ok(!await page.evaluate(key => JSON.stringify([localStorage, sessionStorage]).includes(key), id));
  assert.equal(await days(camera, "booked").count(), 3);
  assert.equal(await days(mic, "booked").count(), 3);
  await days(camera, "booked").first().press("Enter");
  await card.and(field(":focus")).waitFor();
  await field("#available").check();
  await available(spare);
  await dates(rental.end, "2028-03-03");
  await available(camera, mic, spare);
  await dates(rental.start, rental.end);
  await available(spare);
  await field("#available").uncheck();

  await post(card.locator("button[data-pickup]"), "rentals/" + rental.ref + "/pickup", null);
  const assist = item => card.locator("button[data-return]").filter({ hasText: item.code });
  await assist(camera).click();
  await field("#return-ref:focus").waitFor();
  assert.equal(await days(mic, "active").count(), 3);
  assert.equal(await field("#rental").inputValue(), rental.ref);
  assert.equal(await field("#code").inputValue(), camera.code);
  await field("#return-ref").fill(receipt.ref);
  await field("#damage").fill(String(receipt.damage));
  await amounts("#refund", 5265);

  // An accidental tap on a different asset must not transfer the deduction
  // or silently erase a partially filled return document.
  await assist(mic).click();
  await field("#keep-return:focus").waitFor();
  assert(await field("#give-back").isDisabled());
  await field("#keep-return").press("Enter");
  assert.equal(await field("#code").inputValue(), camera.code);
  assert.equal(await field("#return-ref").inputValue(), receipt.ref);
  assert.equal(await field("#damage").inputValue(), String(receipt.damage));
  await assist(mic).click();
  await field("#replace-return").click();
  assert.equal(await field("#code").inputValue(), mic.code);
  assert.equal(await field("#return-ref").inputValue(), "");
  assert.equal(await field("#damage").inputValue(), "0");
  await assist(camera).click();
  await field("#return-ref").fill(receipt.ref);
  await field("#damage").fill(String(receipt.damage));
  await amounts("#refund", 5265);

  // Drop the read after a committed deduction. Both clicks together and the
  // recovery must produce one POST and exactly one new entry in the ledger.
  const before = writes.length;
  await post(field("#give-back"), "returns", receipt, true);
  await field("#error").filter({ hasText: /无需重复提交/ }).waitFor();
  await field("#retry").waitFor();
  await capture("retry");
  for (const selector of ["#quote", "#refund"]) {
    const text = await field(selector).innerText();
    assert.match(text, /待刷新/);
    assert.doesNotMatch(text, /5,?265/);
  }
  // Rebuilding either list must not accidentally re-enable its new buttons.
  await field("#query").fill(receipt.rental);
  await field("#locate").click();
  for (const button of [field("#register"), field("#book"), field("#give-back"), assist(camera), slot(mic)]) {
    assert.ok(await button.isDisabled(), "A stale ledger must not accept more writes");
  }
  const recovered = await snapshot(() => field("#retry").click());
  assert.deepEqual(writes.slice(before), ["/api/returns"]);
  await field("#retry").waitFor({ state: "hidden" });
  await field("#error").filter({ hasText: /\S/ }).waitFor({ state: "hidden" });
  assert.deepEqual(recovered, {
    assets: [...devices].reverse().concat(initial.assets),
    rentals: [{ ...quoted, status: "partial", damage: 135, held: 1800, refund: 5265 }, ...initial.rentals],
    returns: [{ ...receipt, refund: 5265 }, ...initial.returns],
  });
  await assist(camera).waitFor({ state: "hidden" });
  await assist(mic).waitFor();
  assert.equal(await days(camera, "active").count(), 0);
  assert.equal(await days(mic, "active").count(), 3);
  const originalHeld = initial.rentals.reduce((sum, row) => sum + row.held, 0);
  await amounts("#held", originalHeld + 1800);
  await field("#available").check();
  await available(camera, spare);
  await field("#available").uncheck();
  await field("#query").fill(receipt.ref.toLowerCase());
  await card.waitFor();
  assert.equal(await cards.count(), 1);
  await field("#state").selectOption("closed");
  assert.equal(await cards.count(), 0);
  await field("#clear").click();
  await field("#query:focus").waitFor();
  assert.equal(await field("#query").inputValue(), "");
  assert.equal(await field("#state").inputValue(), "");
  assert.equal(await cards.count(), recovered.rentals.length);
  await field("#query").fill(mic.code);
  assert.equal(await cards.count(), 1);
  await assist(mic).click();
  assert.equal(await field("#code").inputValue(), mic.code);
  assert.equal(await field("#damage").inputValue(), "0");
  assert.equal(await field("#return-ref").inputValue(), "");
  await amounts("#refund", 1800);

  for (const width of widths) {
    if (width === 681) await page.emulateMedia({ colorScheme: "light" });
    await page.setViewportSize({ width, height: width <= 680 ? 844 : 1050 });
    assert.deepEqual(await page.evaluate(() => [document.documentElement, ...document.querySelectorAll(
      ".panel,.asset,.ticket,.days,.price",
    )].filter(el => el.scrollWidth > el.clientWidth + 1).map(el => el.id || el.className || el.tagName)),
    [], "Overflow at " + width + "px");
    if (width === 390) {
      await field('nav button[data-jump="list"]').click();
      await field("#list:focus").waitFor();
      await card.scrollIntoViewIfNeeded();
      await capture("mobile");
    }
  }
  await page.evaluate(() => window.scrollTo(0, 0));
  await capture("desktop");
  assert.deepEqual(errors, []);
  await writeFile(join(root, "rental-ux-" + engine + ".json"), JSON.stringify({ engine, widths, writes,
    returned: recovered.returns[0], rental: recovered.rentals[0] }, null, 2));
  console.log(engine, "verified rental calendar, quote, return assistance, double submission, read-only retry, filters and", widths.length, "widths");
} finally {
  await browser.close();
}

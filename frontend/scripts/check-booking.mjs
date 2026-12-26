// Exercise the delivered page and API together through the disposable Compose gateway.
import assert from "node:assert/strict";
import { realpath } from "node:fs/promises";
import { join } from "node:path";
import { chromium } from "playwright";

const [directory, address, ...extra] = process.argv.slice(2);
if (!directory || !/^http:\/\/127\.0\.0\.1:\d{1,5}\/?$/.test(address) || extra.length) {
  throw new Error("Usage: node check-booking.mjs <directory> <http://127.0.0.1:port>");
}
const root = await realpath(directory);
const origin = new URL(address).origin;
const session = { code: "UI1", title: "星空观测 <A>", capacity: 1 };
const sessions = "/api/sessions";
const bookings = sessions + "/" + session.code + "/bookings";
const labels = { confirmed: "已确认", waiting: "候补中", cancelled: "已取消" };

const browser = await chromium.launch();
try {
  const page = await browser.newPage({
    viewport: { width: 1280, height: 850 }, serviceWorkers: "block",
  });
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("dialog", async dialog => {
    errors.push("Unexpected " + dialog.type() + " dialog");
    await dialog.dismiss();
  });
  await page.context().routeWebSocket("**/*", socket => socket.close());
  await page.context().route("**/*", async route => {
    if (new URL(route.request().url()).origin !== origin) return route.abort();
    // Redirects may skip the routing hook. This app needs no redirects.
    const response = await route.fetch({ maxRedirects: 0 });
    if (response.status() >= 300 && response.status() < 400) return route.abort();
    return route.fulfill({ response });
  });

  async function submit(button, path, body) {
    const method = body ? "POST" : "DELETE";
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === origin + path && r.request().method() === method),
      page.locator(button).click(),
    ]);
    assert.equal(response.status(), body ? 201 : 200, method + " " + path);
    if (body) {
      assert.deepEqual(response.request().postDataJSON(), body);
      return response.json();
    }
  }

  async function selectSession(code = session.code) {
    await page.locator("#sessions").filter({ hasText: session.title }).waitFor();
    await page.locator("#session").selectOption({ value: code });
  }

  async function readRows(code) {
    const response = await page.request.get(origin + sessions + "/" + code + "/bookings", { maxRedirects: 0 });
    assert.equal(response.status(), 200);
    return (await response.json()).map(({ id, user, status }) => ({ id, user, status }));
  }

  // Match the status to its user in the same visible record, whether cards or table rows.
  async function checkRows(expected, code = session.code, excluded = []) {
    await page.waitForFunction(({ expected, labels, code, excluded }) => {
      const list = document.querySelector("#bookings");
      if (document.querySelector("#session")?.value !== code || !list?.getClientRects().length) return false;
      if (excluded.some(user => list.innerText.includes(user))) return false;
      return expected.every(({ id, user, status }) => {
        const button = list.querySelector('button[data-cancel="' + id + '"]:enabled');
        if (Boolean(button?.getClientRects().length) !== (status !== "cancelled")) return false;
        return [...list.querySelectorAll("*")].some(row =>
          row.getClientRects().length && row.innerText?.includes(user) &&
          row.innerText.includes(labels[status]) && (!button || row.contains(button)) &&
          !expected.some(other => other.user !== user && row.innerText.includes(other.user)));
      });
    }, { expected, labels, code, excluded });
    assert.deepEqual(await readRows(code), expected);
  }

  await page.goto(origin + "/", { waitUntil: "networkidle" });
  for (const [key, value] of Object.entries(session)) await page.locator("#" + key).fill(String(value));
  await submit("#create", sessions, session);
  await selectSession();
  const expected = [];
  for (const user of ["LIN", "MEI", "CHEN"]) {
    await page.locator("#user").fill(user);
    const { id } = await submit("#book", bookings, { user });
    assert.ok(Number.isSafeInteger(id));
    expected.push({ id, user, status: expected.length ? "waiting" : "confirmed" });
    await checkRows(expected);
  }
  await page.screenshot({ path: join(root, "desktop.png"), fullPage: true });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator("#user").fill("MEI");
  await page.locator("#book").click();
  const error = page.locator("#error").filter({ hasText: "请勿重复报名" });
  await error.waitFor();
  // A background refresh must not erase the explanation or add a duplicate booking.
  await page.waitForLoadState("networkidle");
  assert.ok(await error.isVisible(), "Duplicate booking explanation disappeared after refresh");
  await checkRows(expected);

  const first = expected[0].id;
  await submit('button[data-cancel="' + first + '"]', bookings + "/" + first);
  expected[0].status = "cancelled";
  expected[1].status = "confirmed";
  await checkRows(expected);
  // The functional checks created B before Chromium opened. Its ID is allocated by the API.
  const other = await readRows("B");
  assert.equal(other.length, 1);
  assert.ok(Number.isSafeInteger(other[0].id));
  assert.equal(other[0].user, "甲");
  assert.equal(other[0].status, "confirmed");
  await selectSession("B");
  await checkRows(other, "B", expected.map(row => row.user));
  await selectSession();
  await checkRows(expected, session.code, ["甲"]);
  await page.reload({ waitUntil: "networkidle" });
  await selectSession();
  await checkRows(expected, session.code, ["甲"]);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Mobile page overflows");
  await page.screenshot({ path: join(root, "mobile.png"), fullPage: true });
  assert.deepEqual(errors, []);
  console.log("Chromium verified booking, duplicate rejection, FIFO promotion, session isolation, reload and mobile layout");
} finally {
  await browser.close();
}

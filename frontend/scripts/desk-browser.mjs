// Permit one expected write per user gesture. The browser must reload
// its own snapshot even when an independent reader checks the same API.
import assert from "node:assert/strict";

export async function deskBrowser(browser, origin) {
  const page = await browser.newPage({ serviceWorkers: "block" });
  page.setDefaultTimeout(10000);
  const errors = [], pending = new Set();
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

  async function settle(step, reason) {
    // An independent GET must never substitute for an application refresh.
    const deadline = performance.now() + 10000;
    do {
      await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
      assert.deepEqual(errors, []);
      assert.ok(performance.now() < deadline, "Incomplete refresh after " + step);
    } while (pending.size || (!reason && !refreshed));
  }

  async function fill(values) {
    for (const [id, value] of Object.entries(values)) await page.locator("#" + id).fill(String(value));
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

  return { page, errors, fill, submit, settle };
}

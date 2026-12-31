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
    const attempt = allowed;
    try {
      assert.equal(url.origin, origin, "External resource requested");
      if (!["HEAD", "GET"].includes(request.method())) {
        assert.ok(request.method() === "POST" && attempt?.path === url.pathname, "Unexpected or duplicate write");
        allowed = undefined;
        if (attempt.body) {
          // postDataJSON also parses text/plain, which FastAPI will reject.
          const type = request.headers()["content-type"]?.split(";")[0].trim() ?? "";
          assert.ok(/^application\/(?:[\w.+-]+\+)?json$/i.test(type),
            "POST " + url.pathname + " requires Content-Type: application/json with JSON.stringify");
          assert.deepEqual(request.postDataJSON(), attempt.body);
        }
        attempt.request = request;
      }
      const response = await route.fetch({ maxRedirects: 0 });
      assert.ok(response.status() < 300 || response.status() >= 400, "Unexpected redirect");
      await route.fulfill({ response });
    } catch (error) {
      errors.push(error.message);
      attempt?.fail(error);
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
    // A blocked request produces neither a response nor a business error on the page.
    const blocked = new Promise((_, reject) => { attempt.fail = reject; });
    allowed = attempt;
    const button = page.locator(selector);
    try {
      // Client-side rejection is also valid when it uses the current snapshot.
      const expected = reason
        ? button.click().then(() => page.locator("#error").filter({ hasText: reason }).waitFor())
        : Promise.all([
          page.waitForResponse(r => new URL(r.url()).pathname === attempt.path && r.request().method() === "POST"),
          button.click(),
        ]);
      await Promise.race([blocked, expected]);
    } catch (error) {
      if (!attempt.request && error.name === "TimeoutError" && await button.isDisabled({ timeout: 500 }).catch(() => false)) {
        const message = `Cannot submit POST ${attempt.path}: ${selector} is still disabled. ` +
          "Check that finishing the previous operation releases the form button, including after a list refresh.";
        throw new Error(message, { cause: error });
      }
      throw error;
    } finally {
      allowed = undefined;
    }
    assert.deepEqual(errors, []);
    if (attempt.request) {
      const response = await attempt.request.response();
      assert.equal(response.status(), reason ? 409 : body ? 201 : 200, "POST " + path);
      if (reason) assert.equal((await response.json()).detail, reason);
    } else assert.ok(reason, "The UI did not submit " + path);
  }

  return { page, errors, fill, submit, settle };
}

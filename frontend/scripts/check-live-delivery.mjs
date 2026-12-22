// Verify the generated page against the real FastAPI app without exposing a host port.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFile, realpath } from "node:fs/promises";
import { join } from "node:path";
import { chromium } from "playwright";

const [directory, mode, ...extra] = process.argv.slice(2);
if (!directory || (mode !== undefined && mode !== "--exported") || extra.length) {
  throw new Error("Usage: node check-live-delivery.mjs <directory> [--exported]");
}
const root = await realpath(directory);
const receipt = JSON.parse(await readFile(join(root, "evidence.json"), "utf8"));
assert.match(receipt.project_id, /^[a-f0-9]{32}$/);
// Compose has already checked HEAD in the container. Exercise only the downloaded snapshot.
const exported = mode === "--exported";
const project = exported ? join(root, "exported") : join(root, "projects", receipt.project_id);
const src = join(project, "src", "backend");
const html = join(project, "src", "frontend", "index.html");
assert.equal(await realpath(src), src);
assert.equal(await realpath(html), html);
assert.match(receipt.delivery.commit, /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/);
if (!exported) {
  const head = execFileSync("git", ["rev-parse", "HEAD"], { cwd: project, encoding: "utf8" }).trim();
  assert.equal(head, receipt.delivery.commit);
}
const pageSource = await readFile(html, "utf8");
const origin = "http://delivery.test";
const endpoint = origin + "/api/discount";
const handler = `
import json, sys
from fastapi.testclient import TestClient
from app import app
with TestClient(app) as client:
    result = client.post("/api/discount", content=sys.stdin.buffer.read(), headers={"Content-Type":"application/json"})
print(json.dumps([result.status_code, result.json()]))
`;

const browser = await chromium.launch();
try {
  const page = await browser.newPage({
    viewport: { width: 390, height: 844 }, serviceWorkers: "block", offline: true,
  });
  page.setDefaultTimeout(15000);
  const errors = [];
  let requests = 0;
  page.on("pageerror", error => errors.push(error.message));
  await page.context().routeWebSocket("**/*", socket => socket.close());
  await page.context().route("**/*", async route => {
    const request = route.request();
    if (request.url() === origin + "/" && request.isNavigationRequest()) {
      return route.fulfill({ contentType: "text/html; charset=utf-8", body: pageSource });
    }
    if (request.url() !== endpoint || request.method() !== "POST") return route.abort();
    try {
      assert.ok(++requests <= 2, "Unexpected additional calculation request");
      assert.match(request.headers()["content-type"] ?? "", /^application\/json(?:\s*;|$)/i);
      const input = request.postDataBuffer();
      assert.ok(input && input.length <= 4096, "Expected a small discount request");
      const response = execFileSync("docker", [
        "run", "--rm", "-i", "--network=none", "--pull=never", "--read-only",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--memory=512m", "--cpus=1",
        "--pids-limit=128", "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m",
        "--user", process.getuid() + ":" + process.getgid(), "-e", "HOME=/tmp",
        "-v", src + ":/work:ro", "-w", "/work", "madp-test:local", "python", "-B", "-c", handler,
      ], { input, timeout: 30000, encoding: "utf8" });
      const [status, body] = JSON.parse(response.trimEnd().split("\n").at(-1));
      await route.fulfill({ status, json: body });
    } catch (err) {
      errors.push(err.message);
      await route.fulfill({ status: 502, json: { detail: "Docker API check failed" } });
    }
  });

  async function calculate(price, discount, pay, saved) {
    await page.locator("#price").fill((price / 100).toFixed(2));
    await page.locator("#discount").fill(String(discount));
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === endpoint && r.request().method() === "POST", { timeout: 35000 }),
      page.getByRole("button", { name: /计算/ }).click(),
    ]);
    assert.deepEqual(errors, []);
    assert.equal(response.status(), 200);
    assert.deepEqual(response.request().postDataJSON(), { price_cents: price, discount });
    const result = await response.json();
    assert.equal(result.pay_cents, pay);
    assert.equal(result.saved_cents, saved);
    const amounts = [pay, saved].map(cents => (cents / 100).toFixed(2));
    await page.waitForFunction(values => {
      const rendered = document.body.innerText.match(/\d+\.\d{2}(?!\d)/g) ?? [];
      return values.every(value => rendered.includes(value));
    }, amounts);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }

  await page.goto(origin + "/");
  await calculate(1999, 15, 1699, 300);
  await page.screenshot({ path: join(root, "mobile.png"), fullPage: true });
  await page.setViewportSize({ width: 1280, height: 850 });
  await calculate(125, 10, 113, 12); // 112.5 cents rounds up.
  await page.screenshot({ path: join(root, "desktop.png"), fullPage: true });
  assert.deepEqual(errors, []);
  console.log("Chromium → Docker FastAPI verified 19.99 × 85% and 1.25 × 90%");
} finally {
  await browser.close();
}

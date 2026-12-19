// Verify the generated page against the real FastAPI app without exposing a host port.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFile, realpath } from "node:fs/promises";
import { join } from "node:path";
import { chromium } from "playwright";

const root = await realpath(process.argv[2]);
const receipt = JSON.parse(await readFile(join(root, "evidence.json"), "utf8"));
assert.match(receipt.project_id, /^[a-f0-9]{32}$/);
const project = join(root, "projects", receipt.project_id);
const src = join(project, "src", "backend");
const html = join(project, "src", "frontend", "index.html");
assert.equal(await realpath(src), src);
assert.equal(await realpath(html), html);
const head = execFileSync("git", ["rev-parse", "HEAD"], { cwd: project, encoding: "utf8" }).trim();
assert.equal(head, receipt.delivery.commit);
const pageSource = await readFile(html, "utf8");
const origin = "http://delivery.test";
const handler = `
import sys
from fastapi.testclient import TestClient
from app import app
with TestClient(app) as client:
    result = client.post("/api/discount", content=sys.stdin.buffer.read(), headers={"Content-Type":"application/json"})
    print(result.status_code)
    print(result.text)
`;

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, serviceWorkers: "block" });
  const errors = [];
  const replies = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.context().route("**/*", async route => {
    const request = route.request();
    if (request.url() === origin + "/" && request.isNavigationRequest()) {
      return route.fulfill({ contentType: "text/html; charset=utf-8", body: pageSource });
    }
    if (request.url() !== origin + "/api/discount" || request.method() !== "POST") return route.abort();
    try {
      const response = execFileSync("docker", [
        "run", "--rm", "-i", "--network=none", "--pull=never", "--read-only",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--memory=512m", "--cpus=1",
        "--pids-limit=128", "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m",
        "--user", process.getuid() + ":" + process.getgid(), "-e", "HOME=/tmp",
        "-v", src + ":/work:ro", "-w", "/work", "madp-test:local", "python", "-B", "-c", handler,
      ], { input: request.postDataBuffer(), timeout: 30000, encoding: "utf8" });
      const [status, ...body] = response.trim().split("\n");
      replies.push(JSON.parse(body.join("\n")));
      await route.fulfill({ status: Number(status), contentType: "application/json", body: body.join("\n") });
    } catch (err) {
      errors.push(err.message);
      await route.abort();
    }
  });
  await page.goto(origin + "/");
  await page.locator("#price").fill("19.99");
  await page.locator("#discount").fill("15");
  await page.getByRole("button", { name: /计算/ }).click();
  await page.waitForFunction(() => ["16.99", "3.00"].every(t => document.body.innerText.includes(t)),
    undefined, { timeout: 15000 }).catch(err => { throw new Error(errors.join("\n") || err.message); });
  assert.equal(replies[0]?.pay_cents, 1699);
  assert.equal(replies[0]?.saved_cents, 300);
  assert.deepEqual(errors, []);
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.screenshot({ path: join(root, "mobile.png"), fullPage: true });
  await page.setViewportSize({ width: 1280, height: 850 });
  await page.screenshot({ path: join(root, "desktop.png"), fullPage: true });
  console.log("Chromium → Docker FastAPI: 19.99, 15% → 16.99 + 3.00");
} finally {
  await browser.close();
}

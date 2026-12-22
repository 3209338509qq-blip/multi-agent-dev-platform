import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { createServer } from "vite";

const project = (id, name = id) => ({
  id, name, updated_at: "2026-05-01T00:00:00Z", status: "planning", tasks: [], config: {},
});

test("project synchronization", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const url = "http://127.0.0.1:" + vite.httpServer.address().port + "/#/projects/a";

  async function open(s) {
    const page = await browser.newPage();
    s.after(() => page.close());
    page.setDefaultTimeout(5000);
    await page.route("**/api/**", route => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith("/metrics")) return route.fulfill({ json: { total_runs: 0 } });
      if (path.endsWith("/artifacts")) return route.fulfill({ json: { files: [] } });
      if (path.endsWith("/preview/status")) return route.fulfill({ json: { running: false } });
      if (path.endsWith("/events")) return route.fulfill({ json: [] });
      if (/^\/api\/projects\/[ab]$/.test(path)) return route.fulfill({ json: project(path.at(-1)) });
      return route.fulfill({ status: 404, json: {} });
    });
    return page;
  }

  await t.test("estimated usage stays separate from provider counters", async s => {
    const page = await open(s);
    await page.routeWebSocket(/\/ws\/projects\//, () => {});
    await page.route("**/api/projects/a/metrics", route => route.fulfill({ json: {
      total_runs: 1, total_tokens: 0, total_duration_ms: 42, estimated_tokens: 12345,
      runs: [{ model: "text-bridge" }],
    } }));
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(url);
    const metrics = page.locator(".metrics-mini");
    await metrics.getByText("未提供").waitFor();
    await metrics.getByText(/未上报的用量约为 12,345 Token/).waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
  });

  await t.test("slow metrics never block project reads and an action supersedes stale responses", async s => {
    const page = await open(s);
    let socket;
    await page.routeWebSocket(/\/ws\/projects\//, ws => { socket = ws; });
    const metrics = Promise.withResolvers(), background = Promise.withResolvers();
    let holdDetails = false, submitted = false, details = 0, metricRequests = 0;
    await page.route("**/api/projects/a/metrics", async route => {
      metricRequests++;
      const runs = submitted ? 2 : 1;
      if (!submitted) await metrics.promise;
      return route.fulfill({ json: { total_runs: runs, total_tokens: runs * 100, total_duration_ms: 42, runs: [] } });
    });
    await page.route("**/api/projects/a", async route => {
      details++;
      const snapshot = project("a", submitted ? "新项目状态" : "原项目状态");
      if (holdDetails && !submitted) await background.promise;
      return route.fulfill({ json: snapshot });
    });
    await page.route("**/api/projects/a/run?*", route => {
      submitted = true;
      return route.fulfill({ json: { status: "running" } });
    });
    await page.goto(url);
    await page.getByRole("heading", { name: "原项目状态" }).waitFor();
    await page.getByText(/实时同步/).waitFor();
    const send = seq => socket.send(JSON.stringify({ type: "task_started", seq, ts: new Date().toISOString() }));
    holdDetails = true;
    const first = page.waitForRequest("**/api/projects/a");
    send(1);
    await first;
    for (let seq = 2; seq <= 50; seq++) send(seq);
    await page.locator('[data-event-seq="50"]').waitFor();
    // Allow the refresh window to pass while both reads are held.
    await page.waitForTimeout(200);
    assert.equal(details, 2);
    assert.equal(metricRequests, 1);
    await page.getByRole("button", { name: "运行 Agent" }).click();
    await page.getByRole("heading", { name: "新项目状态" }).waitFor();
    const tokens = page.locator(".metrics-mini strong").last();
    await tokens.filter({ hasText: "200" }).waitFor();
    const late = [page.waitForResponse("**/api/projects/a"), page.waitForResponse("**/api/projects/a/metrics")];
    metrics.resolve();
    background.resolve();
    for (const response of await Promise.all(late)) await response.finished();
    await page.waitForTimeout(100);
    assert.equal(await tokens.textContent(), "200");
    assert.equal(await page.locator("h1").textContent(), "新项目状态");
    assert.equal(await page.locator("[data-event-seq]").count(), 50);
  });

  await t.test("events during an active read trigger a follow-up and only the latest run supplies badges", async s => {
    const page = await open(s);
    let socket, reads = 0;
    await page.routeWebSocket(/\/ws\/projects\//, ws => { socket = ws; });
    const pending = Promise.withResolvers();
    await page.route("**/api/projects/a", async route => {
      const n = ++reads;
      if (n === 2) await pending.promise;
      return route.fulfill({ json: {
        ...project("a", "状态" + n),
        tasks: [{ id: "1", agent_role: "pm", dependency_ids: [], status: "running", title: "规划" }],
      } });
    });
    await page.goto(url);
    await page.getByText(/实时同步/).waitFor();
    const send = (seq, type, payload = {}) => socket.send(JSON.stringify({
      type, seq, task_id: "1", ts: new Date().toISOString(), payload,
    }));
    const active = page.waitForRequest("**/api/projects/a");
    send(1, "agent_started", { skill_ids: ["first"], run_tokens: 12, token_budget: 500 });
    await active;
    await page.getByText("技能 · first").waitFor();
    await page.getByText(/本次运行 Token 用量 12/).waitFor();
    send(2, "project_started");
    send(3, "agent_started", { skill_ids: ["second"] });
    await page.getByText("技能 · second").waitFor();
    assert.equal(await page.getByText(/本次运行 Token 用量/).count(), 0);
    await page.waitForTimeout(200);
    assert.equal(reads, 2);
    pending.resolve();
    await page.getByRole("heading", { name: "状态3" }).waitFor();
    const search = page.getByRole("searchbox", { name: "筛选事件类型" });
    await search.fill("project_started");
    await page.getByRole("button", { name: "交付记录" }).click();
    await page.getByRole("button", { name: "任务协作" }).click();
    assert.equal(await search.inputValue(), "project_started");
    assert.equal(await page.locator("[data-event-seq]").count(), 1);
  });

  await t.test("an empty REST replay recovers a failed load without WebSocket", async s => {
    const page = await open(s);
    await page.addInitScript(() => {
      window.WebSocket = class extends WebSocket {
        constructor(url, protocols) {
          if (String(url).includes("/ws/projects/")) throw new Error("websocket unavailable");
          super(url, protocols);
        }
      };
    });
    let offline = true;
    await page.route("**/api/projects/a", route => offline
      ? route.fulfill({ status: 503, json: { detail: "临时不可用" } }) : route.fallback());
    await page.goto(url);
    await page.getByRole("alert").filter({ hasText: "临时不可用" }).waitFor();
    offline = false;
    await page.getByRole("heading", { name: "a", exact: true }).waitFor({ timeout: 7000 });
    await page.getByText(/定时同步/).waitFor();
    assert.equal(await page.getByRole("alert").count(), 0);
  });

  await t.test("returning online refreshes a quiet project and leaving cancels stale reads", async s => {
    const page = await open(s);
    const pending = Promise.withResolvers();
    await page.routeWebSocket(/\/ws\/projects\//, ws => ws.onMessage(() => {}));
    await page.route("**/api/projects/a/metrics", async route => {
      await pending.promise;
      return route.fulfill({ json: { total_runs: 0 } });
    });
    let name = "初始名称";
    await page.route("**/api/projects/a", route => route.fulfill({ json: project("a", name) }));
    const metrics = page.waitForRequest("**/api/projects/a/metrics");
    await page.goto(url);
    await metrics;
    await page.getByRole("heading", { name }).waitFor();
    name = "另一窗口修改的名称";
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await page.getByRole("heading", { name }).waitFor();
    const cancelled = page.waitForEvent("requestfailed", req => req.url().endsWith("/projects/a/metrics"));
    try {
      await page.evaluate(() => { location.hash = "/projects/b"; });
      await page.getByRole("heading", { name: "b", exact: true }).waitFor();
      await cancelled;
    } finally {
      pending.resolve();
    }
  });

  await t.test("late delete completion cannot navigate away from a different project", async s => {
    const page = await open(s);
    await page.routeWebSocket(/\/ws\/projects\//, socket => socket.onMessage(() => {}));
    const remove = Promise.withResolvers();
    await page.route("**/api/projects/a?*", async route => {
      assert.equal(route.request().method(), "DELETE");
      await remove.promise;
      return route.fulfill({ json: { status: "deleted", project_id: "a" } });
    });
    await page.goto(url);
    await page.getByRole("button", { name: "删除项目" }).click();
    const request = page.waitForRequest(r => r.method() === "DELETE");
    await page.getByRole("button", { name: "确认删除" }).click();
    await request;
    await page.evaluate(() => { location.hash = "/projects/b"; });
    await page.getByRole("heading", { name: "b", exact: true }).waitFor();
    const deleted = page.waitForResponse(r => r.request().method() === "DELETE");
    remove.resolve();
    await (await deleted).finished();
    await page.waitForTimeout(100);
    assert.equal(new URL(page.url()).hash, "#/projects/b");
  });
});

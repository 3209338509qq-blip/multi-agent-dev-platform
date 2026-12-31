import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";
import { browserType } from "./browser.mjs";
import { workbenchOrigin } from "./workbench.mjs";

const detailsUrl = "**/api/projects/a?include_inputs=false";
const project = (id, name = id) => ({
  id, name, updated_at: "2026-05-01T00:00:00Z", status: "planning", tasks: [], config: {},
});

test("project synchronization", { timeout: 30000 }, async t => {
  const appOrigin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const url = appOrigin + "/#/projects/a";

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

  await t.test("run budget separates estimates, caps the bar and handles missing historical data", async s => {
    const page = await open(s);
    let socket, seq = 0;
    await page.routeWebSocket(/\/ws\/projects\//, ws => { socket = ws; });
    await page.setViewportSize({ width: 320, height: 640 });
    await page.goto(url);
    await page.getByText(/实时同步/).waitFor();
    const usage = (run_tokens, token_budget, estimated_tokens) => socket.send(JSON.stringify({
      type: "agent_completed", seq: ++seq, task_id: "1", ts: new Date().toISOString(),
      payload: { run_tokens, token_budget, estimated_tokens },
    }));
    const budget = page.locator(".run-budget");
    usage(1500, 2000, 500);
    await budget.getByText("剩余 500").waitFor();
    await budget.locator("summary").press("Enter");
    const amounts = budget.locator("dd");
    assert.deepEqual(await amounts.allTextContents(), ["1,000", "500"]);
    usage(1500, 1500, 1500);
    await budget.getByText("已达到预算").waitFor();
    usage(1500, 1000, 1500);
    await budget.getByText("超出预算 500").waitFor();
    assert.deepEqual(await amounts.allTextContents(), ["未提供", "1,500", "500"]);
    assert.equal(await budget.locator(".budget-track > span").evaluate(el => el.style.width), "100%");
    usage(12500000, 0, 13000000);
    await budget.getByText("未设上限").waitFor();
    await budget.getByText(/没有区分上报/).waitFor();
    assert.equal(await budget.locator(".budget-track").count(), 0);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
  });

  await t.test("role budgets reconcile independent retries, hide partial history and open only the current run", async s => {
    const page = await open(s);
    let socket, seq = 0;
    await page.routeWebSocket(/\/ws\/projects\//, ws => { socket = ws; });
    await page.route("**/api/projects/a/runs**", route => route.fulfill({ json: { items: [], total: 0 } }));
    await page.setViewportSize({ width: 320, height: 700 });
    await page.goto(url);
    await page.getByText(/实时同步/).waitFor();
    const send = (type, payload, run_id = null) => socket.send(JSON.stringify({
      type, seq: ++seq, task_id: null, run_id, ts: new Date().toISOString(), payload,
    }));
    const usage = (run_tokens, estimated_tokens) => ({ run_tokens, token_budget: 100000, estimated_tokens });
    const record = (role, total_tokens, attempt_estimated_tokens) => ({ role, total_tokens, attempt_estimated_tokens });
    send("project_started", usage(0, 0));
    send("agent_failed", { ...usage(45000, 45000), ...record("pm", 0, 45000) }, "earlier");
    send("project_failed", usage(45000, 45000));
    send("project_started", usage(0, 0));
    send("agent_failed", { ...usage(65000, 60000), ...record("backend", 5000, 10000) }, "retry");
    const budget = page.locator(".run-budget");
    await budget.getByText("剩余 35,000").waitFor();
    await budget.locator("summary").click();
    const roles = budget.getByRole("list", { name: "本次运行各角色用量" });
    assert.equal(await roles.count(), 0);
    send("agent_completed", { ...usage(65000, 60000), ...record("frontend", 0, 50000) }, "ui");
    await roles.getByText("前端开发").waitFor();
    send("agent_completed", { ...usage(120000, 115000), ...record("backend", 0, 55000) }, "api");
    send("project_completed", usage(120000, 115000));
    await budget.getByText("超出预算 20,000").waitFor();
    const items = roles.getByRole("listitem");
    assert.equal(await items.count(), 2);
    await items.first().getByText("后端开发 · 2 次").waitFor();
    await items.first().getByText("上报 5,000").waitFor();
    await items.first().getByText("估算 65,000").waitFor();
    await items.last().getByText("估算 50,000").waitFor();
    await budget.getByText(/软上限/).waitFor();
    const evidence = process.env.MADP_E2E_EVIDENCE_DIR;
    for (const width of [320, 375, 768, 1280]) {
      await page.setViewportSize({ width, height: 760 });
      await page.emulateMedia({ colorScheme: width === 320 ? "dark" : "light" });
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      assert(await budget.evaluate(node =>
        node.scrollWidth <= node.clientWidth && [...node.querySelectorAll("li")].every(el => el.scrollWidth <= el.clientWidth)));
      if (width <= 375) {
        assert(await budget.locator("button").evaluateAll(buttons => buttons.length === 2 &&
          buttons.every(el => !el.closest(".actions") && el.getBoundingClientRect().height >= 44 &&
            el.getBoundingClientRect().width >= 44)));
      }
      if (evidence && (width === 320 || width === 1280)) {
        await mkdir(evidence, { recursive: true });
        await budget.screenshot({ path: join(evidence, "role-budget-" + width + ".png"), animations: "disabled" });
      }
    }
    await budget.getByRole("button", { name: "查看本次执行记录" }).click();
    await page.waitForURL(/runs\?start=4$/);
    await page.locator(".run-scope select").waitFor();
    assert.equal(await page.locator(".run-scope select").inputValue(), "4");
    send("project_started", usage(0, 0));
    send("agent_completed", { ...usage(200, 200), role: "pm", total_tokens: 0 }, "old-format");
    await budget.getByText("剩余 99,800").waitFor();
    assert.equal(await roles.count(), 0);
    assert.equal(await budget.evaluate(node => node.open), false);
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
    await page.route(detailsUrl, async route => {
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
    const first = page.waitForRequest(detailsUrl);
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
    const late = [page.waitForResponse(detailsUrl), page.waitForResponse("**/api/projects/a/metrics")];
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
    await page.route(detailsUrl, async route => {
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
    const active = page.waitForRequest(detailsUrl);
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

  await t.test("the last event can recover a failed detail read even when the socket stays idle", async s => {
    const page = await open(s);
    let socket, reads = 0, metrics = 0;
    await page.routeWebSocket(/\/ws\/projects\//, ws => { socket = ws; });
    await page.route("**/api/projects/a/metrics", route => {
      metrics++;
      return route.fallback();
    });
    await page.route(detailsUrl, route => {
      const n = ++reads;
      if (n === 2) return route.fulfill({ status: 503, json: { detail: "详情服务忙" } });
      return route.fulfill({ json: { ...project("a"), status: n === 1 ? "reviewing" : "completed" } });
    });
    await page.goto(url);
    await page.getByText(/实时同步/).waitFor();
    await page.getByRole("button", { name: "取消运行" }).waitFor();
    socket.send(JSON.stringify({ type: "project_completed", seq: 1, ts: new Date().toISOString() }));
    await page.getByRole("alert").filter({ hasText: "详情服务忙" }).waitFor();
    await page.getByRole("button", { name: "继续迭代" }).waitFor();
    assert.equal(await page.getByRole("alert").count(), 0);
    assert.equal(reads, 3);
    assert.equal(metrics, 2, "successful metrics should not be retried");
    assert.equal(await page.locator("[data-event-seq]").count(), 1);
  });

  await t.test("metrics recover independently without reloading the project", async s => {
    const page = await open(s);
    let reads = 0, metrics = 0;
    await page.routeWebSocket(/\/ws\/projects\//, () => {});
    await page.route(detailsUrl, route => {
      reads++;
      return route.fallback();
    });
    await page.route("**/api/projects/a/metrics", route => ++metrics === 1
      ? route.fulfill({ status: 503, json: {} })
      : route.fulfill({ json: { total_runs: 1, total_tokens: 999, total_duration_ms: 42, runs: [] } }));
    await page.goto(url);
    await page.locator(".metrics-mini").getByText("999", { exact: true }).waitFor();
    assert.equal(reads, 1);
    assert.equal(metrics, 2);
  });

  await t.test("an invalid metrics response cannot blank the editor or trigger another project load", async s => {
    const page = await open(s);
    let reads = 0;
    let damaged = true;
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.routeWebSocket(/\/ws\/projects\//, () => {});
    await page.route(detailsUrl, route => {
      reads++;
      return route.fallback();
    });
    await page.route("**/api/projects/a/metrics", route => route.fulfill({ json: {
      total_runs: 1, runs: damaged ? [null] : [], total_tokens: 777,
    } }));
    await page.goto(url);
    const retry = page.getByRole("button", { name: "重试读取指标" });
    await retry.waitFor();
    await page.getByRole("heading", { name: "a", exact: true }).waitFor();
    assert.equal(await page.locator(".metrics-mini").count(), 0);
    damaged = false;
    await retry.click();
    await page.locator(".metrics-mini").getByText("777").waitFor();
    assert.equal(await retry.count(), 0);
    assert.equal(reads, 1);
    assert.deepEqual(errors, []);
  });

  await t.test("missing task dependencies keep the last usable project and support reload", async s => {
    const page = await open(s);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.routeWebSocket(/\/ws\/projects\//, () => {});
    let broken = false;
    const task = { id: "pm", agent_role: "pm", title: "整理联程需求", status: "pending" };
    await page.route(detailsUrl, route => route.fulfill({ json: {
      ...project("a", broken ? "不完整的项目" : "联程项目"),
      tasks: [broken ? task : { ...task, dependency_ids: [] }],
    } }));
    await page.goto(url);
    const row = page.locator(".task-row").filter({ hasText: task.title });
    await row.waitFor();
    broken = true;
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    const alert = page.getByRole("alert").filter({ hasText: "数据不完整" });
    await alert.waitFor();
    assert(await row.isVisible());
    assert(await page.getByRole("heading", { name: "联程项目", exact: true }).isVisible());
    broken = false;
    await alert.getByRole("button", { name: "重新加载" }).click();
    await alert.waitFor({ state: "hidden" });
    assert(await row.isVisible());
    assert.deepEqual(errors, []);
  });

  await t.test("persistent failures stop retrying and leave manual reload available", async s => {
    const page = await open(s);
    await page.clock.install();
    // This case isolates detail retries on a healthy but quiet connection.
    await page.routeWebSocket(/\/ws\/projects\//, ws => {
      ws.onMessage(data => {
        if (JSON.parse(data).type === "ping") ws.send(JSON.stringify({ type: "pong" }));
      });
    });
    let reads = 0;
    await page.route(detailsUrl, route => ++reads <= 4
      ? route.fulfill({ status: 503, json: { detail: "服务忙 " + reads } })
      : route.fallback());
    await page.goto(url);
    const alert = page.getByRole("alert");
    await alert.filter({ hasText: "服务忙 1" }).waitFor();
    for (let n = 2; n <= 4; n++) {
      await page.clock.fastForward(15000);
      await alert.filter({ hasText: "服务忙 " + n }).waitFor();
    }
    await page.clock.fastForward(60000);
    await alert.getByRole("button", { name: "重新加载" }).click();
    await page.getByRole("heading", { name: "a", exact: true }).waitFor();
    assert.equal(reads, 5);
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
    await page.route("**/api/projects/a/events?*", route => {
      offline = false;
      return route.fallback();
    });
    await page.route(detailsUrl, route => offline
      ? route.fulfill({ status: 503, json: { detail: "临时不可用" } }) : route.fallback());
    await page.goto(url);
    await page.getByRole("alert").filter({ hasText: "临时不可用" }).waitFor();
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
    await page.route(detailsUrl, route => route.fulfill({ json: project("a", name) }));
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
    await page.route("**/api/projects/a?expected_updated_at=*", async route => {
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

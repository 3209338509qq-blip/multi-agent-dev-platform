import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { browserType, nextControlKey } from "./browser.mjs";

const task = {
  id: "order", agent_role: "backend", title: "核验退货数量", dependency_ids: [],
  status: "running", started_at: "2026-12-01T01:03:10Z", retry_count: 0, max_retries: 2,
};
const attempt = {
  id: "a", task_id: task.id, agent_role: task.agent_role, started_at: task.started_at,
  status: "running", duration_ms: 0, prompt_tokens: 0, completion_tokens: 0, total_tokens: 0,
};

test("project metrics and retry history", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    server: { host: "127.0.0.1", port: 0, hmr: false },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());

  async function open(s, tasks, metrics) {
    const page = await browser.newPage({ colorScheme: "light" });
    s.after(() => page.close());
    page.setDefaultTimeout(5000);
    await page.routeWebSocket(/\/ws\/projects\//, () => {});
    await page.route("**/api/**", route => {
      const url = new URL(route.request().url());
      switch (url.pathname.replace("/api/projects/orders", "")) {
        case "": return route.fulfill({ json: { id: "orders", name: "履约", status: "coding", config: {}, tasks } });
        case "/metrics": return route.fulfill({ json: metrics });
        case "/artifacts": return route.fulfill({ json: { files: [] } });
        case "/preview/status": return route.fulfill({ json: { running: false } });
        case "/events": return route.fulfill({ json: [] });
        case "/runs": {
          const items = metrics.runs.filter(run => run.task_id === url.searchParams.get("task_id"));
          return route.fulfill({ json: { total: items.length, items } });
        }
        default: return route.fulfill({ status: 404, json: {} });
      }
    });
    await page.goto("http://127.0.0.1:" + vite.httpServer.address().port + "/#/projects/orders");
    const bar = page.locator(".metrics-mini");
    await bar.waitFor();
    return { page, bar };
  }

  await t.test("in-progress zero placeholders are not billed or timed", async s => {
    const { page, bar } = await open(s, [task], {
      total_runs: 1, total_duration_ms: 0, total_tokens: 0, runs: [attempt],
    });
    assert.deepEqual(await bar.locator("strong").allTextContents(), ["1", "执行中", "待上报"]);
    await page.locator(".task-row").getByRole("button", { name: "详情" }).click();
    assert.equal(await page.locator(".run-chip").textContent(), "#1 BACKEND · 执行中");
  });

  await t.test("missing observations and a scheduled retry are distinct from a finished retry", async s => {
    const { page, bar } = await open(s, [{ ...task, status: "retrying", retry_count: 1 }], {
      total_runs: 1, total_duration_ms: null, total_tokens: null,
      runs: [{ ...attempt, status: "failed", model: "provider", duration_ms: null }],
    });
    assert.deepEqual(await bar.locator("strong").allTextContents(), ["1", "—", "未提供"]);
    await page.getByRole("button", { name: /等待第 1 次重试/ }).waitFor();
    await page.locator(".task-row .task-open").click();
    await page.getByText("等待第 1 次重试，最多 2 次").waitFor();
  });

  await t.test("one running attempt does not hide finished usage or turn old timeouts into new ones", async s => {
    const runs = [
      { ...attempt, id: "old", status: "timeout", started_at: "2026-11-29T00:00:00Z" },
      { ...attempt, id: "previous", status: "failed", duration_ms: 59999, total_tokens: 900 },
      attempt,
    ];
    const { page, bar } = await open(s, [{ ...task, retry_count: 1 }], {
      total_runs: runs.length, total_duration_ms: 59999, total_tokens: 900, runs,
    });
    assert.deepEqual(await bar.locator("strong").allTextContents(), ["3", "1m0s", "900"]);
    await bar.getByText(/1 次执行中/).waitFor();
    assert.equal(await page.locator(".task-retry-link").textContent(), "第 1 次重试中 ›");
  });

  await t.test("completed retries link to just their task, with no debug or previous-round false positives", async s => {
    const success = { ...task, status: "success", retry_count: 1, finished_at: "2026-12-01T01:03:12Z" };
    const test = { ...success, id: "test", agent_role: "test", title: "退款验证", retry_count: 0 };
    const other = { ...attempt, task_id: test.id, agent_role: "test" };
    const runs = [
      { ...attempt, id: "timeout", status: "timeout", duration_ms: 3790000, model: "provider",
        started_at: "2026-12-01T00:00:00Z", finished_at: task.started_at },
      { ...attempt, status: "success", duration_ms: 2000, model: "provider", total_tokens: 1000, finished_at: success.finished_at },
      { ...other, id: "failed", status: "failed" },
      { ...other, id: "repair", agent_role: "debug", status: "success" },
      { ...other, id: "retest", status: "success" },
    ];
    const { page, bar } = await open(s, [success, test], {
      total_runs: runs.length, total_duration_ms: 3792000, total_tokens: 1000, estimated_tokens: 321, runs,
    });
    assert.deepEqual(await bar.locator("strong").allTextContents(), ["5", "1h03m12s", "1,000"]);
    await bar.getByText(/部分模型执行未上报用量.*未上报的用量约为 321 Token/).waitFor();
    assert.equal(await page.locator(".task-retry-link").count(), 1);
    const link = page.getByRole("button", { name: /曾超时 · 重试 1 次后成功，查看执行记录/ });
    await link.waitFor();
    await page.setViewportSize({ width: 320, height: 700 });
    await page.emulateMedia({ colorScheme: "dark" });
    assert(await link.evaluate(el => el.offsetHeight >= 44 && el.scrollWidth <= el.clientWidth));
    assert(await bar.locator(".metric-duration").evaluate(el =>
      el.offsetHeight <= parseFloat(getComputedStyle(el).lineHeight) + 1));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.locator(".task-row").first().locator(".task-open").focus();
    await page.keyboard.press(nextControlKey);
    assert(await link.evaluate(el => document.activeElement === el && el.matches(":focus-visible")));
    await page.keyboard.press("Enter");
    const history = page.getByRole("region", { name: "运行记录" });
    assert.equal(await history.getByLabel("按任务筛选运行记录").inputValue(), task.id);
    await history.getByRole("article").nth(1).waitFor();
    assert.equal(await history.getByRole("article").count(), 2);
  });
});

import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { createServer } from "vite";

const tasks = ["a", "b"].map(id => ({
  id, agent_role: "pm", status: "running", dependency_ids: [],
  title: id === "a" ? "核对库存" : "同步订单" + "X".repeat(80),
}));

function run(id, status, task = "a") {
  return {
    id: String(id), task_id: task, status, agent_role: "pm", model: "model-" + id,
    started_at: "2026-01-10T09:00:00Z", prompt_tokens: 12, completion_tokens: 4, duration_ms: 3200,
  };
}

test("run history", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    server: { host: "127.0.0.1", port: 0, hmr: false },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await chromium.launch();
  t.after(() => browser.close());

  async function open(s, respond) {
    const page = await browser.newPage();
    s.after(() => page.close());
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    s.after(() => assert.deepEqual(errors, []));
    const connection = Promise.withResolvers();
    await page.routeWebSocket(/\/ws\/projects\//, ws => connection.resolve(ws));
    await page.route("**/api/**", route => {
      const url = new URL(route.request().url());
      switch (url.pathname.replace("/api/projects/demo", "")) {
        case "": return route.fulfill({ json: { id: "demo", name: "仓库", status: "coding", config: {}, tasks } });
        case "/metrics": return route.fulfill({ json: { total_runs: 0 } });
        case "/artifacts": return route.fulfill({ json: { files: [] } });
        case "/preview/status": return route.fulfill({ json: { running: false } });
        case "/runs": return respond(route, Object.fromEntries(url.searchParams));
        default: return route.fulfill({ status: 404, json: {} });
      }
    });
    await page.goto("http://127.0.0.1:" + vite.httpServer.address().port + "/#/projects/demo");
    await page.getByRole("button", { name: "运行历史" }).click();
    const history = page.getByRole("region", { name: "运行记录" });
    const click = name => history.getByRole("button", { name, exact: true }).click();
    return { page, history, click, socket: await connection.promise };
  }

  await t.test("status and task filters reset paging, explain empty results and retain diagnostics on narrow screens", async s => {
    const rows = Array.from({ length: 11 }, (_, i) => run(i, "success"));
    const error = "订单导入失败\n" + "A".repeat(350) + "\n库存不足";
    rows.push({ ...run("long", "failed", "b"), model: "X".repeat(120), error });
    const { page, history, click } = await open(s, (route, params) => {
      const { offset, limit, status, task_id } = params;
      const matches = rows.filter(r => (!status || r.status === status) && (!task_id || r.task_id === task_id));
      return route.fulfill({ json: { total: matches.length, items: matches.slice(+offset, +offset + +limit) } });
    });
    await history.getByText("1–10 / 12").waitFor();
    await click("下一页");
    await history.getByText("11–12 / 12").waitFor();
    assert(await history.getByRole("heading").evaluate(node => node === document.activeElement));
    await click("失败");
    await history.getByText(/执行记录 · 1 次/).waitFor();
    const select = history.getByRole("combobox");
    await select.selectOption("a");
    await history.getByText(/没有符合筛选条件/).waitFor();
    assert.equal(await history.getByRole("article").count(), 0);
    await select.selectOption("b");
    await history.getByText(/执行记录 · 1 次/).waitFor();
    await page.setViewportSize({ width: 320, height: 700 });
    await page.emulateMedia({ colorScheme: "dark" });
    await history.getByText("订单导入失败", { exact: true }).click();
    await history.getByText(/库存不足/).waitFor();
    assert(await history.evaluate(node => node.scrollWidth <= node.clientWidth && node.getBoundingClientRect().right <= innerWidth));
    await click("清除筛选");
    await history.getByText("1–10 / 12").waitFor();
    assert.equal(await select.inputValue(), "");
    assert.equal(await history.getByRole("button", { name: "全部状态", pressed: true }).count(), 1);
  });

  await t.test("aborts stale filters, preserves results only for same-page failures, and retries", async s => {
    const gate = Promise.withResolvers();
    let unavailable = false;
    const { page, history, click } = await open(s, async (route, { status }) => {
      if (status === "success") await gate.promise;
      if (unavailable) return route.fulfill({ status: 503, json: { detail: "暂时不可用" } });
      const items = status ? [run(status, status)] : [];
      return route.fulfill({ json: { total: items.length, items } });
    });
    await history.getByText(/暂无执行记录/).waitFor();
    const slow = page.waitForRequest("**/runs?*status=success");
    await click("成功");
    const pending = await slow;
    const aborted = page.waitForEvent("requestfailed", request => request === pending);
    await click("超时");
    await history.getByText("model-timeout").waitFor();
    gate.resolve();
    await aborted;
    unavailable = true;
    await click("刷新记录");
    await history.getByRole("alert").filter({ hasText: "刷新失败" }).waitFor();
    await history.getByText("model-timeout").waitFor();
    await click("失败");
    await history.getByRole("alert").filter({ hasText: "记录加载失败" }).waitFor();
    assert.equal(await history.getByRole("article").count(), 0);
    unavailable = false;
    await click("重试加载");
    await history.getByText("model-failed").waitFor();
    assert.equal(await history.getByRole("alert").count(), 0);
  });

  await t.test("coalesces events during a read and recovers when the last running page disappears", async s => {
    const gate = Promise.withResolvers();
    const offsets = [];
    const { page, history, click, socket } = await open(s, async (route, { status, offset }) => {
      if (status !== "running") return route.fulfill({ json: { total: 0, items: [] } });
      offsets.push(+offset);
      const total = offsets.length < 4 ? 11 : 9;
      if (offsets.length === 3) await gate.promise;
      const rows = Array.from({ length: total }, (_, id) => run(id, "running"));
      return route.fulfill({ json: { total, items: rows.slice(+offset, +offset + 10) } });
    });
    await click("执行中");
    await click("下一页");
    await history.getByText("11–11 / 11").waitFor();
    const send = seq => socket.send(JSON.stringify({ type: "agent_completed", seq, ts: new Date().toISOString() }));
    const read = page.waitForRequest("**/runs?*status=running");
    send(1);
    await read;
    const update = page.waitForResponse("**/api/projects/demo");
    for (let seq = 2; seq <= 30; seq++) send(seq);
    await update;
    assert.deepEqual(offsets, [0, 10, 10]);
    gate.resolve();
    await history.getByText(/执行记录 · 9 次/).waitFor();
    assert.deepEqual(offsets, [0, 10, 10, 10, 0]);
    assert.equal(await history.getByRole("article").count(), 9);
    assert.equal(await history.getByText("结束后更新用量", { exact: true }).count(), 9);
    assert.equal(await history.getByRole("navigation").count(), 0);
  });
});

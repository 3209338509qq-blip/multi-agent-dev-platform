import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { browserType } from "./browser.mjs";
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
  const browser = await browserType.launch();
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
    await history.getByRole("button", { name: /定位本页耗时最长/ }).waitFor();
    await click("失败");
    await history.getByRole("alert").filter({ hasText: "记录加载失败" }).waitFor();
    assert.equal(await history.getByRole("article").count(), 0);
    assert.equal(await history.getByRole("group", { name: "本页已结束的执行记录" }).count(), 0);
    unavailable = false;
    await click("重试加载");
    await history.getByText("model-failed").waitFor();
    assert.equal(await history.getByRole("alert").count(), 0);
  });

  await t.test("duration and provider usage only compare finished attempts on the visible page", async s => {
    const rows = [
      { ...run("live", "running"), duration_ms: 999999, total_tokens: 999999, estimated_tokens: 999999 },
      { ...run("unknown", "failed"), started_at: null, duration_ms: null, prompt_tokens: null, completion_tokens: null,
        estimated_tokens: 2100 },
      { ...run("brief", "success"), duration_ms: 32000, total_tokens: 1000, estimated_tokens: 123 },
      ...Array.from({ length: 6 }, (_, i) => ({ ...run(i, "success"), duration_ms: 0, model: null,
        prompt_tokens: 0, completion_tokens: 0 })),
      { ...run("slow", "timeout", "b"), duration_ms: 64000 },
      { ...run("other", "success"), duration_ms: 150000, total_tokens: 8000 },
    ];
    const { page, history, click } = await open(s, (route, { offset, limit }) => route.fulfill({
      json: { total: rows.length, items: rows.slice(+offset, +offset + +limit) },
    }));
    await page.setViewportSize({ width: 320, height: 700 });
    await page.emulateMedia({ colorScheme: "dark" });
    const insight = history.getByRole("group", { name: "本页已结束的执行记录" });
    await insight.getByText("本页已结束 9 / 10 次").waitFor();
    assert.match(await insight.innerText(), /已上报 1,016 Token/);
    assert.match(await insight.innerText(), /平台估算 2,223 Token/);
    await insight.getByText("1 次用量未上报").waitFor();
    const unknown = history.getByRole("article").filter({ hasText: "model-unknown" });
    await unknown.getByText("服务商未上报 Token 用量").waitFor();
    await unknown.getByText("平台估算 2,100 Token").waitFor();
    await unknown.getByText(/开始时间未知/).waitFor();
    await unknown.getByText("—", { exact: true }).waitFor();
    assert.equal(await history.getByText("0 ms", { exact: true }).count(), 6);
    await history.getByText("共 1,000 Token · 服务商未提供完整明细").waitFor();
    const locate = insight.getByRole("button", { name: /定位本页耗时最长.*1分4秒/ });
    await locate.focus();
    await page.keyboard.press("Enter");
    const target = history.getByRole("article").filter({ hasText: "model-slow" });
    assert(await target.evaluate(node => node === document.activeElement && node.getBoundingClientRect().top < innerHeight));
    const bar = history.getByRole("img", { name: "耗时 32000 毫秒，本页最长 64000 毫秒" });
    assert.equal(await bar.evaluate(node => node.firstElementChild.style.width), "50%");
    assert.equal(await history.locator(".run-track").count(), 2);
    assert(await history.evaluate(node => node.scrollWidth <= node.clientWidth));
    await click("下一页");
    await insight.getByText("本页已结束 1 / 1 次").waitFor();
    assert.match(await insight.innerText(), /已上报 8,000 Token/);
    assert.doesNotMatch(await insight.innerText(), /平台估算/);
    await insight.getByRole("button", { name: /定位本页耗时最长.*2分30秒/ }).waitFor();
    assert.equal(await locate.count(), 0);
  });

  await t.test("duration ordering spans the selected run and returning from retries restores the failed attempt", async s => {
    const attempts = Array.from({ length: 12 }, (_, i) => ({
      ...run(i, "failed", i === 1 ? "b" : "a"), duration_ms: 1000 * (i + 1),
      error: i === 1 ? "原始错误\n" + "长诊断".repeat(100) : null,
    }));
    attempts.push(run("retry", "success", "b"), { ...run("live", "running"), duration_ms: 900000 });
    const queries = [];
    const { page, history, click, socket } = await open(s, (route, params) => {
      queries.push(params);
      const { task_id, status, offset, limit, sort } = params;
      const matches = attempts.filter(r => (!task_id || task_id === r.task_id) && (!status || status === r.status));
      const ms = r => r.status === "running" ? -1 : r.duration_ms;
      if (sort === "duration") matches.sort((a, b) => ms(b) - ms(a));
      return route.fulfill({ json: { total: matches.length, items: matches.slice(+offset, +offset + +limit) } });
    });
    await page.setViewportSize({ width: 320, height: 760 });
    for (const seq of [10, 20]) socket.send(JSON.stringify({ seq, type: "project_started", ts: new Date().toISOString() }));
    const scope = history.getByLabel("运行轮次");
    const sort = history.getByRole("button", { name: "耗时优先", exact: true });
    await scope.selectOption("10");
    await click("失败");
    await history.getByText("1–10 / 12").waitFor();
    await click("下一页");
    await history.getByText("11–12 / 12").waitFor();
    await sort.press("Enter");
    await history.getByText("1–10 / 12").waitFor();
    await history.getByRole("article").first().getByText("model-11").waitFor();
    assert.deepEqual(queries.at(-1), { offset: "0", limit: "10", start_seq: "10", status: "failed", sort: "duration" });
    assert.equal(await sort.getAttribute("aria-pressed"), "true");
    await click("下一页");
    const target = history.getByRole("article").filter({ hasText: /model-1(?!\d)/ });
    await target.locator("summary").click();
    const inspect = target.getByRole("button", { name: /查看同任务全部尝试/ });
    await inspect.press("Enter");
    await history.getByText("model-retry").waitFor();
    await history.getByText("失败 · 第 2 页").waitFor();
    assert.deepEqual(queries.at(-1), { offset: "0", limit: "10", start_seq: "10", task_id: "b", sort: "duration" });
    await sort.press("Enter");
    await history.getByRole("article").first().getByText("model-1").waitFor();
    assert.equal(queries.at(-1).sort, undefined);
    assert(await history.evaluate(node => node.scrollWidth <= node.clientWidth));
    await history.getByRole("button", { name: "返回原列表" }).press("Enter");
    await history.getByText("11–12 / 12").waitFor();
    assert.deepEqual(queries.at(-1), { offset: "10", limit: "10", start_seq: "10", status: "failed", sort: "duration" });
    assert.equal(await sort.getAttribute("aria-pressed"), "true");
    assert(await inspect.evaluate(node => node === document.activeElement && node.getBoundingClientRect().top < innerHeight));
    assert(await target.locator("details").evaluate(node => node.open));
    assert.ok(page.url().endsWith("/runs?start=10"));
    const count = queries.length;
    const entries = await page.evaluate(() => window.history.length);
    await page.keyboard.press("Control+k");
    const palette = page.getByRole("combobox", { name: "搜索命令或项目" });
    await palette.fill("运行历史");
    await palette.press("Enter");
    await palette.waitFor({ state: "detached" });
    assert.ok(page.url().endsWith("/runs?start=10"));
    assert.equal(await scope.inputValue(), "10");
    assert.equal(await page.evaluate(() => window.history.length), entries);
    assert.equal(queries.length, count);
    // More failures now precede the target in duration order. Restoring by
    // index would focus and expand the wrong attempt with the same task ID.
    await inspect.press("Enter");
    await history.getByText("model-retry").waitFor();
    attempts.push(...[13, 14].map(i => ({ ...run(i, "failed", "b"), duration_ms: 2500,
      error: "新记录\n" + "诊断".repeat(100) })));
    await click("返回原列表");
    await history.getByText("11–14 / 14").waitFor();
    assert(await inspect.evaluate(node => node === document.activeElement));
    assert(await target.locator("details").evaluate(node => node.open));
    assert.equal(await history.locator("details[open]").count(), 1);
    await inspect.press("Enter");
    await history.getByText("model-retry").waitFor();
    await scope.selectOption("20");
    await history.getByText("model-retry").waitFor();
    assert.equal(await history.getByRole("button", { name: "返回原列表" }).count(), 0);
    assert.equal(queries.at(-1).start_seq, "20");
  });

  await t.test("switching runs aborts the old page, keeps task and status, and shows both retry attempts", async s => {
    const gate = Promise.withResolvers();
    const earlier = [run("retry", "success", "b"), run("original", "failed", "b")];
    const later = Array.from({ length: 11 }, (_, i) => run("later-" + i, "failed", "b"));
    const { page, history, click, socket } = await open(s, async (route, { start_seq, task_id, status, offset, limit }) => {
      if (start_seq === "30" && offset === "10") await gate.promise;
      const rows = start_seq === "30" ? later : start_seq === "10" ? earlier : [...later, ...earlier];
      const matches = rows.filter(r => (!task_id || task_id === r.task_id) && (!status || status === r.status));
      return route.fulfill({ json: { total: matches.length, items: matches.slice(+offset, +offset + +limit) } });
    });
    const send = (seq, type, payload) => socket.send(JSON.stringify({ seq, type, payload, ts: new Date().toISOString() }));
    send(10, "project_started");
    send(20, "project_completed", { delivery: { repairs: 1 } });
    send(30, "project_started");
    const scope = history.getByRole("combobox", { name: "运行轮次" });
    await scope.selectOption("30");
    await history.getByLabel("按任务筛选运行记录").selectOption("b");
    await click("失败");
    await history.getByText("1–10 / 11").waitFor();
    const slow = page.waitForRequest(req => new URL(req.url()).searchParams.get("offset") === "10");
    await click("下一页");
    const pending = await slow;
    const aborted = page.waitForEvent("requestfailed", req => req === pending);
    const fresh = page.waitForRequest(req => new URL(req.url()).searchParams.get("start_seq") === "10");
    await scope.selectOption("10");
    const params = new URL((await fresh).url()).searchParams;
    assert.deepEqual([params.get("task_id"), params.get("status"), params.get("offset")], ["b", "failed", "0"]);
    await history.getByText("model-original").waitFor();
    gate.resolve();
    await aborted;
    assert.equal(await history.getByRole("article").count(), 1);
    assert.equal(await history.getByText(/model-later/).count(), 0);
    await history.getByRole("button", { name: /查看同任务全部尝试/ }).click();
    await history.getByText("model-retry").waitFor();
    assert.equal(await scope.inputValue(), "10");
    assert.equal(await history.getByLabel("按任务筛选运行记录").inputValue(), "b");
    assert.equal(await history.getByRole("button", { name: "全部状态", pressed: true }).count(), 1);
    assert.equal(await history.getByRole("button", { name: /查看同任务全部尝试/ }).count(), 0);
    await history.getByText("自动修复 1 轮").waitFor();
    assert.equal(await history.getByRole("article").count(), 2);
  });

  await t.test("an unknown run link can be cleared without showing unfiltered data as that run", async s => {
    const { page, history, click } = await open(s, (route, { start_seq }) => start_seq
      ? route.fulfill({ status: 404, json: { detail: "找不到这次项目运行" } })
      : route.fulfill({ json: { total: 1, items: [run("all", "success")] } }));
    await history.getByText("model-all").waitFor();
    await page.goto(page.url() + "?start=999");
    await history.getByRole("alert").filter({ hasText: "找不到这次项目运行" }).waitFor();
    assert.equal(await history.getByRole("article").count(), 0);
    assert.equal(await history.getByLabel("运行轮次").inputValue(), "999");
    await click("清除筛选");
    await history.getByText("model-all").waitFor();
    assert.ok(page.url().endsWith("/runs"));
    assert.equal(await history.getByRole("alert").count(), 0);
    for (const query of ["start=0", "start=1&start=2", "start=bad"]) {
      await page.goto(page.url() + "?" + query);
      await history.getByRole("alert").filter({ hasText: "轮次参数无效" }).waitFor();
      assert.equal(await history.getByRole("article").count(), 0);
      await click("清除筛选");
      await history.getByText("model-all").waitFor();
    }
  });

  await t.test("cancelling before the first start does not renumber runs or hide the delivery failure", async s => {
    const { page, history, socket } = await open(s, route => route.fulfill({ json: { total: 0, items: [] } }));
    const send = (seq, type, payload) => socket.send(JSON.stringify({ seq, type, payload, ts: new Date().toISOString() }));
    send(1, "project_cancelled");
    send(2, "project_started");
    send(3, "project_failed", { delivery: { failure: "候补顺序测试未通过" } });
    await page.getByRole("button", { name: "交付记录", exact: true }).click();
    await page.getByText("启动前取消", { exact: true }).waitFor();
    await page.getByRole("button", { name: "查看第 1 次运行的执行记录" }).click();
    assert.equal(await history.getByLabel("运行轮次").inputValue(), "2");
    await history.getByText("候补顺序测试未通过").waitFor();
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
    assert.equal(await history.getByRole("group", { name: "本页已结束的执行记录" }).count(), 0);
    assert.equal(await history.getByRole("navigation").count(), 0);
  });
});

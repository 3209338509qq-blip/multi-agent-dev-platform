import assert from "node:assert/strict";
import test from "node:test";
import { browserType } from "./browser.mjs";
import { workbenchOrigin } from "./workbench.mjs";

test("run history survives quiet connections and window restores", { timeout: 30000 }, async t => {
  const origin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());

  async function open(s, { restOnly = false } = {}) {
    const page = await browser.newPage();
    s.after(() => page.close());
    page.setDefaultTimeout(5000);
    await page.clock.install();
    const writes = [], errors = [], sockets = [], queries = [];
    page.on("pageerror", error => errors.push(error.message));
    s.after(() => {
      assert.deepEqual(writes, []);
      assert.deepEqual(errors, []);
    });
    if (restOnly) {
      await page.addInitScript(() => { window.WebSocket = class { constructor() { throw new Error("offline"); } }; });
    } else {
      await page.routeWebSocket(/\/ws\/projects\//, socket => {
        sockets.push(socket);
        socket.onMessage(() => socket.send(JSON.stringify({ type: "pong" })));
      });
    }
    const task = { id: "a", title: "规划配送", agent_role: "pm", dependency_ids: [], status: "success" };
    const project = { id: "demo", name: "调度", requirement: "分段配送", tasks: [task], config: {},
      status: "completed", updated_at: "2026-12-01T02:00:00Z" };
    const state = { model: "original", status: "running", failures: 0, details: 0, offline: restOnly };
    await page.route("**/api/**", route => {
      const request = route.request();
      const { pathname, searchParams } = new URL(request.url());
      const send = json => route.fulfill({ json });
      if (request.method() !== "GET") writes.push(pathname);
      if (pathname === "/api/projects/demo") {
        state.details++;
        return send(project);
      }
      if (pathname.endsWith("/metrics")) return send({ total_runs: 0 });
      if (pathname.endsWith("/artifacts")) return send({ files: [] });
      if (pathname.endsWith("/preview/status")) return send({ running: false });
      if (pathname.endsWith("/events")) return state.offline ? route.fulfill({ status: 503, json: {} }) : send([]);
      if (pathname === "/api/skills") return send([]);
      if (pathname.endsWith("/runs")) {
        queries.push(Object.fromEntries(searchParams));
        if (state.failures) {
          state.failures--;
          return route.fulfill({ status: 503, json: { detail: "历史暂时不可用 " + queries.length } });
        }
        return send({ total: 1, items: [{ id: "attempt", task_id: task.id, agent_role: "pm",
          model: state.model, status: state.status }] });
      }
      return route.fulfill({ status: 404, json: {} });
    });
    await page.goto(origin + "/#/projects/demo/runs");
    const history = page.getByRole("region", { name: "运行记录" });
    await history.getByText("original").waitFor();
    return { history, page, project, state, sockets, queries };
  }

  await t.test("a transient failure at completion recovers the same filtered page without new events", async s => {
    const { page, history, state, queries, sockets } = await open(s);
    await history.getByLabel("按任务筛选运行记录").selectOption("a");
    await history.getByText("original").waitFor();
    const start = queries.length;
    Object.assign(state, { failures: 1, model: "delivered", status: "success" });
    sockets[0].send(JSON.stringify({ seq: 1, type: "project_completed", ts: new Date().toISOString() }));
    await history.getByRole("alert").filter({ hasText: "刷新失败" }).waitFor();
    assert.match(await history.getByRole("alert").innerText(), /将自动重试/);
    assert(await history.getByText("original").isVisible());
    await page.clock.fastForward(2000);
    await history.getByText("delivered").waitFor();
    assert.equal(await history.getByRole("alert").count(), 0);
    assert.deepEqual(queries.slice(start), [queries[start - 1], queries[start - 1]]);
    assert.equal(queries.at(-1).task_id, "a");
  });

  await t.test("bounded retries stop until the socket reconnects, even with no replay", async s => {
    const { page, history, state, queries, sockets } = await open(s);
    Object.assign(state, { failures: 4, model: "reconnected" });
    await history.getByRole("button", { name: "刷新记录" }).click();
    const alert = history.getByRole("alert");
    await alert.filter({ hasText: "暂时不可用 2" }).waitFor();
    for (const read of [3, 4, 5]) {
      await page.clock.fastForward(10000);
      await alert.filter({ hasText: "暂时不可用 " + read }).waitFor();
    }
    await page.clock.fastForward(20000);
    assert.equal(queries.length, 5);
    assert.doesNotMatch(await alert.innerText(), /将自动重试/);
    assert(await history.getByRole("button", { name: "重试加载" }).isEnabled());
    await sockets[0].close();
    await history.getByText("reconnected").waitFor();
    assert.equal(queries.length, 6);
    assert.equal(sockets.length, 2);
  });

  await t.test("an empty REST replay refreshes history only when the connection returns", async s => {
    const { page, history, state, queries } = await open(s, { restOnly: true });
    async function poll() {
      const response = page.waitForResponse("**/api/projects/demo/events?*");
      await page.clock.fastForward(3000);
      await (await response).finished();
    }
    await poll();
    Object.assign(state, { offline: false, model: "polling" });
    await poll();
    await history.getByText("polling").waitFor();
    await poll();
    await page.clock.fastForward(500);
    assert.equal(queries.length, 2);
  });

  await t.test("an unavailable run scope waits for deliberate recovery instead of polling a 404", async s => {
    const { page, history, queries } = await open(s);
    let failures = 0;
    await page.route("**/runs?*start_seq=42", route => {
      failures++;
      return route.fulfill({ status: 404, json: { detail: "运行轮次不存在" } });
    });
    await page.evaluate(() => { location.hash = "/projects/demo/runs?start=42"; });
    await history.getByRole("alert").filter({ hasText: "运行轮次不存在" }).waitFor();
    await page.clock.fastForward(15000);
    await history.getByRole("button", { name: "清除筛选" }).click();
    await history.getByText("original").waitFor();
    assert.equal(failures, 1);
    assert.equal(queries.length, 2);
  });

  await t.test("changing the filter and leaving history discard pending retries", async s => {
    const { page, history, state, queries } = await open(s);
    state.failures = 1;
    await history.getByRole("button", { name: "刷新记录" }).click();
    await history.getByRole("alert").waitFor();
    Object.assign(state, { model: "new-filter", status: "success" });
    await history.getByRole("button", { name: "成功", exact: true }).click();
    await history.getByText("new-filter").waitFor();
    await page.clock.fastForward(4000);
    state.failures = 1;
    await history.getByRole("button", { name: "刷新记录" }).click();
    await history.getByRole("alert").waitFor();
    await page.getByRole("button", { name: "任务协作", exact: true }).click();
    await history.waitFor({ state: "detached" });
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await page.clock.fastForward(4000);
    await page.getByRole("heading", { name: "调度", exact: true }).waitFor();
    assert.deepEqual(queries.map(q => q.status), [undefined, undefined, "success", "success"]);
  });

  await t.test("window focus and BFCache restores reconcile a concurrent edit without replacing the draft", async s => {
    const { page, project, history, state, queries } = await open(s);
    await page.getByRole("button", { name: "编辑项目" }).click();
    const draft = page.locator("#edit-project-name");
    await draft.fill("我的调度草稿");
    for (const type of ["focus", "pageshow"]) {
      const reads = queries.length, details = state.details;
      project.name = state.model = "另一窗口-" + type;
      project.updated_at = "2026-12-01T02:0" + reads + ":00Z";
      await page.evaluate(type => {
        for (let i = 0; i < 4; i++) window.dispatchEvent(type === "focus" ? new Event(type)
          : new PageTransitionEvent("pageshow", { persisted: true }));
      }, type);
      await page.getByRole("heading", { name: project.name, exact: true }).waitFor();
      await history.getByText(state.model).waitFor();
      await page.clock.fastForward(1000);
      assert.equal(await draft.inputValue(), "我的调度草稿");
      assert(await page.getByRole("button", { name: "保存修改" }).isDisabled());
      assert.equal(queries.length, reads + 1);
      assert.equal(state.details, details + 1);
    }
  });
});

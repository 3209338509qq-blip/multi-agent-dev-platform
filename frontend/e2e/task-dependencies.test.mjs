import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { browserType } from "./browser.mjs";

const task = (id, agent_role, title, status, dependency_ids = [], error = null) =>
  ({ id, agent_role, title, status, dependency_ids, error, retry_count: 0, max_retries: 2 });

test("inspect blocked tasks, follow the shortest failed paths and return without losing filters",
  { timeout: 40000 }, async t => {
    const vite = await createServer({
      root: fileURLToPath(new URL("../", import.meta.url)), envFile: false,
      server: { host: "127.0.0.1", port: 0, hmr: false, watch: null },
    });
    t.after(() => vite.close());
    await vite.listen();
    const browser = await browserType.launch();
    t.after(() => browser.close());
    const page = await browser.newPage({ reducedMotion: "reduce" });
    page.setDefaultTimeout(5000);
    const errors = [], writes = [], long = "RUN-" + "A".repeat(96);
    page.on("pageerror", e => errors.push(e.message));
    const projects = {
      first: [
        task("done", "pm", "已完成分支", "success", ["irrelevant"]),
        task("irrelevant", "architect", "以前失败的接口", "failed"),
        task("api", "backend", "区间库存", "failed", [], "库存守恒失败"),
        task("web", "frontend", "站点列表", "failed"),
        task("lint", "debug", long, "cancelled"),
        task("test", "test", "区间验证", "blocked", ["web", "api", "lint"]),
        task("review", "review", "上线审查", "blocked", ["test", "test"]),
        task("git", "git", "发布项目", "blocked", ["review", "test", "done"]),
      ],
      second: [
        task("git", "git", "独立项目", "blocked", ["review"]),
        task("review", "review", "环一", "blocked", ["git", "review", "absent-" + long, "api"]),
        task("api", "backend", "异常节点", "failed", [], "第二个项目的错误"),
      ],
    };
    await page.route("**/api/**", route => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (request.method() !== "GET") writes.push(path);
      const send = json => route.fulfill({ json });
      const id = path.split("/").pop();
      if (projects[id]) return send({ id, name: id, status: "failed", tasks: projects[id], config: {} });
      if (path.endsWith("/metrics")) return send({ total_runs: 0 });
      if (path.endsWith("/events")) return send([]);
      if (path.endsWith("/artifacts")) return send({ files: [] });
      if (path.endsWith("/preview/status")) return send({ running: false });
      if (path.endsWith("/runs")) return send({ items: [], total: 0 });
      if (path === "/api/system/status") return send({ llm: { configured: true, model: "fixture" } });
      return route.fulfill({ status: 404, json: {} });
    });
    let socket, seq = 0;
    await page.routeWebSocket(/\/ws\/projects\//, ws => { socket = ws; });
    const send = (type, task_id, payload) =>
      socket.send(JSON.stringify({ seq: ++seq, type, task_id, payload, ts: "2026-12-01T01:00:00Z" }));
    const button = name => page.getByRole("button", { name, exact: typeof name === "string" });
    const panel = page.getByRole("region", { name: "任务详情" });
    const issues = panel.getByRole("group", { name: "上游异常" });
    const api = issues.getByRole("button", { name: /定位上游 · 区间库存/ });
    const back = panel.getByRole("button", { name: /返回原任务/ });
    const search = page.getByRole("searchbox", { name: "筛选事件类型" });
    const expectTask = title => panel.getByRole("heading", { name: title, exact: true }).waitFor();
    const focused = () => page.waitForFunction(() => document.activeElement?.getAttribute("aria-label") === "任务详情");
    async function layout(width) {
      await page.setViewportSize({ width, height: 806 });
      await page.emulateMedia({ colorScheme: width < 680 ? "dark" : "light" });
      const overflow = await panel.evaluate(el => [document.documentElement, el,
        ...el.querySelectorAll("button")].filter(node => node.scrollWidth > node.clientWidth + 1 ||
        (node.tagName !== "HTML" && node.scrollHeight > node.clientHeight + 1))
        .map(node => [node.tagName, node.textContent.slice(0, 14), node.scrollWidth,
          node.clientWidth, node.scrollHeight, node.clientHeight]));
      assert.deepEqual(overflow, [], "Task details overflow " + width);
    }
    const base = "http://127.0.0.1:" + vite.httpServer.address().port + "/#/projects/";
    await page.goto(base + "first");
    await page.getByText(/实时同步/).waitFor();
    send("project_started");
    send("task_blocked", "git", { blocked_by: "web" });
    send("project_failed");
    send("project_started");
    send("task_failed", "api", { error: "库存守恒失败" });
    send("task_blocked", "git", { blocked_by: "api" });
    send("project_failed");
    await button(/GT · Git 交付/).press("Enter");
    await api.getByText(/本轮阻塞源/).waitFor();
    assert.equal(await issues.getByRole("button").count(), 3);
    assert.equal(await issues.getByText(/本轮阻塞源/).count(), 1);
    assert.match(await issues.getByRole("button").first().getAttribute("aria-label"), /区间库存.*本轮阻塞源/);
    assert.equal(await api.locator("small").innerText(), "经 区间验证 → 当前任务");
    assert.doesNotMatch(await issues.innerText(), /以前失败/);
    await search.fill("task_");
    await button("只看失败与阻塞").click();
    await page.getByLabel("事件轮次").selectOption("4");
    await api.press("Enter");
    await expectTask("区间库存");
    await focused();
    await panel.getByText("库存守恒失败", { exact: true }).waitFor();
    await page.getByRole("log").locator('[data-event-seq="5"]').waitFor();
    await panel.press("Escape");
    await expectTask("发布项目");
    assert.equal(await back.count(), 0);
    assert.equal(await search.inputValue(), "task_");
    assert.equal(await page.getByLabel("事件轮次").inputValue(), "4");
    assert.equal(await button("只看失败与阻塞").getAttribute("aria-pressed"), "true");
    await page.getByRole("log").locator('[data-event-seq="6"]').waitFor();
    for (const width of [1280, 834, 768, 390, 320]) {
      await layout(width);
      if (process.env.MADP_E2E_EVIDENCE_DIR && (width === 1280 || width === 320)) {
        const dir = process.env.MADP_E2E_EVIDENCE_DIR;
        await mkdir(dir, { recursive: true });
        await panel.screenshot({ path: join(dir, "dependency-issues-" + width + ".png") });
      }
    }
    await button("上线审查（阻塞）").click();
    await button("区间验证（阻塞）").click();
    await api.press("Enter");
    await expectTask("区间库存");
    await focused();
    assert.match(await back.innerText(), /发布项目/);
    assert((await back.boundingBox()).height >= 44);
    await button("查看该任务的执行记录").click();
    await page.getByRole("region", { name: "运行记录" }).waitFor();
    assert.equal(await page.getByLabel("按任务筛选运行记录").inputValue(), "api");
    await button("任务协作").click();
    await back.press("Enter");
    await expectTask("发布项目");
    // Even while old events are paused, the inspector reflects the live
    // task snapshot. Do not attribute a new project-level failure to the old task.
    await button("暂停跟随").click();
    await api.getByText(/本轮阻塞源/).waitFor();
    send("project_started");
    send("task_blocked", "git");
    await api.getByText(/本轮阻塞源/).waitFor({ state: "hidden" });
    await page.getByText(/已暂停跟随 · 共新增 2 条/).waitFor();
    assert.equal(await issues.getByText(/本轮阻塞源/).count(), 0);
    await api.click();
    await button(/QA · 自动测试/).click();
    await expectTask("区间验证");
    assert.equal(await back.count(), 0);
    await api.click();
    await page.goto(base + "second");
    await button("Git 交付 ›").click();
    await expectTask("独立项目");
    await panel.getByText(/缺失依赖 · absent-/).waitFor();
    assert.equal(await back.count(), 0);
    assert.doesNotMatch(await panel.innerText(), /发布项目|区间库存|本轮阻塞源/);
    await layout(320);
    await button("环一（阻塞）").press("Space");
    await panel.getByText("环一（依赖自身）").waitFor();
    assert.equal(await panel.getByRole("button", { name: /absent/ }).count(), 0);
    await button("独立项目（阻塞）").click();
    await expectTask("独立项目");
    assert.equal(await back.count(), 0);
    await button(/定位上游 · 异常节点/).click();
    await focused();
    // The origin is removed during live synchronization.
    projects.second = projects.second.slice(1);
    send("project_updated");
    await back.waitFor({ state: "hidden" });
    await expectTask("异常节点");
    assert.deepEqual(errors, []);
    assert.deepEqual(writes, []);
  });

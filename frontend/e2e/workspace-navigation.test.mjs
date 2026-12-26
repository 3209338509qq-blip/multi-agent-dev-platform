import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { createServer } from "vite";

test("project navigation, diagnostics and draft protection", { timeout: 45000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const url = "http://127.0.0.1:" + vite.httpServer.address().port + "/#/projects/a";
  const path = "src/backend/app.py";

  async function open(s, project, view = "") {
    const page = await browser.newPage({ viewport: { width: 360, height: 740 } });
    s.after(() => page.close());
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    s.after(() => assert.deepEqual(errors, []));
    await page.routeWebSocket(/\/ws\/projects\//, () => {});
    await page.route("**/api/**", route => {
      const endpoint = new URL(route.request().url()).pathname.replace("/api/projects/a", "");
      const send = json => route.fulfill({ json });
      switch (endpoint) {
        case "": return send({ id: "a", name: "小仓库", status: "completed", config: {},
          requirement: "管理库存", tasks: [], updated_at: "2026-04-02T03:33:22Z", ...project });
        case "/metrics": return send({ total_runs: 0 });
        case "/artifacts": return send({ files: [{ path, size: 8 }] });
        case "/artifacts/file": return send({ path, size: 8, content: "original", revision: "v1" });
        case "/runs": return send({ total: 0, items: [] });
        case "/preview/status": return send({ running: false });
        default: return route.fulfill({ status: 404, json: {} });
      }
    });
    await page.goto(url + view);
    const nav = page.getByRole("navigation", { name: "项目视图" });
    await nav.waitFor();
    const tab = name => nav.getByRole("button", { name, exact: true });
    return { page, nav, tab };
  }

  await t.test("file links and browser history retain edits, only leaving the project prompts", async s => {
    const { page, tab } = await open(s, {}, "/files");
    assert.equal(await tab("成果文件").getAttribute("aria-current"), "page");
    assert.equal(await page.getByRole("heading", { name: "任务进度" }).count(), 0);
    const dialogs = [];
    page.on("dialog", async dialog => { dialogs.push(dialog.message()); await dialog.dismiss(); });
    await page.getByRole("button", { name: path, exact: true }).click();
    await page.getByRole("button", { name: "编辑文件", exact: true }).click();
    const editor = page.getByLabel("编辑文件内容");
    await editor.fill("pending change");
    await tab("任务协作").click();
    await page.getByRole("heading", { name: "任务进度" }).waitFor();
    assert.equal(page.url(), url);
    await tab("运行历史").click();
    await page.getByRole("region", { name: "运行记录" }).waitFor();
    assert.equal(page.url(), url + "/runs");
    await page.goBack();
    await page.getByRole("heading", { name: "任务进度" }).waitFor();
    await page.goBack();
    await page.locator('[aria-label="成果文件"][aria-current="page"]').waitFor();
    assert.equal(await editor.inputValue(), "pending change");
    assert.deepEqual(dialogs, []);
    await tab("回到项目顶部").click();
    assert.equal(await page.evaluate(() => document.activeElement.id), "project-title");
    const denied = page.waitForEvent("dialog");
    await page.getByRole("button", { name: /返回列表/ }).click();
    await denied;
    await page.waitForURL(url + "/files");
    assert.equal(dialogs.length, 1);
    assert.equal(await editor.inputValue(), "pending change");
  });

  const task = { id: "t1", agent_role: "test", title: "业务测试", dependency_ids: [] };
  await t.test("failures link to the affected task and quality report on small screens", async s => {
    const { page, nav, tab } = await open(s, { status: "failed", tasks: [
      { ...task, status: "failed", error: "订单测试失败" },
      { id: "t2", agent_role: "review", title: "审查", status: "blocked", dependency_ids: ["t1"] },
    ] });
    const failure = page.getByRole("region", { name: "失败诊断" });
    await failure.getByText("订单测试失败").waitFor();
    await failure.getByText("1 项后续任务受阻").waitFor();
    await failure.getByRole("button", { name: /查看自动测试执行记录/ }).click();
    assert.equal(await page.getByLabel("按任务筛选运行记录").inputValue(), "t1");
    await failure.getByRole("button", { name: /查看质量报告/ }).click();
    await page.waitForURL(url + "/quality");
    await page.reload();
    await nav.waitFor();
    assert.equal(await tab("测试与审查").getAttribute("aria-current"), "page");
    await tab("任务协作").click();
    await page.getByRole("heading", { name: "任务进度" }).waitFor();
    for (const width of [320, 390, 681, 820, 1200]) {
      await page.setViewportSize({ width, height: 740 });
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
      await page.evaluate(() => scrollTo(0, document.body.scrollHeight));
      const rect = await nav.boundingBox();
      assert.ok(rect.y >= 0 && rect.y < 120, JSON.stringify({ width, rect }));
    }
  });

  await t.test("live parallel tasks link to their own runs, including repeated inspections", async s => {
    const { page } = await open(s, { status: "coding", tasks: [
      { ...task, agent_role: "frontend", status: "running", started_at: new Date(Date.now() - 65000).toISOString() },
      { ...task, id: "t2", agent_role: "backend", status: "retrying" },
    ] });
    const active = page.getByRole("region", { name: "当前执行" });
    await active.getByText(/1:\d\d/).waitFor();
    await active.getByText(/后端开发 · 重试中/).click();
    const selector = page.getByLabel("按任务筛选运行记录");
    assert.equal(await selector.inputValue(), "t2");
    await active.getByText("前端开发").click();
    await page.waitForFunction(() => document.querySelector('[aria-label="按任务筛选运行记录"]')?.value === "t1");
  });
});

import assert from "node:assert/strict";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { browserType } from "./browser.mjs";
import { createServer } from "vite";

async function setup(t) {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    envFile: false, server: { host: "127.0.0.1", port: 0, hmr: false },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 320, height: 568 }, hasTouch: true });
  page.setDefaultTimeout(5000);
  const errors = [], dialogs = [];
  page.on("pageerror", e => errors.push(e.message));
  page.on("dialog", async d => { dialogs.push(d.message()); await d.dismiss(); });
  const base = "http://127.0.0.1:" + vite.httpServer.address().port + "/";
  const dialog = page.getByRole("dialog", { name: "快捷命令面板" });
  const search = dialog.getByLabel("搜索命令或项目");
  const active = dialog.getByRole("option", { selected: true });
  return { page, base, errors, dialogs, dialog, search, active };
}

test("project commands retain file drafts, support IME and work without search", { timeout: 45000 }, async t => {
  const { page, base, errors, dialogs, dialog, search, active } = await setup(t);
  const project = base + "#/projects/a";
  const path = "src/main.py";
  const projects = ["北区仓库", "南区仓库"].map((name, i) => ({
    id: i ? "b" : "a", name, status: "completed", requirement: "管理库存",
    task_count: 0, completed_tasks: 0, updated_at: "2026-04-02T03:33:22Z",
  }));
  await page.routeWebSocket(/\/ws\/projects\//, () => {});
  await page.route("**/api/**", route => {
    const send = json => route.fulfill({ json });
    switch (new URL(route.request().url()).pathname) {
      case "/api/projects/search": {
        const { query } = route.request().postDataJSON();
        if (query === "质量 测试") return route.fulfill({ status: 503, json: { detail: "离线" } });
        const items = projects.filter(p => p.name.includes(query));
        return send({ items, matched: items.length, total: 2, completed: 2, active: 0, failed: 0, page: 1 });
      }
      case "/api/projects/a": return send({ ...projects[0], config: {}, tasks: [] });
      case "/api/projects/a/metrics": return send({ total_runs: 0 });
      case "/api/projects/a/runs": return send({ total: 0, items: [] });
      case "/api/projects/a/artifacts": return send({ files: [{ path, size: 8 }] });
      case "/api/projects/a/artifacts/file": return send({ path, size: 8, content: "original", revision: "v1" });
      case "/api/projects/a/preview/status": return send({ running: false });
      default: return route.abort();
    }
  });

  const open = async () => {
    await page.keyboard.press("Control+k");
    await search.waitFor();
    assert(await search.evaluate(input => input === document.activeElement));
  };
  const go = async (term, label, suffix) => {
    await open();
    await search.fill(term);
    await active.filter({ hasText: label }).waitFor();
    await search.press("Enter");
    await page.waitForURL(project + suffix);
  };
  await page.goto(base);
  await page.getByRole("button", { name: "快捷命令" }).tap();
  await active.filter({ hasText: "返回项目列表" }).waitFor();
  assert.equal(await dialog.getByText("当前项目").count(), 0);
  await dialog.getByRole("option", { name: /北区仓库/ }).tap();
  await page.getByRole("navigation", { name: "项目视图" }).waitFor();
  await go("ARTIFACTS", "成果文件", "/files");
  await page.getByRole("button", { name: path, exact: true }).tap();
  await page.getByRole("button", { name: "编辑文件", exact: true }).tap();
  const editor = page.getByLabel("编辑文件内容");
  await editor.fill("未保存的代码");

  await open();
  const views = dialog.getByRole("group", { name: "当前项目" });
  assert.equal(await views.getByRole("option").count(), 5);
  assert.equal(await views.getByRole("option", { name: /成果文件/ }).getAttribute("aria-current"), "true");
  assert.equal(await dialog.getByRole("option", { name: /跟随系统/ }).getAttribute("aria-current"), "true");
  assert(await dialog.getByRole("listbox").evaluate(list => list.scrollWidth <= list.clientWidth));
  await dialog.getByRole("option", { name: /南区仓库/ }).waitFor();
  if (process.env.MADP_E2E_EVIDENCE_DIR) {
    await dialog.screenshot({ path: join(process.env.MADP_E2E_EVIDENCE_DIR, "palette.png") });
  }
  await search.press("End");
  await active.filter({ hasText: "南区仓库" }).waitFor();
  await search.press("Home");
  await active.filter({ hasText: "任务协作" }).waitFor();
  await search.press("ArrowDown");
  await active.filter({ hasText: "运行历史" }).waitFor();
  assert.equal(await search.getAttribute("aria-activedescendant"), await active.getAttribute("id"));
  await search.press("Enter");
  await page.waitForURL(project + "/runs");

  await open();
  await search.dispatchEvent("compositionstart");
  await search.fill("质量 测试");
  await search.press("Enter");
  await search.dispatchEvent("keydown", { key: "Escape" });
  assert(await dialog.isVisible());
  assert.equal(page.url(), project + "/runs");
  await search.dispatchEvent("compositionend");
  await dialog.getByText(/项目搜索暂不可用/).waitFor();
  await active.filter({ hasText: "测试与审查" }).waitFor();
  await search.press("Enter");
  await page.waitForURL(project + "/quality");

  await open();
  await dialog.getByRole("option", { name: /交付记录/ }).tap();
  await page.waitForURL(project + "/deliveries");
  await go("任务", "任务协作", "");
  await go("文件", "成果文件", "/files");
  assert.equal(await editor.inputValue(), "未保存的代码");
  // Selecting the current view again should bring its controls back into view,
  // without resetting the draft or adding a duplicate browser history entry.
  const entries = await page.evaluate(() => { window.scrollTo(0, 0); return history.length; });
  await go("文件", "成果文件", "/files");
  await page.waitForFunction(() => scrollY > 0 && document.activeElement?.matches('nav [aria-current="page"]'));
  assert.equal(await page.evaluate(() => history.length), entries);
  assert.equal(await editor.inputValue(), "未保存的代码");
  assert.deepEqual(dialogs, []);

  await open();
  await search.fill("南区");
  await active.filter({ hasText: "南区仓库" }).waitFor();
  const denied = page.waitForEvent("dialog");
  await search.press("Enter");
  await denied;
  await page.waitForURL(project + "/files");
  assert.equal(dialogs.length, 1);
  assert.equal(await editor.inputValue(), "未保存的代码");
  assert.deepEqual(errors, []);
});

test("palette pages through project results and retries without opening stale rows", { timeout: 30000 }, async t => {
  const { page, base, errors, dialog, search, active } = await setup(t);
  const projects = Array.from({ length: 14 }, (_, i) => ({
    id: String(i), name: "租赁 " + (i + 1) + (i === 13 ? "A".repeat(150) : ""),
    status: "completed", task_count: 0, completed_tasks: 0, requirement: "日期冲突校验",
    created_at: "2026-04-02T03:33:22Z", updated_at: "2026-04-02T03:33:22Z",
  }));
  let fail = true;
  const retry = Promise.withResolvers();
  const again = Promise.withResolvers();
  t.after(() => { retry.resolve(); again.resolve(); });
  let searches = 0;
  await page.route("**/api/**", async route => {
    if (!route.request().url().endsWith("/api/projects/search")) return route.abort();
    const { page = 1, limit, scope, query } = route.request().postDataJSON();
    if (scope === "name") {
      assert.equal(limit, 12);
      if (page === 2) {
        if (fail) {
          fail = false;
          return route.fulfill({ status: 503, json: { detail: "离线" } });
        }
        await retry.promise;
      }
      if (query === "租赁" && ++searches > 1) await again.promise;
    }
    const rows = projects.filter(p => p.name.includes(query));
    return route.fulfill({ json: {
      items: rows.slice((page - 1) * limit, page * limit), matched: rows.length, total: projects.length,
      active: 0, completed: 14, failed: 0, page,
    } });
  });

  await page.goto(base);
  await page.getByRole("button", { name: "快捷命令" }).tap();
  const projectGroup = dialog.getByRole("group", { name: "跳转项目" });
  const next = dialog.getByRole("button", { name: "下一页" });
  await next.waitFor();
  assert.equal(await projectGroup.getByRole("option").count(), 12);
  await next.tap();
  await dialog.getByText("项目搜索暂不可用").waitFor();
  assert.equal(await projectGroup.count(), 0);
  await dialog.getByRole("button", { name: "重试" }).tap();
  await dialog.getByText("正在搜索项目…").waitFor();
  assert(await search.evaluate(node => node === document.activeElement));
  await search.press("Enter"); // No stale project or implicit "return home" while paging.
  assert(await dialog.isVisible());
  retry.resolve();
  await active.filter({ hasText: "租赁 13" }).waitFor();
  assert.equal(await projectGroup.getByRole("option").count(), 2);
  assert(await next.isDisabled());
  assert(await dialog.getByRole("listbox").evaluate(node => node.scrollWidth <= node.clientWidth));
  await search.press("PageUp");
  await dialog.getByText("项目 1 / 2 页").waitFor();
  await search.press("PageDown");
  await active.filter({ hasText: "租赁 13" }).waitFor();
  await search.fill("租赁");
  await dialog.getByText("项目 1 / 2 页").waitFor();
  await search.fill("租赁B");
  await search.fill("租赁");
  await dialog.getByText("正在搜索项目…").waitFor();
  assert.equal(await search.getAttribute("aria-activedescendant"), null);
  await search.press("Enter");
  assert(await dialog.isVisible());
  again.resolve();
  await active.filter({ hasText: "租赁 1" }).waitFor();
  await search.press("ArrowUp");
  await active.filter({ hasText: "租赁 12" }).waitFor();
  assert(await active.evaluate(node => {
    const box = node.closest('[role="listbox"]').getBoundingClientRect();
    const row = node.getBoundingClientRect();
    return box.top <= row.top + 1 && row.bottom <= box.bottom + 1;
  }));
  await search.press("Escape");
  await dialog.waitFor({ state: "hidden" });
  assert.deepEqual(errors, []);
});

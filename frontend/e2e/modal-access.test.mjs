import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { browserType } from "./browser.mjs";
import { createServer } from "vite";

test("modal keyboard navigation, IME and project search", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    envFile: false, server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  page.setDefaultTimeout(3500);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  const projects = Array.from({ length: 14 }, (_, i) => ({
    id: String(i), name: i === 13 ? "往期库存台账" : "样例项目 " + i,
    requirement: "测试", task_count: 0, completed_tasks: 0, status: i === 13 ? "completed" : "planning",
    created_at: "2026-10-10T12:00:00", updated_at: "2026-10-10T12:00:00",
  }));
  const gate = Promise.withResolvers();
  const save = Promise.withResolvers();
  t.after(() => gate.resolve());
  t.after(() => save.resolve());
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/projects/search") {
      const { query, scope } = route.request().postDataJSON();
      if (scope === "name" && ["样例", "库存"].includes(query)) await gate.promise;
      if (query === "失联") return route.fulfill({ status: 503, json: { detail: "离线" } });
      const matches = projects.filter(p => p.name.includes(query));
      return route.fulfill({ json: {
        items: matches.slice(0, 12), matched: matches.length, total: projects.length,
        active: 0, completed: 1, failed: 0, page: 1,
      } });
    }
    if (path === "/api/system/status") return route.fulfill({ json: { llm: { configured: true, model: "fixture" } } });
    if (path === "/api/system/config" && route.request().method() === "PUT") await save.promise;
    if (path === "/api/system/config") return route.fulfill({ json: {
      llm_base_url: "https://example.invalid", llm_model: "fixture", has_api_key: true,
      sandbox_backend: "local", project_token_budget: 0, max_parallel_tasks: 2, debug_max_rounds: 3,
    } });
    if (path === "/api/skills") return route.fulfill({ json: [] });
    return route.abort();
  });
  t.beforeEach(async () => { await page.goto("http://127.0.0.1:" + vite.httpServer.address().port); });
  const dialog = page.getByRole("dialog");
  const command = page.getByRole("button", { name: /快捷命令/ });
  const search = dialog.getByLabel("搜索命令或项目");
  const press = key => page.keyboard.press(key);
  const focused = locator => locator.evaluate(node => node === document.activeElement);

  await t.test("filters before limiting, scrolls to the selected option and ignores IME confirmation", async () => {
    await command.click();
    await dialog.getByRole("option", { name: /样例项目 11/ }).waitFor();
    assert(await focused(search));
    await press("ArrowUp");
    const current = dialog.getByRole("option", { selected: true });
    await page.waitForFunction(() => {
      const selected = document.querySelector('[role="option"][aria-selected="true"]');
      return selected?.textContent.includes("样例项目 11")
        && selected.getBoundingClientRect().bottom <= selected.parentElement.getBoundingClientRect().bottom + 1;
    });
    assert.equal(await search.getAttribute("aria-activedescendant"), await current.getAttribute("id"));
    const pending = page.waitForRequest(req => req.url().endsWith("/api/projects/search")
      && req.postDataJSON().scope === "name" && req.postDataJSON().query === "样例");
    await search.fill("样例");
    const slow = await pending;
    const aborted = page.waitForEvent("requestfailed", req => req === slow);
    await search.fill("库存");
    await press("Enter"); // The stale project must not open during debounce.
    await aborted;
    gate.resolve();
    await current.filter({ hasText: "往期库存台账" }).waitFor();
    assert.match(await current.innerText(), /已交付/);
    await search.fill("失联");
    await dialog.getByText(/项目搜索暂不可用/).waitFor();
    await search.fill("模型");
    for (const key of ["Enter", "Escape"]) await search.dispatchEvent("keydown", { key, isComposing: true });
    assert(await focused(search));
    await press("Tab");
    assert(await focused(dialog.getByRole("button", { name: "关闭命令面板" })));
    await press("Enter");
    await dialog.waitFor({ state: "detached" });
    assert(await focused(command));
  });

  await t.test("palette to settings preserves the opener and cycles focus in both directions", async () => {
    await command.click();
    await search.fill("模型");
    await press("Enter");
    await dialog.locator("#cfg-model").waitFor();
    const first = dialog.getByRole("button", { name: "关闭设置" });
    const last = dialog.getByRole("button", { name: "关闭", exact: true });
    assert(await focused(first));
    await press("Shift+Tab");
    assert(await focused(last));
    await press("Tab");
    assert(await focused(first));
    await command.focus();
    assert(await focused(first));
    await dialog.getByRole("button", { name: "保存并热生效" }).click();
    await dialog.getByText("保存中...").waitFor();
    await press("Tab");
    assert(await focused(dialog));
    await press("Escape");
    assert(await dialog.isVisible());
    save.resolve();
    await dialog.getByText(/已保存到/).waitFor();
    await press("Escape");
    await dialog.waitFor({ state: "detached" });
    assert(await focused(command));
  });

  await t.test("the skills editor keeps focus, rejects nested shortcuts and protects dirty input", async () => {
    const opener = page.getByRole("button", { name: "技能管理", exact: true });
    await opener.click();
    await dialog.getByRole("button", { name: /新建技能/ }).click();
    const title = dialog.locator("#sk-title");
    await title.fill("仍在编辑");
    await press("Control+k");
    assert.equal(await dialog.count(), 1);
    assert(await focused(title));
    page.once("dialog", d => d.dismiss());
    await press("Escape");
    assert.equal(await title.inputValue(), "仍在编辑");
    page.once("dialog", d => d.accept());
    await press("Escape");
    await dialog.waitFor({ state: "detached" });
    assert(await focused(opener));
  });
  assert.deepEqual(errors, []);
});

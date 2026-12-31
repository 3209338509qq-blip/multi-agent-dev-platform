import assert from "node:assert/strict";
import { test } from "node:test";
import { browserType, nextControlKey } from "./browser.mjs";
import { workbenchOrigin } from "./workbench.mjs";

test("directory shortcuts, search scope and keyboard navigation", { timeout: 30000 }, async t => {
  const appOrigin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const projects = [
    { id: "a", name: "研发 [A+]", status: "completed", requirement: "安全显示 <b>[A+]</b>" },
    { id: "b", name: "排期", status: "failed", requirement: "排期".repeat(60) + "按 [A+] 分类",
      stages: [{ role: "test", status: "failed", count: 1 }], blocked_tasks: 2 },
    { id: "c", name: "试运行", status: "coding", requirement: "场次预约",
      stages: [{ role: "backend", status: "retrying", count: 2 }, { role: "frontend", status: "running", count: 1 }] },
    { id: "d", name: "D".repeat(255), status: "planning", requirement: "业务".repeat(80) + "尾部", updated_at: "bad" },
  ].map(project => ({
    completed_tasks: project.status === "completed" ? 7 : 0, task_count: 7,
    updated_at: "2026-04-02T03:33:22Z", ...project,
  }));
  await page.routeWebSocket(/\/ws\/projects\//, () => {});
  await page.route("**/api/**", route => {
    const path = new URL(route.request().url()).pathname;
    const send = json => route.fulfill({ json });
    if (path === "/api/projects/search") {
      const { scope, category, query, stage } = route.request().postDataJSON();
      const items = projects.filter(p => (category === "all" || p.status === (category === "active" ? "coding" : category)) &&
        (!stage || p.stages?.some(s => s.role === stage)) &&
        (p.name.includes(query) || (scope !== "name" && p.requirement.includes(query))))
        .map(p => ({ ...p, requirement: p.requirement.slice(0, 160) }));
      return send({ items, page: 1, matched: items.length, total: projects.length, active: 1, failed: 1, completed: 1 });
    }
    if (path === "/api/projects/a") return send({ ...projects[0], tasks: [], config: {} });
    if (path.endsWith("/metrics")) return send({ total_runs: 0 });
    if (path.endsWith("/artifacts")) return send({ files: [] });
    if (path.endsWith("/preview/status")) return send({ running: false });
    if (path.endsWith("/runs")) return send({ total: 0, items: [] });
    return route.fulfill({ status: 404, json: {} });
  });

  await page.goto(appOrigin);
  const card = name => page.getByRole("article", { name });
  const completed = card("研发 [A+]");
  await completed.waitFor();
  assert.equal(await completed.getByRole("link").count(), 3);
  assert.equal(await card("排期").getByRole("link", { name: /运行历史/ }).getAttribute("href"), "#/projects/b/runs");
  assert.equal(await card("排期").getByRole("link", { name: /测试与审查/ }).getAttribute("href"), "#/projects/b/quality");
  assert.equal(await card("试运行").getByRole("link", { name: /交付记录/ }).count(), 0);
  assert.equal(await card("D".repeat(255)).getByRole("link", { name: /运行历史/ }).count(), 0);
  const button = name => page.getByRole("button", { name, exact: true });
  for (const width of [320, 390, 681, 768, 801, 1024, 1280, 1440]) {
    await page.setViewportSize({ width, height: 800 });
    await page.emulateMedia({ colorScheme: width === 390 ? "dark" : "light", reducedMotion: "reduce" });
    for (const name of ["卡片视图", "列表视图"]) {
      await button(name).click();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      assert(await completed.evaluate(el => el.scrollWidth <= el.clientWidth), name + width);
      assert(await card("试运行").getByText(/后端开发 重试中 × 2 · 前端开发 执行中/).isVisible());
      assert(await card("排期").getByText(/自动测试 失败 · 2 项受阻/).isVisible());
      assert(await completed.locator(".project-links").evaluate(el =>
        el.firstElementChild.getBoundingClientRect().top < el.lastElementChild.getBoundingClientRect().bottom &&
        el.firstElementChild.getBoundingClientRect().bottom > el.lastElementChild.getBoundingClientRect().top
      ), "shortcut row wrapped at " + name + width);
    }
  }
  await page.setViewportSize({ width: 360, height: 780 });
  const search = page.getByRole("searchbox", { name: "搜索项目" });
  await search.fill("尾部");
  await page.getByText("匹配内容在需求后文，打开项目查看").waitFor();
  await search.fill("[A+]");
  await page.getByText("匹配 2 / 4 个项目").waitFor();
  assert.match(await card("排期").locator(".project-summary").innerText(), /^….{8}\[A\+\]/);
  assert(await card("排期").locator("mark").isVisible());
  assert.deepEqual(await completed.locator("mark").allTextContents(), ["[A+]", "[A+]"]);
  assert.equal(await completed.locator(".project-summary b").count(), 0);
  const nameOnly = page.getByRole("checkbox", { name: "仅搜名称" });
  await nameOnly.check();
  await page.getByText("匹配 1 / 4 个项目").waitFor();
  assert.deepEqual(await completed.locator("mark").allTextContents(), ["[A+]"]);
  const runs = completed.getByRole("link", { name: /运行历史/ });
  await completed.getByRole("button").focus();
  await page.keyboard.press(nextControlKey);
  assert(await runs.evaluate(el => el === document.activeElement));
  await page.keyboard.press("Enter");
  await page.waitForURL(url => url.hash === "#/projects/a/runs");
  await page.getByRole("region", { name: "运行记录" }).waitFor();
  await page.goBack();
  await completed.waitFor();
  assert(await nameOnly.isChecked());
  assert(await runs.evaluate(el => el === document.activeElement), "Back should focus the original run shortcut");
  await completed.getByRole("link", { name: /成果文件/ }).click();
  await page.waitForURL(url => url.hash === "#/projects/a/files");
  await page.getByRole("region", { name: "成果文件" }).waitFor();
  await page.getByRole("button", { name: /返回列表/ }).click();
  await completed.waitFor();
  assert(await completed.getByRole("link", { name: /成果文件/ }).evaluate(el => el === document.activeElement));
  assert.equal(await search.inputValue(), "[A+]");
  await button("查看失败 · 1").click();
  await card("排期").waitFor();
  assert.equal(await search.inputValue(), "");
  assert.equal(await button("查看失败 · 1").getAttribute("aria-pressed"), "true");
  assert(await button("失败").evaluate(el => el === document.activeElement));
  const failure = page.getByRole("combobox", { name: "失败环节" });
  assert.equal(await failure.locator("option[value=debug]").count(), 0);
  assert.equal(await failure.locator("option[value=test]").textContent(), "自动测试与修复");
  await failure.selectOption("backend");
  await page.getByText("匹配 0 / 4 个项目").waitFor();
  await failure.selectOption("test");
  await card("排期").waitFor();
  await button("运行中").click();
  const active = page.getByRole("combobox", { name: "执行环节" });
  assert.equal(await active.inputValue(), "");
  await active.selectOption("frontend");
  await card("试运行").waitFor();
  await button("失败").click();
  assert.equal(await failure.inputValue(), "");
  await search.fill("[A+]");
  await card("排期").waitFor();
  assert(!(await nameOnly.isChecked()));
  await button("清空筛选").click();
  assert(await button("全部").evaluate(el => el === document.activeElement));
  await completed.getByRole("link", { name: /交付记录/ }).click();
  await page.waitForURL(url => url.hash === "#/projects/a/deliveries");
  await page.locator('[aria-label="交付记录"][aria-current="page"]').waitFor();
  assert.deepEqual(errors, []);
});

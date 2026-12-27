import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { browserType } from "./browser.mjs";
import { createServer } from "vite";

async function skillPage(t) {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)), envFile: false,
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 1180, height: 820 }, colorScheme: "dark" });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.route("**/api/system/status", route => route.fulfill({ json: { llm: { configured: true, model: "fixture" } } }));
  await page.route("**/api/projects/search", route => route.fulfill({
    json: { items: [], matched: 0, total: 0, page: 1, active: 0, failed: 0, completed: 0 },
  }));
  const opener = page.getByRole("button", { name: "技能管理", exact: true });
  const open = async () => {
    await page.goto("http://127.0.0.1:" + vite.httpServer.address().port);
    await opener.click();
  };
  return { page, errors, opener, open };
}

const focused = control => control.evaluate(node => node === document.activeElement);

test("skill filters stay local, isolate late details and survive editing", { timeout: 30000 }, async t => {
  const { page, errors, opener, open } = await skillPage(t);
  const reads = [];
  const stalled = Promise.withResolvers();
  t.after(() => stalled.resolve());
  let failNextRead = false;
  const catalog = Array.from({ length: 25 }, (_, i) => ({
    name: "design-" + i, title: "规范 " + i, builtin: false, revision: "a".repeat(64),
    roles: ["frontend"], description: i === 8 ? "布局设计" : "前端开发",
  }));
  catalog.push({ ...catalog[0], name: "api-check", title: "接口审查",
    roles: ["review", "backend"], description: "边界" + "X".repeat(180) });
  await page.route(/\/api\/skills(?:\/|$)/, async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/skills" && request.method() === "GET") {
      if (failNextRead) {
        failNextRead = false;
        return route.fulfill({ status: 503, json: { detail: "更新后离线" } });
      }
      return route.fulfill({ json: catalog });
    }
    const item = catalog.find(s => "/api/skills/" + s.name === path);
    if (!item || !["GET", "PUT"].includes(request.method())) {
      errors.push(path);
      return route.abort();
    }
    if (request.method() === "PUT") {
      const update = request.postDataJSON();
      assert.equal(update.expected_revision, item.revision);
      Object.assign(item, update, { revision: "b".repeat(64) });
      failNextRead = true;
    } else {
      reads.push(item.name);
      if (item.name === "design-8") await stalled.promise;
    }
    await route.fulfill({ json: { ...item, instructions: "仅正文可见 " + item.name } });
  });
  await open();
  const dialog = page.getByRole("dialog");
  const search = dialog.getByRole("searchbox", { name: "搜索技能" });
  const roles = dialog.getByRole("combobox", { name: "按适用角色筛选" });
  const list = dialog.getByRole("region", { name: "技能列表" });
  const rows = list.locator(".skill-item-btn");
  const preview = dialog.getByRole("region", { name: "技能详情" });
  const clear = dialog.getByRole("button", { name: "清空筛选" });

  await search.fill(" 布局 ");
  assert.equal(await rows.count(), 1);
  assert.deepEqual(reads, []);
  await search.press("Enter");
  assert(await focused(rows.first()));
  const pending = page.waitForRequest(req => req.url().endsWith("/skills/design-8"));
  await page.keyboard.press("Enter");
  await pending;
  await roles.selectOption("review");
  await list.getByText(/没有匹配的技能/).waitFor();
  await search.fill("API-ChEcK");
  const late = page.waitForResponse(res => res.url().endsWith("/skills/design-8"));
  stalled.resolve();
  await (await late).finished();
  assert.doesNotMatch(await preview.innerText(), /design-8/);
  await search.press("ArrowDown");
  await page.keyboard.press("Enter");
  await preview.getByText("仅正文可见 api-check").waitFor();
  assert(await focused(preview));
  await page.keyboard.press("Tab");
  assert(await focused(preview.getByRole("button", { name: "编辑技能" })));
  await preview.getByRole("button", { name: "返回技能列表" }).click();
  assert(await focused(rows.first()));
  await search.fill("仅正文可见");
  assert.equal(await rows.count(), 0);
  assert.equal(await preview.locator("pre").count(), 0);
  await clear.click();
  assert(await focused(search));
  assert.equal(await roles.inputValue(), "");
  assert.equal(await rows.count(), catalog.length);
  assert.deepEqual(reads, ["design-8", "api-check"]);

  await search.dispatchEvent("compositionstart");
  await search.fill("jie");
  await search.dispatchEvent("keydown", { key: "Enter", isComposing: true, bubbles: true });
  await search.dispatchEvent("keydown", { key: "Escape", isComposing: true, bubbles: true });
  assert(await focused(search));
  assert.equal(await rows.count(), catalog.length);
  await search.fill("接口");
  await search.dispatchEvent("compositionend", { data: "接口" });
  assert.equal(await rows.count(), 1);
  for (const width of [1024, 681, 680, 515, 390, 320]) {
    await page.setViewportSize({ width, height: 690 });
    assert(await dialog.evaluate(el => el.getBoundingClientRect().right <= innerWidth &&
      [el, ...el.querySelectorAll(".skill-filters,.skills-list,.skill-preview")].every(
        node => node.scrollWidth <= node.clientWidth + 1)), "skills fit " + width);
  }
  await search.press("Escape");
  assert.equal(await search.inputValue(), "");
  await search.fill("规范");
  await roles.selectOption("frontend");
  const target = rows.filter({ hasText: "design-21" });
  await target.click();
  await preview.getByText("仅正文可见 design-21").waitFor();
  assert(await focused(preview));
  const offset = await list.evaluate(el => el.scrollTop);
  assert(offset > 0);
  await dialog.getByRole("button", { name: "编辑技能" }).click();
  const title = dialog.locator("#sk-title");
  await title.fill("规范草稿");
  page.once("dialog", d => d.dismiss());
  await dialog.getByRole("button", { name: "返回列表" }).click();
  assert.equal(await title.inputValue(), "规范草稿");
  page.once("dialog", d => d.accept());
  await dialog.getByRole("button", { name: "取消", exact: true }).click();
  assert.equal(await search.inputValue(), "规范");
  assert.equal(await roles.inputValue(), "frontend");
  assert(await focused(target));
  assert(Math.abs(await list.evaluate(el => el.scrollTop) - offset) <= 1);
  await dialog.getByRole("button", { name: "编辑技能" }).click();
  await title.fill("新名称");
  await dialog.getByRole("button", { name: "保存技能修改" }).click();
  await dialog.getByRole("alert").filter({ hasText: "更新后离线" }).waitFor();
  await preview.getByText(/当前技能不在筛选结果/).waitFor();
  assert.equal(await target.count(), 0);
  await clear.click();
  await preview.getByText("新名称").waitFor();
  assert.match(await target.innerText(), /新名称/);
  await search.press("Escape");
  assert(await focused(opener));
  assert.deepEqual(errors, []);
});

test("catalog recovery reconciles shared roles, deleted skills and stale detail responses", { timeout: 30000 }, async t => {
  const { page, errors, open } = await skillPage(t);
  await page.setViewportSize({ width: 320, height: 660 });
  const entry = (name, roles, builtin = true) => ({ name, title: name, roles, builtin,
    description: "用途", revision: builtin ? undefined : "a".repeat(64) });
  const catalog = [
    entry("acceptance-plan", ["pm", "architect"]), entry("webapp-testing", ["backend", "frontend"]),
    entry("verification-before-completion", ["review"]), entry("gone", ["frontend"], false),
    entry("remove", ["frontend"], false),
  ];
  let fail = true, deletions = 0;
  const stale = Promise.withResolvers();
  t.after(() => stale.resolve());
  await page.route(/\/api\/skills(?:\/|$)/, async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.pathname === "/api/skills") {
      if (fail) return route.fulfill({ status: 503, json: { detail: "目录离线" } });
      return route.fulfill({ json: catalog });
    }
    const name = url.pathname.split("/").at(-1);
    if (req.method() === "DELETE") {
      assert.equal(name, "remove");
      assert.equal(url.searchParams.get("expected_revision"), "a".repeat(64));
      catalog.splice(catalog.findIndex(s => s.name === name), 1);
      deletions++;
      fail = true;
      return route.fulfill({ json: { name, status: "deleted" } });
    }
    const item = catalog.find(s => s.name === name);
    if (!item) return route.fulfill({ status: 404, json: { detail: "技能不存在" } });
    if (name === "acceptance-plan") await stale.promise;
    return route.fulfill({ json: { ...item, instructions: "指令 " + name } });
  });
  await open();
  const dialog = page.getByRole("dialog");
  const search = dialog.getByRole("searchbox");
  const roles = dialog.getByRole("combobox");
  const retry = dialog.getByRole("button", { name: "重试加载目录" });
  const list = dialog.getByRole("region", { name: "技能列表" });
  const preview = dialog.getByRole("region", { name: "技能详情" });
  const skill = name => list.locator(".skill-item-btn", { hasText: name });
  await dialog.getByRole("alert").filter({ hasText: "目录离线" }).waitFor();
  assert.equal(await dialog.getByText("暂无可用技能").count(), 0);
  await retry.click();
  await dialog.getByRole("alert").filter({ hasText: "目录离线" }).waitFor();
  assert(await focused(retry));
  fail = false;
  await retry.click();
  await roles.waitFor();
  assert(await focused(search));
  for (const role of ["pm", "architect", "backend", "frontend", "review"]) {
    await roles.selectOption(role);
    const roleName = await roles.locator("option:checked").textContent();
    assert((await dialog.locator(".skill-filters [aria-live]").textContent()).includes(roleName));
    assert.deepEqual(await list.locator("strong").allTextContents(),
      catalog.filter(s => s.roles.includes(role)).map(s => s.name));
  }
  await dialog.getByRole("button", { name: "清空筛选" }).click();
  assert(await focused(search));
  const pending = page.waitForRequest(req => req.url().endsWith("/skills/acceptance-plan"));
  await skill("acceptance-plan").click();
  await pending;
  await dialog.getByRole("button", { name: "刷新目录" }).click();
  await skill("webapp-testing").waitFor();
  const late = page.waitForResponse(res => res.url().endsWith("/skills/acceptance-plan"));
  stale.resolve();
  await (await late).finished();
  assert.equal(await preview.locator("pre").count(), 0);

  await roles.selectOption("frontend");
  await skill("gone").click();
  await preview.getByRole("button", { name: "编辑技能" }).click();
  const external = catalog.find(s => s.name === "gone");
  external.roles = ["backend"];
  external.revision = "b".repeat(64);
  await dialog.getByRole("button", { name: "返回列表", exact: true }).click();
  await roles.waitFor();
  assert.equal(await roles.inputValue(), "frontend");
  assert.equal(await skill("gone").count(), 0);
  assert.equal(await preview.locator("pre").count(), 0);
  assert(await focused(search));
  await roles.selectOption("backend");
  await skill("gone").click();
  await preview.getByRole("button", { name: "编辑技能" }).click();
  await dialog.locator("#sk-title").fill("草稿仍在");
  catalog.splice(catalog.findIndex(s => s.name === "gone"), 1);
  await dialog.getByRole("button", { name: "核对最新版本" }).click();
  await dialog.getByText(/技能不存在/).waitFor();
  assert.equal(await dialog.locator("#sk-title").inputValue(), "草稿仍在");
  page.once("dialog", d => d.accept());
  await dialog.getByRole("button", { name: "返回列表", exact: true }).click();
  await roles.waitFor();
  assert.equal(await roles.inputValue(), "backend");
  assert.equal(await skill("gone").count(), 0);
  assert.equal(await preview.locator("pre").count(), 0);
  assert(await focused(search));

  await roles.selectOption("frontend");
  await skill("remove").click();
  await preview.getByText("指令 remove").waitFor();
  page.once("dialog", d => d.accept());
  await list.getByRole("button", { name: /删除/ }).click();
  await retry.waitFor();
  assert.equal(await skill("remove").count(), 0);
  assert.equal(await preview.locator("pre").count(), 0);
  fail = false;
  await retry.click();
  await roles.waitFor();
  assert.equal(await roles.inputValue(), "frontend");
  assert.deepEqual(await list.locator("strong").allTextContents(), ["webapp-testing"]);
  assert.equal(await dialog.getByRole("alert").count(), 0);
  assert.equal(deletions, 1);
  assert.deepEqual(errors, []);
});

import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { browserType } from "./browser.mjs";
import { createServer } from "vite";

test("project drafts, skill selection and filters survive normal editing on a phone", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    envFile: false,
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 360, height: 800 } });
  page.setDefaultTimeout(4000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  const status = { llm: { model: "fixture", base_url_host: "example.invalid", configured: true } };
  const projects = ["planning", "failed", "cancelled", "completed", "coding"].map((s, i) => ({
    id: String(i), name: "工作台" + i, status: s, requirement: "复习需求", created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(), completed_tasks: 0, task_count: 1,
  }));
  let skills = ["alpha", "beta", "gamma"];
  let submitOK = false;
  let searchOffline = false;
  let releaseSearch;
  const delayed = new Promise(resolve => { releaseSearch = resolve; });
  t.after(() => releaseSearch());
  const requests = [];
  await page.route("**/api/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/system/status") return route.fulfill({ json: status });
    if (path === "/api/skills") return route.fulfill({
      json: skills.map(name => ({ name, title: name, description: "示例", roles: ["backend"] })),
    });
    if (path === "/api/projects/search") {
      const { query, category } = request.postDataJSON();
      if (query === "工作台1") await delayed;
      if (searchOffline) return route.fulfill({ status: 503, json: { detail: "暂时不可用" } });
      const items = projects.filter(p => (category === "all" || p.status === category) && p.name.includes(query));
      return route.fulfill({ json: { items, page: 1, matched: items.length, total: 5, active: 1, failed: 1, completed: 1 } });
    }
    if (path === "/api/projects") {
      requests.push(request.postDataJSON());
      return submitOK ? route.fulfill({ status: 201, json: { id: "new" } })
        : route.fulfill({ status: 409, json: { detail: "模拟失败" } });
    }
    return route.fulfill({ status: 404, json: { detail: "未加载" } });
  });
  await page.routeWebSocket(/\/ws\/projects\//, socket => socket.onMessage(() => {}));
  const base = "http://127.0.0.1:" + vite.httpServer.address().port;
  const click = name => page.getByRole("button", { name, exact: typeof name === "string" }).click();
  const name = page.locator("#project-name");
  const req = page.locator("#project-requirement");
  const stored = () => page.evaluate(() => sessionStorage.getItem("madp:project-draft:v1"));
  const fits = () => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
  const card = page.getByRole("article", { name: "工作台3" });
  async function keepUnsavedDraft(target) {
    const original = page.url();
    const values = [await name.inputValue(), await req.inputValue()];
    await click("收起表单");
    const [type] = await Promise.all([
      page.waitForEvent("dialog").then(async dialog => {
        await dialog.dismiss();
        return dialog.type();
      }),
      target.click(),
    ]);
    assert.equal(type, "confirm");
    await page.waitForURL(original);
    await click("继续编辑草稿");
    assert.deepEqual([await name.inputValue(), await req.inputValue()], values);
  }

  await page.goto(base);
  await click("失败");
  await page.getByText("工作台1").waitFor();
  assert.equal(await page.locator(".project-row").count(), 1);
  assert.match(await page.locator(".project-row").innerText(), /工作台1/);
  await click("已取消");
  await page.getByText("工作台2").waitFor();
  assert.match(await page.locator(".project-row").innerText(), /工作台2/);
  await page.getByRole("searchbox", { name: "搜索项目" }).fill("工作台4");
  await page.getByText("匹配 0 / 5 个项目").waitFor();
  await click("清空筛选");
  await page.getByText("工作台0").waitFor();
  assert.equal(await page.locator(".project-row").count(), 5);
  const search = page.getByRole("searchbox", { name: "搜索项目" });
  const oldRequest = req => req.url().endsWith("/projects/search") && req.postDataJSON().query === "工作台1";
  const started = page.waitForRequest(oldRequest);
  await search.fill("工作台1");
  await started;
  const aborted = page.waitForEvent("requestfailed", oldRequest);
  await search.fill("工作台3");
  await aborted;
  releaseSearch();
  await page.getByText("工作台3").waitFor();
  assert.equal(await page.locator(".project-row").count(), 1);
  searchOffline = true;
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await page.getByText(/当前显示上次加载的结果/).waitFor();
  assert.match(await page.locator(".project-row").innerText(), /工作台3/);
  searchOffline = false;
  await click("重试");
  await page.getByRole("alert").waitFor({ state: "detached" });
  assert.equal(await search.inputValue(), "工作台3");
  await click(/新建项目/);
  await name.fill("课表");
  await req.fill("支持排课");
  await page.locator("#skill-beta").uncheck();
  assert(await fits());
  assert.deepEqual(JSON.parse(await stored()).skillIds, ["alpha", "gamma"]);
  page.once("dialog", dialog => dialog.dismiss());
  await click("库存台账");
  assert.equal(await name.inputValue(), "课表");
  assert.equal(await req.inputValue(), "支持排课");
  assert.deepEqual(JSON.parse(await stored()).skillIds, ["alpha", "gamma"]);
  skills = ["alpha", "beta", "delta"];
  await page.reload();
  await page.locator("#skill-delta").waitFor();
  assert.equal(await name.inputValue(), "课表");
  assert.equal(await req.inputValue(), "支持排课");
  assert.equal(await page.locator("#skill-alpha").isChecked(), true);
  assert.equal(await page.locator("#skill-beta").isChecked(), false);
  assert.equal(await page.locator("#skill-delta").isChecked(), false);
  await click("创建项目");
  await page.getByText(/模拟失败/).waitFor();
  assert.deepEqual(requests[0].config.skill_ids, ["alpha"]);
  assert.equal(JSON.parse(await stored()).requirement, "支持排课");
  page.once("dialog", dialog => dialog.accept());
  await click("库存台账");
  assert.equal(await name.inputValue(), "小仓库 · 库存台账");
  assert.deepEqual(JSON.parse(await stored()).skillIds, ["alpha"]);
  await req.fill("API_KEY=example-only");
  await page.getByText(/疑似包含凭据/).waitFor();
  await keepUnsavedDraft(card.getByRole("button"));
  assert.equal(await stored(), null);
  await req.fill("新需求");
  page.once("dialog", d => d.accept());
  await click("清除草稿");
  assert.equal(await name.inputValue(), "");
  assert.equal(await stored(), null);
  await click("库存台账");
  assert.equal(await name.inputValue(), "小仓库 · 库存台账");
  assert.match(await req.inputValue(), /并发领用不能超卖/);
  assert.equal(await page.locator('.preset-chip[aria-current="true"]').innerText(), "库存台账");
  assert(await req.evaluate(el => el.scrollHeight <= el.clientHeight + 1));
  assert(await fits());
  await req.fill("a".repeat(1500));
  assert.equal(await page.locator('.preset-chip[aria-current="true"]').count(), 0);
  assert(await req.evaluate(el => el.clientHeight < innerHeight * 0.6 && el.scrollHeight > el.clientHeight));
  assert(await fits());
  page.once("dialog", dialog => dialog.accept());
  await click("极简待办看板");
  submitOK = true;
  await click("创建项目");
  await page.waitForURL(url => url.hash === "#/projects/new");
  assert.equal(await stored(), null);

  // Completing an older request must not navigate away or clear the next draft.
  let releaseCreate;
  const previous = new Promise(resolve => { releaseCreate = resolve; });
  t.after(() => releaseCreate());
  await page.route("**/api/projects", async route => {
    await previous;
    return route.fulfill({ json: { id: "late" }, status: 201 });
  }, { times: 1 });
  await page.goto(base + "?late=1");
  await click(/新建项目/);
  await click("班费收支管理");
  const sent = page.waitForRequest("**/api/projects");
  await click("创建项目");
  await sent;
  await page.evaluate(() => { location.hash = "/projects/other"; });
  await page.getByRole("button", { name: /返回列表/ }).click();
  await name.fill("另一个草稿");
  const completed = page.waitForResponse("**/api/projects");
  releaseCreate();
  await (await completed).finished();
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
  assert.equal(new URL(page.url()).hash, "#/");
  assert.equal(JSON.parse(await stored()).name, "另一个草稿");

  await page.addInitScript(() => {
    Object.defineProperty(window, "sessionStorage", { get() { throw new Error("disabled"); } });
  });
  await page.goto(base + "?blocked=1");
  await click(/新建项目/);
  await click("班费收支管理");
  await page.getByText(/无法暂存草稿/).waitFor();
  await keepUnsavedDraft(card.getByRole("link", { name: /成果文件/ }));
  // A successful submission should release the guard before changing the hash.
  const dialogs = [];
  page.on("dialog", dialog => { dialogs.push(dialog.type()); return dialog.dismiss(); });
  await click("创建项目");
  await page.waitForURL(url => url.hash === "#/projects/new");
  await page.getByRole("button", { name: /返回列表/ }).waitFor();
  assert.deepEqual(dialogs, []);
  assert.equal(requests.length, 3);
  assert.deepEqual(errors, []);
});

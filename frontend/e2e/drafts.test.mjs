import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { createServer } from "vite";

test("project drafts, skill selection and filters survive normal editing on a phone", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    envFile: false,
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 360, height: 800 } });
  page.setDefaultTimeout(4000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  const status = { llm: { model: "fixture", base_url_host: "example.invalid", configured: true } };
  const projects = ["planning", "failed", "cancelled", "completed", "coding"].map((s, i) => ({
    id: String(i), name: "工作台" + i, status: s, requirement: "复习需求", created_at: new Date().toISOString(),
  }));
  let skills = ["alpha", "beta", "gamma"];
  let submitOK = false;
  const requests = [];
  await page.route("**/api/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/system/status") return route.fulfill({ json: status });
    if (path === "/api/skills") return route.fulfill({
      json: skills.map(name => ({ name, title: name, description: "示例", roles: ["backend"] })),
    });
    if (path === "/api/projects" && request.method() === "GET") return route.fulfill({ json: projects });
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

  await page.goto(base);
  await click("失败");
  assert.equal(await page.locator(".project-row").count(), 1);
  assert.match(await page.locator(".project-row").innerText(), /工作台1/);
  await click("已取消");
  assert.match(await page.locator(".project-row").innerText(), /工作台2/);
  await page.getByRole("searchbox", { name: "搜索项目" }).fill("工作台4");
  await page.getByText("匹配 0 / 5 个项目").waitFor();
  await click("清空筛选");
  assert.equal(await page.locator(".project-row").count(), 5);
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

  await page.addInitScript(() => {
    Object.defineProperty(window, "sessionStorage", { get() { throw new Error("disabled"); } });
  });
  await page.goto(base + "?blocked=1");
  await click(/新建项目/);
  await click("班费收支管理");
  await page.getByText(/无法暂存草稿/).waitFor();
  await click("创建项目");
  await page.waitForURL(url => url.hash === "#/projects/new");
  assert.equal(requests.length, 3);
  assert.deepEqual(errors, []);
});

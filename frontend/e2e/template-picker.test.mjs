import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { browserType } from "./browser.mjs";

test("search from an existing directory cannot submit or overwrite the current draft", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)), envFile: false,
    server: { host: "127.0.0.1", port: 0, watch: null, hmr: false },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 320, height: 740 }, colorScheme: "dark" });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/api/**", route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const send = json => route.fulfill({ json });
    if (path === "/api/system/status") return send({ llm: { configured: true } });
    if (path === "/api/projects/search") return send({
      items: [{ id: "existing", name: "已有项目", requirement: "上次的需求", status: "completed",
        completed_tasks: 7, task_count: 7, updated_at: "2026-12-20T08:10:00Z" }],
      page: 1, total: 1, matched: 1, active: 0, failed: 0, completed: 1,
    });
    if (path === "/api/skills") return send([{ name: "review", title: "审查", description: "验收" }]);
    errors.push(request.method() + " " + path);
    return route.abort();
  });
  const button = name => page.getByRole("button", { name, exact: true });
  const search = page.getByRole("searchbox", { name: "搜索模板" });
  const preview = page.getByRole("region", { name: "模板预览" });
  const matches = page.getByRole("group", { name: "选择预览模板" }).getByRole("button");
  const name = page.locator("#project-name"), text = page.locator("#project-requirement");
  const stored = () => page.evaluate(() => sessionStorage.getItem("madp:project-draft:v1"));
  const focused = field => field.evaluate(el => el === document.activeElement);
  const evidence = process.env.MADP_E2E_EVIDENCE_DIR;
  if (evidence) await mkdir(evidence, { recursive: true });

  await page.goto("http://127.0.0.1:" + vite.httpServer.address().port);
  await page.getByText("已有项目", { exact: true }).first().waitFor();
  await button("新建项目").click();
  await button("城际联程").click();
  await button("撤销套用").click();
  assert.equal(await name.inputValue(), "");
  assert.equal(await text.inputValue(), "");
  assert.equal(await stored(), null);
  await name.fill("我自己的项目");
  await text.fill("保留手写的验收流程");
  await page.locator("#skill-review").uncheck();
  const draft = await stored();
  assert.equal(await search.count(), 0);
  await button("预览模板").press("Enter");
  await search.fill("没有这个模板");
  await search.press("Enter");
  assert.match(await preview.innerText(), /没有匹配/);
  assert.equal(await matches.count(), 0);
  assert.equal(await button("使用此模板").count(), 0);
  assert(await focused(search));
  await search.press("Escape");
  assert.equal(await search.inputValue(), "");
  assert.equal(await matches.count(), 10);
  await search.fill(" 退程   /API/TRAINS ");
  assert.equal(await matches.count(), 1);
  for (const key of ["Enter", "Escape"]) {
    await search.dispatchEvent("keydown", { key, isComposing: true, bubbles: true });
    await search.dispatchEvent("keydown", { key, keyCode: 229, bubbles: true });
    assert(await focused(search));
    assert.equal(await matches.count(), 1);
  }
  await search.press("Enter");
  assert(await focused(preview.getByRole("heading", { name: "经纬 · 城际联程" })));
  assert.equal(await button("城际联程").getAttribute("aria-pressed"), "true");
  for (const width of [320, 390, 768, 1000, 1001, 1440]) {
    await page.setViewportSize({ width, height: 800 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
      [...document.querySelectorAll(".template-picker, .picker-search, .gallery-search, .preset-row, #template-preview")]
        .every(n => n.scrollWidth <= n.clientWidth + 1)), "preview fits " + width);
    if (evidence && [320, 1440].includes(width)) {
      await page.locator(".template-picker").screenshot({ path: join(evidence, "picker-" + width + ".png") });
    }
  }
  await button("清空模板搜索").click();
  assert(await focused(search));
  await search.fill("改签");
  assert((await matches.count()) >= 2);
  await button("演出票务").click();
  await search.press("Enter");
  assert.equal(await button("城际联程").getAttribute("aria-pressed"), "true");
  await search.press("Escape");
  await search.press("Escape");
  assert(await preview.isHidden());
  assert(await focused(button("预览模板")));
  assert.equal(await stored(), draft);
  await button("预览模板").click();
  await search.fill("押金 领用");
  page.once("dialog", dialog => dialog.accept());
  await button("使用此模板").click();
  assert(await button("撤销套用").isVisible());
  await name.fill("改过名称");
  assert.equal(await button("撤销套用").count(), 0);
  page.once("dialog", dialog => dialog.accept());
  await button("城际联程").click();
  assert(await button("撤销套用").isVisible());
  await text.fill("我手动写的补充内容");
  assert.equal(await button("撤销套用").count(), 0);
  page.once("dialog", dialog => dialog.accept());
  await button("多仓调拨").click();
  assert(await button("撤销套用").isVisible());
  await page.reload();
  await page.locator("#skill-review").waitFor();
  assert.equal(await name.inputValue(), "多仓调拨");
  assert.equal(await button("撤销套用").count(), 0);
  assert.equal(await page.locator("#skill-review").isChecked(), false);
  assert.deepEqual(errors, []);
});

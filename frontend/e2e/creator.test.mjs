import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { createServer } from "vite";

test("booking preset and local requirement checks preserve an editable draft", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)), envFile: false,
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 1280, height: 920 } });
  page.setDefaultTimeout(5000);
  const errors = [];
  const submissions = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/api/**", route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/system/status") return route.fulfill({ json: { llm: { configured: true, model: "fixture" } } });
    if (path === "/api/projects/search") return route.fulfill({
      json: { items: [], page: 1, total: 0, matched: 0, active: 0, failed: 0, completed: 0 },
    });
    if (path === "/api/skills") return route.fulfill({
      json: [{ name: "review", title: "代码审查", description: "检查并发和边界情况" }],
    });
    if (path === "/api/projects" && request.method() === "POST") {
      submissions.push(request.postDataJSON());
      return route.fulfill({ status: 409, json: { detail: "请重试创建" } });
    }
    return route.abort();
  });
  const button = name => page.getByRole("button", { name, exact: typeof name === "string" });
  const form = page.getByRole("form", { name: "新建项目" });
  const requirement = form.getByLabel("软件需求", { exact: true });
  const selection = () => requirement.evaluate(input => input.value.slice(input.selectionStart, input.selectionEnd));
  const fits = () => page.evaluate(() =>
    document.documentElement.scrollWidth <= innerWidth &&
    [...document.querySelectorAll(".create-form, .template-grid, .preset-row")].every(el => el.scrollWidth <= el.clientWidth + 1));
  const evidence = process.env.MADP_E2E_EVIDENCE_DIR;
  if (evidence) await mkdir(evidence, { recursive: true });

  await page.goto("http://127.0.0.1:" + vite.httpServer.address().port);
  await button(/活动预约与候补/).waitFor();
  if (evidence) await page.screenshot({ path: join(evidence, "templates.png"), fullPage: true });
  for (const width of [1440, 768, 360]) {
    await page.setViewportSize({ width, height: 800 });
    assert(await fits());
  }
  await button(/活动预约与候补/).click();
  const preset = await requirement.inputValue();
  assert.match(preset, /SQLite/);
  assert.match(preset, /候补.*递补/);
  assert.match(preset, /并发/);
  assert.equal(await form.locator('[aria-current="true"]').innerText(), "活动预约与候补");
  await page.locator("#skill-review").waitFor();
  await page.getByLabel("外观").selectOption("dark");
  assert(await fits());
  if (evidence) await form.screenshot({ path: join(evidence, "creator-mobile.png") });
  await page.setViewportSize({ width: 1280, height: 920 });
  await page.getByLabel("外观").selectOption("light");
  if (evidence) await form.screenshot({ path: join(evidence, "creator.png") });

  // A match locates the exact word in the original text. It never rewrites a negation.
  const original = "🎟 本次不需要手机端。\n" + "请保留已有内容。\n".repeat(32);
  await requirement.fill(original);
  await requirement.evaluate(input => { input.scrollTop = input.scrollHeight; });
  await button(/定位手机适配/).press("Enter");
  await page.waitForFunction(() => document.activeElement.id === "project-requirement");
  assert.equal(await selection(), "手机");
  assert.equal(await requirement.evaluate(input => input.scrollTop), 0);
  assert.equal(await requirement.inputValue(), original);

  // Add an optional sentence, edit it in place, then switch templates without losing changes.
  await page.setViewportSize({ width: 390, height: 844 });
  await button(/补充验收测试/).click();
  await page.waitForFunction(() => document.activeElement.id === "project-requirement");
  const suggested = await selection();
  assert.match(suggested, /自动化测试/);
  assert(await requirement.evaluate(input => input.scrollTop + input.clientHeight >= input.scrollHeight - 12));
  assert.equal(await requirement.inputValue(), original + suggested);
  const updated = original + "验收时要模拟十个人同时抢位。";
  await page.keyboard.insertText(updated.slice(original.length));
  await button(/定位验收测试/).click();
  await page.waitForFunction(() => document.activeElement.id === "project-requirement");
  assert.equal(await selection(), "验收");
  assert.equal(await requirement.inputValue(), updated);
  assert(await fits());
  await button("收起").click();
  assert(await button("继续编辑草稿").evaluate(el => el === document.activeElement));
  page.once("dialog", dialog => dialog.dismiss());
  await button(/活动预约与候补/).click();
  await button("继续编辑草稿").click();
  assert.equal(await requirement.inputValue(), updated);
  await page.reload();
  assert.equal(await requirement.inputValue(), updated);
  assert.equal(submissions.length, 0);

  await button("创建项目").click();
  await form.getByRole("alert").filter({ hasText: "请重试创建" }).waitFor();
  assert.equal(submissions.length, 1);
  assert.equal(submissions[0].requirement, updated);
  assert.equal(await requirement.inputValue(), updated);
  assert.deepEqual(errors, []);
});

import assert from "node:assert/strict";
import { mkdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";
import { browserType } from "./browser.mjs";
import { workbenchOrigin } from "./workbench.mjs";

async function openCreator(t) {
  const appOrigin = await workbenchOrigin(t);
  const browser = await browserType.launch();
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
  const fits = () => page.evaluate(() =>
    document.documentElement.scrollWidth <= innerWidth &&
    [...document.querySelectorAll(".create-form, .template-grid, .preset-row, #template-preview")].every(el => el.scrollWidth <= el.clientWidth + 1));
  const evidence = process.env.MADP_E2E_EVIDENCE_DIR;
  if (evidence) await mkdir(evidence, { recursive: true });

  await page.goto(appOrigin);
  await button(/活动预约与候补/).waitFor();
  return { page, button, errors, submissions, form, requirement, fits, evidence };
}

test("an uncertain submission can be retried with its original skills or explicitly started over", { timeout: 30000 }, async t => {
  const { page, button, errors, submissions, form, requirement, fits } = await openCreator(t);
  await button("新建项目").click();
  await page.locator("#project-name").fill("技能变动");
  await requirement.fill("保留我的需求");
  const keys = [];
  await page.route("**/api/projects", route => {
    keys.push(route.request().headers()["idempotency-key"]);
    return route.fallback();
  });
  await button("创建项目").click();
  await form.getByRole("alert").waitFor();
  await page.route("**/api/skills", route => route.fulfill({ status: 503, json: {} }));
  await page.setViewportSize({ width: 320, height: 700 });
  await page.reload();
  await form.getByText(/重试将沿用上次提交的 1 项技能/).waitFor();
  assert(await fits());
  await button("创建项目").click();
  await form.getByRole("alert").waitFor();
  assert.equal(keys[0], keys[1]);
  assert.deepEqual(submissions[1].config.skill_ids, ["review"]);
  const restart = button("改为新提交");
  page.once("dialog", dialog => dialog.dismiss());
  await restart.click();
  await restart.waitFor();
  page.once("dialog", dialog => dialog.accept());
  await restart.click();
  await form.getByText(/直接创建将不启用技能/).waitFor();
  assert.equal(await form.getByRole("alert").count(), 0);
  assert.equal(await requirement.inputValue(), "保留我的需求");
  await button("创建项目").click();
  await form.getByRole("alert").waitFor();
  assert.notEqual(keys[1], keys[2]);
  assert.equal(submissions[2].config, undefined);
  assert.deepEqual(errors, []);
});

test("production fulfillment template previews the complete contract without submitting or losing edits", { timeout: 30000 }, async t => {
  const { page, button, errors, submissions, requirement, fits, evidence } = await openCreator(t);
  const spec = JSON.parse(await readFile(new URL("../src/templates/fulfillment.json", import.meta.url), "utf8"));
  const name = page.locator("#project-name");
  for (const width of [320, 390, 768, 850, 1160, 1440]) {
    await page.setViewportSize({ width, height: 840 });
    assert(await fits(), "templates fit " + width);
  }
  await button("新建项目").click();
  await button("预览模板").click();
  await button(spec.label).click();
  const preview = page.getByRole("region", { name: "需求全文" });
  assert.deepEqual(await preview.locator("p").allTextContents(), spec.requirement);
  assert.equal(await requirement.inputValue(), "");
  for (const width of [1440, 1024, 768, 390, 320]) {
    await page.setViewportSize({ width, height: 800 });
    assert(await fits(), "preview fits " + width);
    assert(await preview.evaluate(el => el.scrollWidth <= el.clientWidth && el.scrollHeight > el.clientHeight));
  }
  await preview.focus();
  await page.keyboard.press("End");
  await page.waitForFunction(() => document.querySelector(".template-body").scrollTop > 0);
  if (evidence) await page.screenshot({ path: join(evidence, "fulfillment-preview.png"), fullPage: true });
  await button("使用此模板").click();
  assert.equal(await name.inputValue(), spec.name);
  assert.equal(await requirement.inputValue(), spec.requirement.join("\n"));
  assert(await fits());
  await page.locator("#skill-review").uncheck();
  await requirement.fill("新增一项验收\n" + spec.requirement.join("\n"));
  await page.reload();
  await page.locator("#skill-review").waitFor();
  assert.match(await requirement.inputValue(), /^新增一项验收/);
  assert.equal(submissions.length, 0);
  assert.deepEqual(errors, []);
});

test("booking preset and local requirement checks preserve an editable draft", { timeout: 30000 }, async t => {
  const { page, button, errors, submissions, form, requirement, fits, evidence } = await openCreator(t);
  const selection = () => requirement.evaluate(input => input.value.slice(input.selectionStart, input.selectionEnd));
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

  // The keyword is in the middle of one long wrapped line. Counting newlines
  // or always jumping to the start/end would leave the match invisible.
  await page.setViewportSize({ width: 390, height: 844 });
  const side = "按单号显示库存变化，".repeat(45);
  await requirement.fill(side + "手机" + side);
  await requirement.evaluate(input => { input.scrollTop = 0; });
  await button(/定位手机适配/).press("Enter");
  await page.waitForFunction(() => document.activeElement.id === "project-requirement");
  assert.equal(await selection(), "手机");
  assert(await requirement.evaluate(input => {
    const center = (input.scrollTop + input.clientHeight / 2) / input.scrollHeight;
    return center > 0.35 && center < 0.65;
  }));
  await requirement.fill(original);

  // Add an optional sentence, edit it in place, then switch templates without losing changes.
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

test("transfer template can be previewed by keyboard without replacing a mobile draft", { timeout: 30000 }, async t => {
  const { page, button, errors, submissions, form, requirement, fits, evidence } = await openCreator(t);
  const name = form.getByLabel("项目名称", { exact: true });
  const preview = form.getByRole("region", { name: "模板预览" });
  const stored = () => page.evaluate(() => sessionStorage.getItem("madp:project-draft:v1"));
  await page.setViewportSize({ width: 320, height: 670 });
  const theme = page.getByRole("combobox", { name: "外观" });
  await theme.selectOption("dark");
  await page.waitForFunction(() => document.documentElement.dataset.theme === "dark");
  assert(await fits());
  await theme.selectOption("light");
  assert(await fits());
  await button(/多仓调拨/).press("Enter");
  const transfer = await requirement.inputValue();
  assert.equal(await name.inputValue(), "多仓调拨");
  for (const rule of ["SKU", "预留", "收货", "撤销", "分别使用唯一业务单号", "幂等", "正整数", "SQLite", "并发超卖", "重启恢复"]) {
    assert(transfer.includes(rule), rule);
  }
  assert(await fits());
  await name.fill("我的仓库");
  await requirement.fill("周末暂停调拨");
  await page.locator("#skill-review").uncheck();
  const draft = await stored();
  assert.deepEqual(JSON.parse(draft).skillIds, []);
  await button("预览模板").press("Enter");
  assert(await form.locator(".preset-chip").evaluateAll(chips => chips.every(chip => chip.getBoundingClientRect().height >= 44)));
  await button("库存台账").press("Enter");
  assert.match(await preview.innerText(), /补货提醒/);
  await button("多仓调拨").press("Space");
  assert.equal(await button("多仓调拨").getAttribute("aria-pressed"), "true");
  assert.deepEqual(await preview.locator("p").allTextContents(), transfer.split("\n"));
  assert.equal(await stored(), draft);
  assert(await fits());
  if (evidence) await form.screenshot({ path: join(evidence, "transfer-preview-mobile.png") });
  await button("收起").click();
  await button("继续编辑草稿").click();
  assert(await preview.isHidden());
  assert.equal(await stored(), draft);
  await button("预览模板").press("Enter");
  await page.keyboard.press("Escape");
  assert(await preview.isHidden());
  assert(await button("预览模板").evaluate(el => el === document.activeElement));
  await button("预览模板").press("Enter");
  assert.equal(await button("多仓调拨").getAttribute("aria-pressed"), "true");
  page.once("dialog", dialog => dialog.dismiss());
  await button("使用此模板").press("Enter");
  assert(await preview.isVisible());
  assert.equal(await stored(), draft);
  assert.equal(await name.inputValue(), "我的仓库");
  assert.equal(await requirement.inputValue(), "周末暂停调拨");
  page.once("dialog", dialog => dialog.accept());
  await button("使用此模板").press("Enter");
  await page.waitForFunction(() => document.activeElement.id === "project-requirement");
  assert(await preview.isHidden());
  assert.equal(await requirement.inputValue(), transfer);
  assert.equal(await requirement.evaluate(field => field.scrollTop), 0);
  assert.equal(await button("多仓调拨").getAttribute("aria-current"), "true");
  await page.reload();
  await page.locator("#skill-review").waitFor();
  assert.equal(await page.locator("#skill-review").isChecked(), false);
  assert.equal(await requirement.inputValue(), transfer);
  assert.equal(submissions.length, 0);
  await button("创建项目").click();
  await form.getByRole("alert").waitFor();
  assert.deepEqual(submissions, [{ name: "多仓调拨", requirement: transfer }]);
  assert.deepEqual(errors, []);
});

test("locating an endpoint immediately after applying a template keeps the new selection", async t => {
  const { page, button, requirement } = await openCreator(t);
  await page.setViewportSize({ width: 320, height: 800 });
  await button("新建项目").click();
  await button("预览模板").click();
  await button("设备租赁").click();
  const target = "POST /api/rentals/{ref}/pickup";
  // Send both actions before the next paint, with a React commit in between.
  await button("使用此模板").evaluate(async (apply, target) => {
    apply.click();
    await Promise.resolve();
    document.querySelector('[aria-label="定位 ' + target + '"]').click();
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  }, target);
  assert.equal(await requirement.evaluate(node => node.value.slice(node.selectionStart, node.selectionEnd)), target);
});

test("rental preview and live API index navigate the original editable brief without sending it", { timeout: 30000 }, async t => {
  const { page, button, errors, submissions, requirement, fits, evidence } = await openCreator(t);
  const spec = JSON.parse(await readFile(new URL("../src/templates/rental.json", import.meta.url), "utf8"));
  const original = spec.requirement.join("\n");
  const links = page.getByRole("group", { name: "需求中的接口" });
  const selection = () => requirement.evaluate(node => node.value.slice(node.selectionStart, node.selectionEnd));
  const widths = [1440, 1140, 1024, 1001, 950, 768, 681, 611, 390, 320];
  for (const width of widths) {
    await page.setViewportSize({ width, height: 870 });
    assert(await fits(), "template gallery at " + width);
    if (evidence && (width === 1440 || width === 390))
      await page.screenshot({ path: join(evidence, "rental-gallery-" + width + ".png"), fullPage: true, animations: "disabled" });
  }
  await button("新建项目").click();
  await button("预览模板").press("Enter");
  await button(spec.label).click();
  const preview = page.getByRole("region", { name: "需求全文" });
  assert.deepEqual(await preview.locator("p").allTextContents(), spec.requirement);
  assert.equal(await requirement.inputValue(), "");
  await button("使用此模板").press("Enter");
  assert.equal(await page.locator("#project-name").inputValue(), spec.name);
  assert.equal(await requirement.inputValue(), original);
  assert.equal(await links.getByRole("button").count(), 6);
  for (const width of widths) {
    await page.setViewportSize({ width, height: 900 });
    assert(await fits(), "rental brief at " + width);
    await button("定位 POST /api/rentals/{ref}/pickup").press("Enter");
    await page.waitForFunction(() => document.activeElement.id === "project-requirement");
    assert.equal(await selection(), "POST /api/rentals/{ref}/pickup");
    assert.equal(await requirement.inputValue(), original);
    assert(await links.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
    if (evidence && (width === 1440 || width === 390)) {
      await page.evaluate(() => window.scrollTo(0,0));
      await page.screenshot({ path: join(evidence, "rental-brief-" + width + ".png"), fullPage: true, animations: "disabled" });
    }
  }
  await requirement.fill("📷 备注\nget    /api/desk?field=private\nGET /api/desk\nPOST /api/desk\nGET https://offsite.invalid/path");
  if (!await links.isVisible()) await page.locator(".guide-index summary").click();
  assert.equal(await links.getByRole("button").count(), 2);
  assert.doesNotMatch(await links.innerText(), /private|offsite/);
  await button("定位 GET /api/desk").click();
  await page.waitForFunction(() => document.activeElement.id === "project-requirement");
  assert.equal(await selection(), "get    /api/desk");
  assert.equal(submissions.length, 0);
  assert.deepEqual(errors, []);
});

test("template walkthroughs explain balances without changing the draft or starting work", { timeout: 30000 }, async t => {
  const { page, button, requirement, errors, submissions, fits, evidence } = await openCreator(t);
  const demo = page.getByRole("region", { name: "流程演练" });
  const item = label => demo.getByRole("button", { name: label, exact: true });
  await button("新建项目").click();
  await requirement.fill("自己的草稿");
  await button("预览模板").press("Enter");
  for (const [preset, cases] of [
    ["演出票务", [["锁座", 0, 0, 0], ["收款", 4000, 0, 4000], ["退差价", 4000, 1000, 3000],
      ["补差价", 6000, 1000, 5000], ["退票", 6000, 3000, 3000], ["核销", 6000, 3000, 3000]]],
    ["设备租赁", [["预订", 4500, 0, 0], ["领用", 4500, 7000, 0], ["归还", 4500, 2000, 4750], ["结清", 4500, 0, 6750]]],
    ["订单履约", [["入库", 10, 4, 0], ["预留", 4, 1, 9], ["发货", 4, 1, 0], ["退货", 6, 1, 0]]],
  ]) {
    await button(preset).press("Enter");
    assert.equal(await item(cases[0][0]).getAttribute("aria-pressed"), "true");
    for (const [label, ...values] of cases) {
      await item(label).press("Space");
      assert.deepEqual((await demo.locator("dd").allTextContents()).map(Number), values);
      assert.equal(await demo.locator('[aria-pressed="true"]').count(), 1);
      assert.equal(await item(label).getAttribute("aria-pressed"), "true");
    }
    for (const width of [320, 390, 411, 768, 941, 1024, 1440]) {
      await page.setViewportSize({ width, height: 860 });
      assert(await fits(), preset + " at " + width);
      assert(await demo.evaluate(el => [el, ...el.querySelectorAll("button, dl")].every(n => n.scrollWidth <= n.clientWidth + 1)));
    }
  }
  await button("演出票务").press("Enter");
  assert.equal(await item("锁座").getAttribute("aria-pressed"), "true");
  await item("退差价").click();
  if (evidence) await page.locator("#template-preview").screenshot({ path: join(evidence, "scenario-preview.png") });
  await button("多仓调拨").click();
  assert.equal(await demo.count(), 0);
  await button("演出票务").click();
  await item("核销").press("Escape");
  assert.equal(await demo.count(), 0);
  assert(await button("预览模板").evaluate(el => el === document.activeElement));
  assert.equal(await requirement.inputValue(), "自己的草稿");
  assert.deepEqual({ submissions, errors }, { submissions: [], errors: [] });
});

test("a filtered gallery opens a read-only rehearsal and undo restores the draft", { timeout: 30000 }, async t => {
  const { page, button, requirement, errors, submissions, fits, evidence } = await openCreator(t);
  const gallery = page.getByRole("region", { name: "从模板开始" });
  const search = gallery.getByRole("searchbox", { name: "搜索模板" });
  const entries = gallery.getByRole("article");
  const name = page.locator("#project-name");
  const preview = page.getByRole("region", { name: "模板预览" });
  assert.equal(await entries.count(), 11);
  for (const width of [320, 355, 390, 600, 780, 781, 940, 1001, 1152, 1440]) {
    await page.setViewportSize({ width, height: 860 });
    assert(await fits(), "gallery at " + width);
    assert(await gallery.evaluate(el => [...el.querySelectorAll("article,button,ol")].every(
      node => node.scrollWidth <= node.clientWidth + 1)), "card at " + width);
    if (evidence && [320, 781, 1440].includes(width)) {
      await page.screenshot({ path: join(evidence, "gallery-" + width + ".png"), fullPage: true });
    }
  }
  await search.fill("退程 /API/TRAINS");
  assert.equal(await entries.count(), 1);
  await search.press("Enter");
  await preview.getByRole("heading", { name: "经纬 · 城际联程" }).waitFor();
  assert.equal(await requirement.inputValue(), "");
  assert.equal(await name.inputValue(), "");
  await preview.getByRole("button", { name: "退程" }).click();
  assert.deepEqual(await preview.locator("dd").allTextContents(), ["3700", "2100", "1600"]);
  await page.keyboard.press("Escape");
  await name.fill("周末计划");
  await requirement.fill("保留这里的手写需求");
  await page.locator("#skill-review").uncheck();
  await button("收起").click();
  await search.fill("还不存在的业务");
  assert.equal(await entries.count(), 0);
  await search.press("Enter");
  assert(!await preview.isVisible());
  await button("清空模板搜索").click();
  assert(await search.evaluate(n => n === document.activeElement));
  await search.fill("押金");
  await search.press("Escape");
  assert.equal(await entries.count(), 11);
  await button("先演练 · 经纬").click();
  assert.equal(await requirement.inputValue(), "保留这里的手写需求");
  page.once("dialog", dialog => dialog.accept());
  await button("使用此模板").click();
  assert.equal(await name.inputValue(), "经纬 · 城际联程");
  await button("撤销套用").click();
  assert.equal(await name.inputValue(), "周末计划");
  assert.equal(await requirement.inputValue(), "保留这里的手写需求");
  assert.equal(await page.locator("#skill-review").isChecked(), false);
  assert.deepEqual({ errors, submissions }, { errors: [], submissions: [] });
});

test("cold-chain walkthrough accounts for losses, releases cargo and returns to the exact search", { timeout: 35000 }, async t => {
  const { page, button, errors, requirement, submissions, fits, evidence } = await openCreator(t);
  const spec = JSON.parse(await readFile(new URL("../src/templates/dispatch.json", import.meta.url), "utf8"));
  const gallery = page.getByRole("region", { name: "从模板开始" });
  const search = gallery.getByRole("searchbox", { name: "搜索模板" });
  const preview = page.getByRole("region", { name: "流程演练" });
  const step = title => preview.getByRole("button", { name: title, exact: true });
  const amounts = async (...values) => assert.deepEqual(await preview.locator("dd").allTextContents(), values.map(String));
  const loss = kind => preview.getByRole("combobox", { name: kind });
  await search.fill("货损 /api/trucks");
  assert.equal(await gallery.getByRole("article").count(), 1);
  await search.press("Enter");
  await preview.waitFor();
  assert.equal(await requirement.inputValue(), "");
  await amounts(0, 0, 0);
  await step("收款").click();
  await amounts(3360, 0, 3360);
  await step("改派").click();
  await amounts(3640, 840, 2800);
  await step("首段收货").click();
  await amounts(3640, 1740, 1900);
  const legs = preview.getByRole("list", { name: "各段运费" });
  assert.deepEqual(await legs.locator("strong").allTextContents(), ["A · 700 分", "C · 640 分", "B · 560 分"]);
  await step("二段收货").click();
  await amounts(3640, 2020, 1620);
  await step("签收").click();
  await preview.getByText(/送达普货 2 箱、冷货 0 箱/).waitFor();
  for (const width of [1280, 960, 781, 680, 390, 320]) {
    await page.setViewportSize({ width, height: 850 });
    assert(await fits(), "dispatch at " + width);
    assert(await preview.evaluate(el => [...el.querySelectorAll("button,select,li,fieldset")].every(node =>
      node.scrollWidth <= node.clientWidth + 1 && node.getBoundingClientRect().right <= innerWidth)));
    if (width <= 680) assert((await loss("普货").boundingBox()).height >= 44);
    if (evidence && [1280, 390, 320].includes(width)) {
      await page.locator("#template-preview").screenshot({ path: join(evidence, "dispatch-preview-" + width + ".png"), animations: "disabled" });
    }
  }
  await loss("普货").selectOption("3");
  await step("二段收货").click();
  await amounts(3640, 2620, 1020);
  assert(await step("签收").isDisabled());
  await loss("冷货").selectOption("2");
  await amounts(3640, 2940, 700);
  assert.equal(await legs.getByText("已释放").count(), 2);
  assert(await step("二段收货").isDisabled());
  assert.equal(await step("首段收货").getAttribute("aria-pressed"), "true");
  await loss("普货").selectOption("0");
  await loss("冷货").selectOption("0");
  await amounts(3640, 840, 2800);
  assert(await step("签收").isEnabled());
  await step("重置").click();
  await amounts(0, 0, 0);
  assert.equal(await loss("普货").inputValue(), "1");
  await button(/返回模板库/).click();
  await gallery.waitFor();
  assert.equal(await search.inputValue(), "货损 /api/trucks");
  assert(await search.evaluate(el => el === document.activeElement));
  await button("先演练 · 潮汐").click();
  await button("使用此模板").click();
  assert.equal(await requirement.inputValue(), spec.requirement.join("\n"));
  assert.equal(await page.locator("#project-name").inputValue(), spec.name);
  await button("收起表单").click();
  await button("先演练 · 潮汐").click();
  await button(/返回模板库/).click();
  await button("继续编辑草稿").click();
  assert.equal(await requirement.inputValue(), spec.requirement.join("\n"));
  assert.deepEqual({ errors, submissions }, { errors: [], submissions: [] });
});

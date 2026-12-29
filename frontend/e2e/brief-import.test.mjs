import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { browserType } from "./browser.mjs";

const source = {
  id: "source", name: "器材排期", status: "completed", updated_at: "2026-12-22T00:00:00Z",
  requirement: "预订两部相机。\n" + "同一台设备不可同时领用。".repeat(40) + "\n最后一段 · SOURCE_ONLY",
  task_count: 7, completed_tasks: 7,
};
const skills = ["schedule", "review"].map(name => ({ name, title: name, description: name }));
const draftKey = "madp:project-draft:v1";

async function workbench(t, project = source) {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)), envFile: false,
    cacheDir: "node_modules/.vite-brief-import-" + browserType.name(),
    server: { host: "127.0.0.1", port: 0, watch: null, hmr: false },
  });
  t.after(() => vite.close());
  await vite.listen();
  const base = "http://127.0.0.1:" + vite.httpServer.address().port + "/";
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 320, height: 740 }, colorScheme: "dark" });
  page.setDefaultTimeout(5000);
  const errors = [], sent = [], creates = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.routeWebSocket(/\/ws\/projects\//, () => {});
  await page.route("**/*", route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (!request.url().startsWith(base)) {
      errors.push("Unexpected external request");
      return route.abort();
    }
    if (!path.startsWith("/api/")) return route.continue();
    sent.push(request.url() + " " + (request.postData() || ""));
    const send = json => route.fulfill({ json });
    if (path === "/api/projects/search") return send({
      page: 1, total: 1, matched: 1, active: 0, failed: 0, completed: 1,
      items: [{ ...source, requirement: source.requirement.slice(0, 160) }],
    });
    if (path === "/api/projects" && request.method() === "POST") {
      creates.push(request.postDataJSON());
      return route.fulfill({ status: 409, json: { detail: "模拟创建失败" } });
    }
    if (request.method() !== "GET") errors.push(request.method() + " " + path);
    if (path === "/api/projects/source") return send({
      ...project, tasks: [], workspace_path: "/workspace/source",
      config: { skill_ids: ["schedule"], forked_from: { project_id: "prior", commit: "a".repeat(40) } },
    });
    if (path === "/api/skills") return send(skills);
    if (path.endsWith("/metrics")) return send({ total_runs: 7 });
    if (path.endsWith("/artifacts")) return send({ files: [] });
    if (path.endsWith("/preview/status")) return send({ running: false });
    if (path.endsWith("/runs")) return send({ total: 0, items: [] });
    return route.fulfill({ status: 404, json: {} });
  });
  const button = name => page.getByRole("button", { name, exact: true });
  const card = page.getByRole("article", { name: source.name }).getByRole("button");
  const preview = page.getByRole("region", { name: "需求导入预览" });
  const name = page.locator("#project-name"), req = page.locator("#project-requirement");
  const stored = () => page.evaluate(key => JSON.parse(sessionStorage.getItem(key)), draftKey);
  const fits = () => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
    [...document.querySelectorAll(".brief-import, .brief-import pre, .create-form")].every(el =>
      el.scrollWidth <= el.clientWidth + 1));
  async function shot(file) {
    const dir = process.env.MADP_E2E_EVIDENCE_DIR;
    if (!dir) return;
    await mkdir(dir, { recursive: true });
    await page.screenshot({ path: join(dir, file + ".png") });
  }
  async function file(filename, contents) {
    const chooser = page.waitForEvent("filechooser");
    await button("导入文档").click();
    await (await chooser).setFiles({ name: filename, mimeType: "text/plain", buffer: Buffer.from(contents) });
  }
  async function reuse() {
    await card.click();
    await button("复用需求").press("Enter");
    await preview.waitFor();
    assert.equal(await preview.locator("pre").textContent(), project.requirement);
    assert.equal(page.url(), base + "#/");
  }
  t.after(() => assert.deepEqual(errors, []));
  await page.goto(base);
  await card.waitFor();
  return { page, button, name, req, preview, stored, file, card, reuse, fits, shot, creates, sent };
}

test("Windows briefs and old drafts select the intended characters after reuse", async t => {
  const requirement = "器材📷\r\n归还\r预留\r\n手机\r\nGET /api/desk\r\n后文说明";
  const { page, button, req, stored, reuse } = await workbench(t, { ...source, requirement });
  const selection = () => req.evaluate(el => el.value.slice(el.selectionStart, el.selectionEnd));
  async function check() {
    await page.locator(".guide-index summary").click();
    await button("定位 GET /api/desk").click();
    assert.equal(await selection(), "GET /api/desk");
    await button("定位手机适配").click();
    await page.waitForFunction(() => document.activeElement.id === "project-requirement");
    assert.equal(await selection(), "手机");
    assert.equal((await stored()).requirement, requirement.replace(/\r\n?/g, "\n"));
  }
  await reuse();
  await button("填入需求").click();
  await check();
  await page.evaluate(([key, draft]) => sessionStorage.setItem(key, JSON.stringify(draft)),
    [draftKey, { ...await stored(), requirement }]);
  await page.reload();
  await check();
});

test("reusing a project previews the full saved brief while preserving the receiving draft and skills",
  { timeout: 30000 }, async t => {
    const { page, button, name, req, preview, stored, reuse, fits, shot, creates, sent } = await workbench(t);
    await button("新建项目").click();
    const draft = { name: "新方案", requirement: "支持手机。\n", skillIds: ["review"] };
    await name.fill(draft.name);
    await req.fill(draft.requirement);
    await page.locator("#skill-schedule").uncheck();
    assert.deepEqual(await stored(), draft);
    await reuse();
    await page.locator("#skill-review").waitFor();
    assert(await preview.evaluate(el => el === document.activeElement && el.getBoundingClientRect().top >= 0
      && el.getBoundingClientRect().top < innerHeight));
    assert(await fits());
    assert(await button("创建项目").isDisabled());
    await name.press("Enter");
    assert.deepEqual(await stored(), draft);
    assert(!await page.evaluate(() => JSON.stringify([localStorage, sessionStorage, history.state]).includes("SOURCE_ONLY")));
    assert(!sent.some(line => line.includes("SOURCE_ONLY")));
    await shot("brief-reuse-mobile");
    page.once("dialog", dialog => dialog.accept());
    await button("城际联程").click();
    assert.equal(await preview.count(), 0);
    await button("撤销套用").click();
    await preview.waitFor();
    assert.deepEqual(await stored(), draft);
    assert(await button("创建项目").isDisabled());
    assert(!await page.evaluate(() => JSON.stringify([localStorage, sessionStorage, history.state]).includes("SOURCE_ONLY")));
    assert(!sent.some(line => line.includes("SOURCE_ONLY")));
    await button("追加到末尾").click();
    await page.waitForFunction(() => document.activeElement.id === "project-requirement");
    assert.equal(await req.inputValue(), draft.requirement + source.requirement);
    assert.equal(await req.evaluate(node => node.selectionStart), draft.requirement.length);
    await button("撤销导入").click();
    assert.deepEqual(await stored(), draft);
    await reuse();
    await button("替换当前需求").click();
    assert.equal(await name.inputValue(), draft.name);
    assert.equal(await req.inputValue(), source.requirement);
    assert.deepEqual(creates, []);
    await button("创建项目").click();
    await page.getByText(/模拟创建失败/).waitFor();
    assert.deepEqual(creates, [{ name: draft.name, requirement: source.requirement, config: { skill_ids: ["review"] } }]);
    await page.reload();
    await page.locator("#skill-review").waitFor();
    assert(await preview.isHidden());
    assert.equal(await req.inputValue(), source.requirement);
    assert(!await page.locator("#skill-schedule").isChecked());
    assert(await page.locator("#skill-review").isChecked());
  });

test("local document preview decodes UTF-8 and normalizes lines, rejects invalid input and permits reselection",
  { timeout: 30000 }, async t => {
    const { page, button, name, req, preview, stored, file, fits, shot, creates, sent } = await workbench(t);
    await button("新建项目").click();
    const normalized = "# 📷 履约\n测试 FILE_ONLY\n<img src=x>\n" + "A".repeat(500);
    const utf8 = "\uFEFF" + normalized.replace("\n", "\r\n").replace("ONLY\n", "ONLY\r");
    for (const [filename, data, issue] of [
      ["说明.pdf", "doc", /Markdown/], ["说明.md", " \r\n", /文件为空/],
      ["编码.txt", [0xff, 0xfe], /UTF-8/], ["二进制.txt", "text\0text", /二进制内容/],
      ["过大.txt", Buffer.alloc(1024 * 1024 + 1, 65), /超过 1 MB/],
    ]) {
      await file(filename, data);
      await preview.getByRole("alert").filter({ hasText: issue }).waitFor();
      assert.equal(await req.inputValue(), "");
      assert.equal(await stored(), null);
    }
    await file("相机约定.MD", utf8);
    assert.equal(await preview.locator("pre").textContent(), normalized);
    assert.equal(await preview.locator("img").count(), 0);
    assert(await fits());
    await preview.press("Escape");
    assert(await button("导入文档").evaluate(el => el === document.activeElement));
    assert.equal(await stored(), null);
    await file("相机约定.MD", utf8);
    await preview.locator("pre").waitFor();
    assert(!sent.some(line => line.includes("FILE_ONLY")));
    await page.setViewportSize({ width: 1280, height: 850 });
    assert(await fits());
    await shot("brief-document-desktop");
    await button("填入需求").click();
    assert.equal(await name.inputValue(), "相机约定");
    assert.equal(await req.inputValue(), normalized);
    await file("补充.markdown", "附件");
    await button("追加到末尾").press("Enter");
    assert.equal(await req.inputValue(), normalized + "\n附件");
    await req.fill("追加后的手动编辑");
    assert(await button("撤销导入").isHidden());
    assert.deepEqual(creates, []);
  });

test("cancelled previews are transient and navigation cannot discard an import when browser storage fails",
  { timeout: 30000 }, async t => {
    const { page, button, name, req, preview, stored, card, reuse, creates } = await workbench(t);
    await reuse();
    await button("取消导入").click();
    assert.equal(await name.inputValue(), "");
    assert.equal(await req.inputValue(), "");
    await page.reload();
    await button("新建项目").waitFor();
    assert(await preview.isHidden());
    await reuse();
    await page.evaluate(() => {
      const write = Storage.prototype.setItem;
      Storage.prototype.setItem = function (key, value) {
        if (this === sessionStorage) throw new DOMException("no space", "QuotaExceededError");
        return write.call(this, key, value);
      };
    });
    await button("填入需求").click();
    await page.getByText(/浏览器无法暂存草稿/).waitFor();
    assert.equal(await stored(), null);
    const url = page.url();
    const prompt = page.waitForEvent("dialog").then(async dialog => {
      await dialog.dismiss();
      return dialog.type();
    });
    await card.click();
    assert.equal(await prompt, "confirm");
    await page.waitForURL(url);
    assert.equal(await name.inputValue(), source.name + " · 副本");
    assert.equal(await req.inputValue(), source.requirement);
    assert.deepEqual(creates, []);
  });

test("a late document read cannot replace the new selection or move the insertion point",
  { timeout: 30000 }, async t => {
    const { page, button, name, req, preview, stored, file, fits, creates } = await workbench(t);
    await button("新建项目").click();
    await name.fill("排期工具");
    const draft = "🎥 保留已有记录。\n".repeat(48) + "验收";
    await req.fill(draft);
    await page.evaluate(() => {
      const read = File.prototype.arrayBuffer;
      const gate = new Promise(resolve => { window.finishRead = resolve; });
      File.prototype.arrayBuffer = function () {
        if (this.name !== "旧文档.md") return read.call(this);
        window.pendingRead = gate.then(() => read.call(this));
        return window.pendingRead;
      };
    });
    await file("旧文档.md", "应被丢弃的迟到结果");
    await page.waitForFunction(() => !!window.pendingRead);
    assert(await button("创建项目").isDisabled());
    const newer = "归还分批结算，逐笔核对押金。".repeat(28);
    await file("新文档.md", newer);
    await preview.locator("pre").waitFor();
    await page.evaluate(async () => {
      window.finishRead();
      await window.pendingRead;
      await new Promise(requestAnimationFrame);
    });
    assert.equal(await preview.locator("pre").textContent(), newer);
    assert.equal((await stored()).requirement, draft);
    assert(await fits());
    await button("追加到末尾").click();
    await page.waitForFunction(() => document.activeElement.id === "project-requirement");
    assert.equal(await req.inputValue(), draft + "\n" + newer);
    assert.deepEqual(await req.evaluate(el => [el.selectionStart, el.selectionEnd]),
      [draft.length + 1, draft.length + 1]);
    assert(await req.evaluate(el => el.scrollTop > 0 && el.getBoundingClientRect().top >= 0 &&
      el.getBoundingClientRect().bottom <= innerHeight + 1));
    assert.deepEqual(creates, []);
  });

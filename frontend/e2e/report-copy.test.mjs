import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { browserType } from "./browser.mjs";
import { workbenchOrigin } from "./workbench.mjs";

test("quality report clipboard and manual copy", { timeout: 45000 }, async t => {
  const origin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const url = id => origin + "/#/projects/" + id + "/quality";
  const source = "# 订单履约\nprint('已发货')";
  const markdown = "# 交付报告\n\n" + "验收通过".repeat(120) + "\n<em>原文</em>\n";
  const report = body => ({ contentType: "text/markdown", body });
  const path = "src/backend/app.py";

  async function open(s) {
    const page = await browser.newPage({ viewport: { width: 320, height: 740 } });
    page.setDefaultTimeout(5000);
    s.after(() => page.close());
    const errors = [];
    page.on("pageerror", err => errors.push(err.message));
    s.after(() => assert.deepEqual(errors, []));
    await page.addInitScript(() => {
      window.writes = [];
      Object.defineProperty(navigator, "clipboard", { value: {
        writeText: async text => {
          if (window.deny) throw new DOMException("blocked", "NotAllowedError");
          window.writes.push(text);
        },
      } });
      // Wait until the app has consumed the delayed body before checking for stale writes.
      const read = Response.prototype.text;
      Response.prototype.text = async function () {
        const text = await read.call(this);
        if (this.url.includes("/report?")) window.lastRead = text;
        return text;
      };
    });
    let revision = 1;
    const replies = [];
    await page.routeWebSocket(/\/ws\/projects\//, () => {});
    await page.route("**/api/**", async route => {
      const { pathname, search } = new URL(route.request().url());
      const [, id, part] = pathname.match(/^\/api\/projects\/([ab])(.*)$/) ?? [];
      const send = json => route.fulfill({ json });
      if (part === "") return send({
        id, name: "项目 " + id + " v" + revision, status: "failed", requirement: "处理订单", config: {},
        updated_at: "2026-12-21T00:00:0" + revision + "Z",
        tasks: [{ id: "t1", agent_role: "test", status: "failed", title: "测试", dependency_ids: [],
          output_data: { report_valid: true, passed: 0, failed: 1, skipped: 0, total: 1, output: "app.py:2: KeyError" } }],
      });
      if (part === "/report" && search === "?format=markdown") return route.fulfill(await (replies.shift() ?? report(markdown)));
      if (part === "/metrics") return send({ total_runs: 0 });
      if (part === "/artifacts") return send({ files: [{ path, size: source.length }] });
      if (part === "/artifacts/file") return send({ path, size: source.length, content: source, revision: "v1" });
      if (part === "/preview/status") return send({ running: false });
      return route.fulfill({ status: 404, json: {} });
    });
    const button = name => page.getByRole("button", { name, exact: true });
    const copy = button("复制报告");
    const panel = page.getByRole("region", { name: "质量报告" });
    async function delayCopy() {
      const gate = Promise.withResolvers();
      replies.push(gate.promise);
      const request = page.waitForRequest("**/report?format=markdown");
      await copy.click();
      await request;
      assert(await button("读取中…").isDisabled());
      assert(await button("导出报告 (.md)").isDisabled());
      return async () => {
        gate.resolve(report("已过期的报告"));
        await page.waitForFunction(() => window.lastRead === "已过期的报告");
      };
    }
    async function refresh() {
      revision++;
      await page.evaluate(() => window.dispatchEvent(new Event("online")));
      await page.locator("#project-title").filter({ hasText: "v" + revision }).waitFor();
    }
    await page.goto(url("a"));
    await panel.waitFor();
    return { page, button, copy, panel, replies, delayCopy, refresh, writes: () => page.evaluate(() => window.writes) };
  }

  await t.test("a late report from project A cannot replace the copy from B", async s => {
    const { page, copy, button, delayCopy, writes } = await open(s);
    const finish = await delayCopy();
    await page.goto(url("b"));
    await page.locator("#project-title").filter({ hasText: "项目 b" }).waitFor();
    await copy.click();
    await button("已复制").waitFor();
    await finish();
    assert.deepEqual(await writes(), [markdown]);
    await copy.waitFor();
  });

  await t.test("opening a test failure keeps the panel mounted but protects the newly copied source", async s => {
    const { page, button, copy, delayCopy, writes } = await open(s);
    const finish = await delayCopy();
    await button("定位报错 · app.py:2").click();
    await button("复制代码").click();
    await button("已复制").waitFor();
    assert.equal(await page.locator('[hidden] [aria-label="质量报告"]').count(), 1);
    await finish();
    assert.deepEqual(await writes(), [source]);
    await button("测试与审查").click();
    assert(await copy.isEnabled());
  });

  await t.test("a newer revision cancels pending reads and clears old copy feedback", async s => {
    const { copy, button, delayCopy, refresh, writes } = await open(s);
    const finish = await delayCopy();
    await refresh();
    await copy.click();
    await button("已复制").waitFor();
    await finish();
    assert.deepEqual(await writes(), [markdown]);
    await refresh();
    assert(await copy.isEnabled());
  });

  await t.test("returning to the same tab cannot revive a stale read", async s => {
    const { page, copy, button, delayCopy, writes } = await open(s);
    const finish = await delayCopy();
    await page.evaluate(() => {
      Object.defineProperty(document, "hidden", { configurable: true, value: true });
      document.dispatchEvent(new Event("visibilitychange"));
      delete document.hidden;
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await copy.click();
    await button("已复制").waitFor();
    await finish();
    assert.deepEqual(await writes(), [markdown]);
  });

  await t.test("a delayed or empty report cannot produce a misleading Markdown file", async s => {
    const { page, panel, button, replies, refresh } = await open(s);
    const downloads = [];
    page.on("download", download => downloads.push(download.suggestedFilename()));
    const gate = Promise.withResolvers();
    const exporting = button("导出报告 (.md)");
    s.after(() => gate.resolve(report("旧报告")));
    replies.push(gate.promise, report("  \n"));
    await Promise.all([page.waitForRequest("**/report?format=markdown"), exporting.click()]);
    await refresh();
    gate.resolve(report("旧报告"));
    await page.waitForFunction(() => window.lastRead === "旧报告");
    await exporting.click();
    await panel.getByText(/导出报告失败.*报告内容为空/).waitFor();
    assert.deepEqual(downloads, []);
    const [saved] = await Promise.all([page.waitForEvent("download"), exporting.click()]);
    assert.equal(await readFile(await saved.path(), "utf8"), markdown);
    assert.equal(downloads.length, 1);
    assert.equal(await panel.getByRole("alert").count(), 0);
  });

  await t.test("report failures are retryable and denied writes offer selectable plain text", async s => {
    const { page, panel, button, copy, replies, writes, refresh } = await open(s);
    const original = panel.getByRole("textbox", { name: "报告原文" });
    replies.push({ status: 503, json: { detail: "报告服务暂不可用" } }, report(" \n "));
    await copy.click();
    await panel.getByRole("alert").filter({ hasText: /读取报告失败.*服务暂不可用/ }).waitFor();
    assert.equal(await original.count(), 0);
    await copy.click();
    await panel.getByText(/报告内容为空/).waitFor();
    await page.evaluate(() => { window.deny = true; });
    await copy.click();
    await panel.getByRole("alert").filter({ hasText: /手动复制/ }).waitFor();
    assert.equal(await original.inputValue(), markdown);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await button("全选报告").press("Enter");
    assert(await original.evaluate(el => document.activeElement === el &&
      el.readOnly && el.selectionStart === 0 && el.selectionEnd === el.value.length));
    await button("收起原文").click();
    assert(await copy.evaluate(el => document.activeElement === el));
    await copy.click();
    await original.waitFor();
    await refresh();
    assert.equal(await original.count(), 0);
    assert.deepEqual(await writes(), []);
    await page.evaluate(() => { window.deny = false; });
    await copy.click();
    await button("已复制").waitFor();
    assert.equal(await panel.getByRole("alert").count(), 0);
    assert.deepEqual(await writes(), [markdown]);
  });
});

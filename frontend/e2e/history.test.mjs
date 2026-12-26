import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { browserType } from "./browser.mjs";
import { createServer } from "vite";

test("delivery history downloads snapshots and compares only successful versions", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 375, height: 812 }, colorScheme: "dark" });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const delayed = Promise.withResolvers();
  const requested = [];
  let failDiff = true, failDownload = true, failFile = true;
  await page.routeWebSocket(/\/ws\/projects\//, socket => {
    const tests = {
      2: { sandbox: "docker", image_id: "sha256:" + "a".repeat(64), report_valid: true, passed: 1, total: 1, skipped: 0, failed: 0 },
      4: { report_valid: false, passed: 1, total: 1 },
      6: { status: "success", reused: true, report_valid: true, passed: 1, total: 2, failed: 0, skipped: 1 },
      8: { status: "failed", report_valid: true, passed: 0, total: 2, failed: 0, skipped: 2 },
    };
    const send = (seq, type, commit) => socket.send(JSON.stringify({
      type, seq, ts: new Date().toISOString(), payload: { delivery: { commit, tests: tests[seq], retest_reason: seq === 2 ? "environment_changed" : undefined } },
    }));
    for (let i = 1; i <= 5; i++) {
      send(i * 2 - 1, "project_started");
      send(i * 2, i === 4 ? "project_failed" : "project_completed", i === 2 ? "bad" : String(i).repeat(40));
    }
  });
  await page.route("**/api/**", async route => {
    const url = new URL(route.request().url());
    const json = data => route.fulfill({ json: data });
    switch (url.pathname.replace("/api/projects/demo", "")) {
      case "": return json({ id: "demo", name: "历史对照", status: "completed", tasks: [], config: {} });
      case "/metrics": return json({ total_runs: 0 });
      case "/artifacts": return json({ files: [] });
      case "/preview/status": return json({ running: false, available_modes: [] });
      case "/deliveries/10/diff": {
        const base = url.searchParams.get("base_seq");
        requested.push(base);
        if (failDiff) {
          failDiff = false;
          return route.fulfill({ status: 404, json: { detail: "历史提交不可用" } });
        }
        if (base === "2") {
          await delayed.promise;
          return json({ files: [{ path: "迟到的文件", status: "deleted" }] });
        }
        if (!base) return json({ files: [] });
        return json({ files: [
          { path: "src/" + "a".repeat(100) + ".ts", status: "modified", patch: "@@ -1 +1 @@\n-old\n+<script>hello</script>" },
          { path: "new.bin", status: "added", binary: true },
          { path: "removed.txt", status: "deleted", patch: "-old", truncated: true },
        ] });
      }
      case "/deliveries/6/download":
        assert.equal(url.searchParams.get("path"), "removed.txt");
        if (failFile) {
          failFile = false;
          return route.fulfill({ status: 409, json: { detail: "旧版本文件不可用" } });
        }
        return route.fulfill({ contentType: "application/octet-stream", body: "restored" });
      case "/deliveries/10/download":
        if (failDownload) {
          failDownload = false;
          return route.fulfill({ status: 409, json: { detail: "缺少源文件" } });
        }
        return route.fulfill({ contentType: "application/zip", body: "PK-fixture" });
      default: return route.fulfill({ status: 404, json: {} });
    }
  });
  await page.goto("http://127.0.0.1:" + vite.httpServer.address().port + "/#/projects/demo");
  const receipt = page.getByRole("region", { name: "本次交付" });
  await receipt.getByRole("heading", { name: /交付快照 · 第 5 次运行.*5555555555/ }).waitFor();
  assert.equal(await receipt.getByText(/测试通过|审查通过/).count(), 0);
  for (const width of [320, 390, 768, 1280]) {
    await page.setViewportSize({ width, height: 812 });
    assert(await receipt.evaluate(node => node.scrollWidth <= node.clientWidth));
  }
  await page.setViewportSize({ width: 375, height: 812 });
  await page.getByRole("button", { name: "交付记录" }).click();
  const history = page.getByRole("region", { name: "交付记录" });
  await history.getByText("第 5 次运行").waitFor();
  assert.equal(await history.getByRole("button", { name: "对比版本" }).count(), 3);
  assert.deepEqual(requested, []);
  await history.getByText("沿用上次结果 · 测试通过 1 / 2 · 跳过 1", { exact: true }).waitFor();
  await history.getByText("测试未通过 0 / 2 · 跳过 2", { exact: true }).waitFor();
  await history.getByText("测试报告缺失或无效", { exact: true }).waitFor();
  await history.getByText("通过用例 1 / 1", { exact: true }).waitFor();
  await history.getByText("测试环境已变化或无法确认，旧验证结果已失效").waitFor();
  await history.getByText("Docker · aaaaaaaaaaaa", { exact: true }).waitFor();
  const row = history.getByRole("article").first();
  const click = name => row.getByRole("button", { name }).click();
  await click("对比版本");
  await row.getByRole("alert").filter({ hasText: "历史提交不可用" }).waitFor();
  await click("重试对比");
  await row.getByText("共 3 个变更文件").waitFor();
  assert.deepEqual(requested, ["6", "6"]);
  const select = row.getByRole("combobox");
  assert.deepEqual(await select.locator("option").evaluateAll(items => items.map(el => el.value)), ["6", "2", ""]);
  for (const el of await row.locator("summary").all()) await el.click();
  await row.getByText("+<script>hello</script>", { exact: true }).waitFor();
  await row.getByText(/二进制文件/).waitFor();
  await row.getByText(/差异超出/).waitFor();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  const matches = row.locator(".delivery-changes details");
  await click("删除 1");
  assert.equal(await matches.count(), 1);
  assert.match(await matches.textContent(), /removed.txt/);
  assert.equal(await matches.getByRole("button", { name: "下载第 5 次文件" }).count(), 0);
  await click("新增 1");
  assert.equal(await matches.count(), 1);
  assert.match(await matches.textContent(), /new.bin/);
  const search = row.getByRole("searchbox", { name: "筛选变更路径" });
  await search.fill("REMOVED");
  await row.getByText(/无匹配文件/).waitFor();
  await click("清空筛选");
  assert.equal(await matches.count(), 3);
  await search.fill("  REMOVED ");
  assert.equal(await matches.count(), 1);
  await matches.locator("summary").click();
  await click("下载第 3 次文件");
  await matches.getByRole("alert").filter({ hasText: "旧版本文件不可用" }).waitFor();
  const pendingFile = page.waitForEvent("download");
  await click("下载第 3 次文件");
  const oldFile = await pendingFile;
  assert.equal(oldFile.suggestedFilename(), "run-3-removed.txt");
  assert.equal(await readFile(await oldFile.path(), "utf8"), "restored");
  assert.equal(await matches.getByRole("alert").count(), 0);
  const pending = page.waitForRequest(r => r.url().endsWith("diff?base_seq=2"));
  await select.selectOption("2");
  await pending;
  await select.selectOption("");
  await row.getByText("两个版本的文件内容相同。").waitFor();
  delayed.resolve();
  await click("下载此版本 ZIP");
  await row.getByRole("alert").filter({ hasText: "缺少源文件" }).waitFor();
  const downloading = page.waitForEvent("download");
  await click("下载此版本 ZIP");
  const dl = await downloading;
  assert.equal(dl.suggestedFilename(), "project-demo-run-5-5555555555.zip");
  assert.equal(await readFile(await dl.path(), "utf8"), "PK-fixture");
  assert.equal(await row.getByRole("alert").count(), 0);
  assert.equal(await row.getByText("迟到的文件").count(), 0);
  failDownload = true;
  await receipt.getByRole("button", { name: "下载交付 ZIP" }).click();
  await receipt.getByRole("alert").filter({ hasText: "缺少源文件" }).waitFor();
  assert.equal(await row.getByRole("alert").count(), 0);
  assert.deepEqual(errors, []);
});

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { test } from "node:test";
import { workbenchOrigin } from "./workbench.mjs";
import { browserType } from "./browser.mjs";

test("delivery filters keep run numbers, snapshot targets and per-version drafts stable", { timeout: 30000 }, async t => {
  const appOrigin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 320, height: 860 }, colorScheme: "dark", reducedMotion: "reduce" });
  page.setDefaultTimeout(5000);
  const errors = [], requests = [], writes = [], forkKeys = [];
  page.on("pageerror", error => errors.push(error.message));
  let revision = 0;
  let zipHeaders = {};
  await page.route("**/api/**", route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace("/api/projects/demo", "");
    const json = data => route.fulfill({ json: data });
    if (path.startsWith("/deliveries/")) requests.push(path + url.search);
    if (request.method() !== "GET") writes.push([path, request.postDataJSON()]);
    switch (path) {
      case "": return json({ id: "demo", name: "项目", status: "completed", tasks: [],
        config: { iterations: [{ feedback: "兼容手机端" }] } });
      case "/metrics": return json({ total_runs: 0 });
      case "/artifacts": return json({ files: [] });
      case "/preview/status": return json({ running: false, available_modes: [] });
      case "/deliveries/11/diff": return json({ files: [] });
      case "/deliveries/11/download": return route.fulfill({
        contentType: "application/zip", body: "PK-test", headers: zipHeaders,
      });
      case "/deliveries/11/workspace-diff": return json({ files: [{
        path: "app.py", status: "modified", patch: "+fresh-" + ++revision, workspace_revision: "revision-" + revision,
      }] });
      case "/deliveries/11/restore-file": return json({ status: "ok", path: "app.py", seq: 11 });
      case "/deliveries/9/fork":
        forkKeys.push(request.headers()["idempotency-key"]);
        return route.fulfill({ status: 409, json: { detail: "副本重名" } });
      default: return route.fulfill({ status: 404, json: {} });
    }
  });

  let send;
  await page.routeWebSocket(/\/ws\/projects\//, socket => {
    let seq = 0;
    send = (type, payload = {}) => socket.send(JSON.stringify({ type, seq: ++seq, payload, ts: new Date().toISOString() }));
    send("project_cancelled"); // Never started, so this must not increment the run number.
    for (let run = 1; run <= 24; run++) {
      send("project_started");
      if (run === 6) continue; // Missing terminal event.
      if (run === 1 || run === 5) send("project_completed", { delivery: { commit: "a".repeat(40) } });
      else if (run === 2) send("project_failed", { reason: "HTTP 502 上游异常" });
      else if (run === 3) send("project_completed", { delivery: { commit: "bad" } });
      else if (run === 4) send("project_completed", { delivery: {
        commit: "b".repeat(64), iteration: 1, files: ["src/Queue.ts"],
      } });
      else if (run === 7) send("project_cancelled");
      else send("project_failed", { delivery: { commit: "c".repeat(40), failure: "库存预留失败" } });
    }
  });
  await page.goto(appOrigin + "/#/projects/demo/deliveries", { timeout: 15000 });
  const history = page.getByRole("region", { name: "交付记录" });
  const rows = history.getByRole("article");
  const search = history.getByRole("searchbox", { name: "搜索交付记录" });
  const button = name => history.getByRole("button", { name, exact: true });
  await button("全部 25").waitFor();
  await button("失败 18").click();
  await search.fill("  http 502 ");
  assert.equal(await rows.count(), 1);
  await rows.getByText("第 2 次运行").waitFor();
  await search.fill("库存预留");
  assert.equal(await rows.count(), 17);
  assert.equal(await button("下载此版本 ZIP").count(), 0);
  await button("有快照 3").click();
  await history.getByText(/没有符合条件的记录/).waitFor();
  await button("清除交付筛选").click();
  assert(await search.evaluate(input => document.activeElement === input));
  await button("已取消 2").click();
  await rows.getByText("启动前取消").waitFor();
  await rows.getByText("第 7 次运行").waitFor();
  await button("有快照 3").click();
  assert.equal(await rows.count(), 3);
  await search.fill("AAAAAA");
  assert.equal(await rows.count(), 2); // Reused commit, distinct snapshot sequence numbers.
  await search.fill("QUEUE.ts");
  await rows.getByText(/匹配文件 · src\/Queue.ts/).waitFor();
  await search.fill("兼容手机");
  await rows.getByText("第 4 次运行 · 迭代 #1").waitFor();
  const fits = () => history.evaluate(node => node.scrollWidth <= node.clientWidth && document.documentElement.scrollWidth <= innerWidth);
  for (const width of [1280, 768, 561, 560, 375, 320]) {
    await page.setViewportSize({ width, height: 860 });
    assert(await fits(), String(width));
  }
  assert.deepEqual(requests, []);

  await search.fill("B".repeat(64));
  await button("从此版本新建项目").click();
  const goal = history.getByRole("textbox", { name: "新项目需求" });
  await goal.fill("保留第 4 次的草稿");
  assert(await fits(), "mobile fork form");
  await search.fill("#1");
  await button("从此版本新建项目").click();
  await goal.fill("第 1 次的独立草稿");
  send("project_started");
  send("project_completed", { delivery: { commit: "d".repeat(40) } });
  await button("有快照 4").waitFor();
  assert.equal(await goal.inputValue(), "第 1 次的独立草稿");
  await search.fill("#4");
  assert.equal(await goal.inputValue(), "保留第 4 次的草稿");
  await button("创建并打开副本").click();
  await rows.getByRole("alert").filter({ hasText: "副本重名" }).waitFor();
  assert.deepEqual(writes, [["/deliveries/9/fork", { name: "项目 · 版本 4 副本", requirement: "保留第 4 次的草稿" }]]);

  await search.fill("#5");
  await button("对比版本").click();
  await rows.getByText("两个版本的文件内容相同。").waitFor();
  assert.deepEqual(await rows.getByRole("combobox").locator("option").evaluateAll(options => options.map(o => o.value)), ["9", "3", ""]);
  assert.equal(requests.at(-1), "/deliveries/11/diff?base_seq=9");
  assert(await fits(), "mobile comparison");
  const download = page.waitForEvent("download");
  await button("下载此版本 ZIP").click();
  assert.equal((await download).suggestedFilename(), "project-demo-run-5-aaaaaaaaaa.zip");
  assert.equal(requests.at(-1), "/deliveries/11/download");
  await rows.getByText(/ZIP 未校验/).waitFor();
  const hash = createHash("sha256").update("PK-test").digest();
  const valid = { "Content-Digest": "sha-256=:" + hash.toString("base64") + ":", "X-Delivery-Commit": "a".repeat(40) };
  const saved = [];
  page.on("download", d => saved.push(d.suggestedFilename()));
  for (const [headers, message] of [
    [{ ...valid, "X-Delivery-Commit": "b".repeat(40) }, "交付版本不一致"],
    [{ ...valid, "Content-Digest": "truncated" }, "校验信息不完整"],
    [{ ...valid, "Content-Digest": "sha-256=:" + Buffer.alloc(32).toString("base64") + ":" }, "内容与校验值不一致"],
  ]) {
    zipHeaders = headers;
    await button("下载此版本 ZIP").click();
    await rows.getByRole("alert").filter({ hasText: message }).waitFor();
    assert.equal(await rows.locator(".zip-result").count(), 0);
  }
  zipHeaders = valid;
  const verified = page.waitForEvent("download");
  await button("下载此版本 ZIP").click();
  await verified;
  assert.deepEqual(saved, ["project-demo-run-5-aaaaaaaaaa.zip"]);
  assert.equal(await rows.locator(".zip-result code").textContent(), hash.toString("hex"));
  await page.evaluate(() => Object.defineProperty(navigator, "clipboard", { value: {
    writeText: async data => { document.body.dataset.copied = data; },
  } }));
  await button("复制 SHA-256").click();
  await rows.getByText("已复制", { exact: true }).waitFor();
  assert.equal(await page.locator("body").getAttribute("data-copied"), hash.toString("hex"));
  assert(await fits(), "mobile checksum");

  await button("对比工作区").click();
  await rows.locator(".delivery-changes summary").click();
  await button("恢复到工作区").click();
  await button("确认恢复").waitFor();
  assert(await fits(), "mobile restore");
  await search.fill("#4");
  assert.equal(await goal.inputValue(), "保留第 4 次的草稿");
  await search.fill("#5");
  await rows.locator(".delivery-changes summary").click();
  await rows.getByText("+fresh-2").waitFor();
  assert.equal(await button("确认恢复").count(), 0);
  await button("恢复到工作区").click();
  await button("确认恢复").click();
  await rows.getByText(/已恢复到工作区/).waitFor();
  assert.equal(writes.length, 2);
  assert.deepEqual(writes[1], ["/deliveries/11/restore-file", { path: "app.py", expected_revision: "revision-2" }]);
  // The project owns each fork draft, including while the history view is unmounted.
  const tab = name => page.getByRole("button", { name, exact: true });
  await tab("任务协作").click();
  assert(await page.evaluate(() => !window.dispatchEvent(new Event("beforeunload", { cancelable: true }))));
  page.once("dialog", popup => popup.dismiss());
  await page.getByRole("button", { name: /返回列表/ }).click();
  await page.waitForURL(url => url.hash === "#/projects/demo");
  await tab("交付记录").click();
  await search.fill("#4");
  assert.equal(await goal.inputValue(), "保留第 4 次的草稿");
  await button("创建并打开副本").click();
  await rows.getByRole("alert").filter({ hasText: "副本重名" }).waitFor();
  assert.match(forkKeys[0], /^[a-f0-9]{32}$/);
  assert.deepEqual(forkKeys, [forkKeys[0], forkKeys[0]]);
  await goal.fill("新的项目需求");
  await button("创建并打开副本").click();
  await rows.getByRole("alert").filter({ hasText: "副本重名" }).waitFor();
  assert.notEqual(forkKeys[0], forkKeys[2]);
  for (const run of [4, 1]) {
    await search.fill("#" + run);
    page.once("dialog", popup => popup.accept());
    await button("放弃副本草稿").click();
    assert.equal(await goal.inputValue(), "");
  }
  assert(await page.evaluate(() => window.dispatchEvent(new Event("beforeunload", { cancelable: true }))));
  assert.deepEqual(errors, []);
});

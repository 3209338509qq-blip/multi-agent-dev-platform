import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { browserType } from "./browser.mjs";

test("keyboard search in long delivery diffs preserves original paths and restore targets", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)), envFile: false,
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 320, height: 700 }, colorScheme: "dark" });
  page.setDefaultTimeout(5000);
  const errors = [], reads = [], writes = [];
  page.on("pageerror", error => errors.push(error.message));
  const target = "src/剧场/Seat[1]+.ts";
  const files = [
    { path: "old/" + target, status: "deleted" },
    ...Array.from({ length: 80 }, (_, i) => ({ path: "src/剧场/" + i + ".ts", status: "added" })),
    { path: target, status: "modified", workspace_revision: "original", patch: "+Seat[1]+ changed" },
    { path: "src/" + "long-path".repeat(18) + ".ts", status: "added" },
  ];
  await page.route("**/api/**", route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace("/api/projects/demo", "");
    const json = data => route.fulfill({ json: data });
    if (request.method() !== "GET") writes.push([path, request.postDataJSON()]);
    else if (path.startsWith("/deliveries/")) reads.push(path + url.search);
    switch (path) {
      case "": return json({ id: "demo", name: "项目", status: "completed", tasks: [], config: {} });
      case "/metrics": return json({ total_runs: 0 });
      case "/artifacts": return json({ files: [] });
      case "/preview/status": return json({ running: false, available_modes: [] });
      case "/deliveries/4/diff":
      case "/deliveries/4/workspace-diff": return json({ files });
      case "/deliveries/4/restore-file": return json({ status: "ok", path: target, seq: 4 });
      default: return route.fulfill({ status: 404, json: {} });
    }
  });
  await page.routeWebSocket(/\/ws\/projects\//, socket => {
    let seq = 0;
    const send = (type, payload = {}) => socket.send(JSON.stringify({ type, seq: ++seq, payload, ts: new Date().toISOString() }));
    for (const hash of ["a", "b"]) {
      send("project_started");
      send("project_completed", { delivery: { commit: hash.repeat(40) } });
    }
  });
  await page.goto("http://127.0.0.1:" + vite.httpServer.address().port + "/#/projects/demo/deliveries");
  const row = page.getByRole("region", { name: "交付记录" }).getByRole("article").filter({ hasText: "第 2 次运行" });
  const button = name => row.getByRole("button", { name, exact: true });
  const search = row.getByRole("searchbox", { name: "筛选变更路径" });
  const list = row.locator(".delivery-changes");
  const summaries = list.locator("summary");
  const focused = locator => locator.evaluate(node => node === document.activeElement);
  await button("对比版本").click();
  await search.press("ArrowUp");
  assert(await focused(summaries.last()));
  assert(await list.evaluate(node => node.scrollTop > 0));
  await page.keyboard.press("Home");
  assert(await focused(summaries.first()));
  await page.keyboard.press("ArrowUp");
  assert(await focused(search));
  await search.press("ArrowDown");
  await page.keyboard.press("End");
  assert(await focused(summaries.last()));
  await page.keyboard.press("Escape");
  assert(await focused(search));
  await search.fill("  [1]+   剧场 SEAT ");
  assert.equal(await summaries.count(), 2);
  assert.deepEqual(await summaries.first().locator("mark").allTextContents(), ["剧场", "Seat", "[1]+"]);
  assert.equal(await list.evaluate(node => node.scrollTop), 0);
  await button("修改 1").click();
  assert.equal(await summaries.count(), 1);
  await button("新增 0").click();
  await list.getByText(/此类型下无匹配文件/).waitFor();
  await button("清空筛选").click();
  assert(await focused(search));
  assert.equal(await summaries.count(), files.length);
  await search.fill("not-found");
  await list.getByText(/请调整路径关键词/).waitFor();
  await search.press("Escape");
  assert.equal(await search.inputValue(), "");
  await search.fill(".\\" + target.replaceAll("/", "\\"));
  await search.press("Enter");
  await list.getByText("+Seat[1]+ changed", { exact: true }).waitFor();
  assert(await focused(summaries.first()));
  assert.equal(await summaries.first().locator("code").textContent(), target);
  assert.equal(await list.locator("pre mark").count(), 0);
  assert.equal(await button("恢复到工作区").count(), 0);
  assert.deepEqual(reads, ["/deliveries/4/diff?base_seq=2"]);
  await button("对比工作区").click();
  await search.waitFor();
  assert.equal(await search.inputValue(), "");
  for (const width of [1280, 768, 561, 560, 390, 320]) {
    await page.setViewportSize({ width, height: 700 });
    assert(await list.evaluate(node => node.scrollWidth <= node.clientWidth &&
      document.documentElement.scrollWidth <= innerWidth), String(width));
  }
  await search.fill(target);
  await search.press("Enter");
  await button("恢复到工作区").click();
  await button("确认恢复").waitFor();
  await search.fill("0.ts");
  await search.fill(target);
  await search.press("Enter");
  await button("恢复到工作区").waitFor();
  assert.equal(await button("确认恢复").count(), 0);
  assert.deepEqual(writes, []);
  await button("恢复到工作区").press("Enter");
  await button("确认恢复").press("Enter");
  await row.getByText("已恢复到工作区 · " + target).waitFor();
  assert.deepEqual(writes, [["/deliveries/4/restore-file", { path: target, expected_revision: "original" }]]);
  assert.deepEqual(errors, []);
});

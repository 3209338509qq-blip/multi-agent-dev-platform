import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { browserType } from "./browser.mjs";
import { createServer } from "vite";

test("draft comparison stays local, retains the editing baseline and respects read-only deliveries", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    envFile: false,
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 360, height: 800 }, colorScheme: "dark" });
  page.setDefaultTimeout(5000);
  const errors = [], writes = [];
  page.on("pageerror", error => errors.push(error.message));
  const original = "标题\r\n原价\r\n" + "同一行\r\n".repeat(8000) + "完毕\r\n";
  const changed = original.replace("原价", "<b>现价</b>").replace("完毕\r\n", "完毕");
  const files = new Map([["账单.txt", original], ["空.txt", ""]]);
  const newest = original.replace("原价", "另一位用户的改动");
  const savePending = Promise.withResolvers();
  t.after(() => savePending.resolve());
  let reads = 0;
  await page.routeWebSocket(/\/ws\/projects\//, socket => {
    for (const [seq, type] of [[1, "project_started"], [2, "project_completed"]]) {
      socket.send(JSON.stringify({ type, seq, ts: new Date().toISOString(), payload: { delivery: { commit: "1".repeat(40) } } }));
    }
  });
  await page.route("**/api/**", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const json = data => route.fulfill({ json: data });
    switch (url.pathname.replace("/api/projects/demo", "")) {
      case "": return json({ id: "demo", name: "核对草稿", status: "completed", tasks: [], config: {} });
      case "/runs": return json({ items: [], total: 0 });
      case "/metrics": return json({ total_runs: 0 });
      case "/preview/status": return json({ running: false, available_modes: [] });
      case "/deliveries/2/artifacts":
      case "/artifacts":
        return json({ files: [...files].map(([path, content]) => ({ path, size: Buffer.byteLength(content) })) });
      case "/deliveries/2/artifacts/file":
      case "/artifacts/file": {
        if (request.method() === "PUT") {
          const body = request.postDataJSON();
          writes.push(body);
          if (writes.length === 1) {
            files.set(body.path, newest);
            return route.fulfill({ status: 409, json: { detail: "文件已更新" } });
          }
          if (writes.length === 3) await savePending.promise;
          files.set(body.path, body.content);
        } else reads++;
        const path = url.searchParams.get("path") ?? writes.at(-1).path;
        const content = files.get(path);
        const revision = "r" + writes.filter(write => write.path === path).length;
        return json({ path, content, size: Buffer.byteLength(content), revision });
      }
      default: return route.fulfill({ status: 404, json: {} });
    }
  });
  await page.goto("http://127.0.0.1:" + vite.httpServer.address().port + "/#/projects/demo/files");
  const workspace = page.getByRole("region", { name: "成果文件" });
  const button = name => workspace.getByRole("button", { name, exact: true });
  const editor = workspace.getByLabel("编辑文件内容");
  const diff = workspace.getByRole("region", { name: "草稿改动" });
  await button("账单.txt").click();
  await button("编辑文件").click();
  const initialReads = reads;
  await button("预览改动").press("Enter");
  await workspace.getByText("草稿与原文一致。").waitFor();
  await editor.focus();
  await editor.evaluate(el => el.setSelectionRange(3, 5));
  await page.keyboard.insertText("<b>现价</b>");
  await editor.evaluate(el => el.setSelectionRange(el.value.length, el.value.length));
  await editor.press("Backspace");
  await diff.getByText("新增 2 行").waitFor();
  await diff.getByText("删除 2 行").waitFor();
  await diff.getByText("无末尾换行").waitFor();
  await diff.getByText(/省略 7996 行/).waitFor();
  assert.equal(await diff.locator("code b").count(), 0);
  assert.match(await diff.innerText(), /<b>现价<\/b>/);
  assert.deepEqual(await diff.locator(".draft-line[data-kind=added]").evaluateAll(rows =>
    rows.map(row => row.children[1].textContent)), ["2", "8003"]);
  await button("收起改动").focus();
  await page.keyboard.press("Tab");
  assert(await diff.evaluate(el => el === document.activeElement));
  assert.equal(reads, initialReads);
  assert.deepEqual(writes, []);

  await button("空.txt").click();
  await button("编辑文件").click();
  await editor.fill("x".repeat(600) + "\n");
  await button("预览改动").click();
  await diff.getByText("新增 1 行").waitFor();
  await diff.getByText("删除 0 行").waitFor();
  for (const width of [320, 768, 1280]) {
    await page.setViewportSize({ width, height: 820 });
    assert(await diff.evaluate(el => el.scrollWidth <= el.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth));
  }
  await editor.fill("大\n".repeat(1000));
  await workspace.getByText(/改动较多/).waitFor();
  await editor.fill("x".repeat(5000));
  await workspace.getByText(/单行内容过长/).waitFor();
  await editor.fill("a".repeat(256 * 1024 + 1));
  await workspace.getByText(/缩减至 256 KiB/).waitFor();
  assert(await button("保存文件").isDisabled());
  await editor.fill("第二份草稿");

  await workspace.getByRole("group", { name: "编辑中的文件" }).getByRole("button", { name: /账单/ }).click();
  await button("预览改动").click();
  await button("保存文件").click();
  await workspace.getByText("工作区文件已变化，草稿仍保留。").waitFor();
  assert(await button("保存文件").isDisabled());
  assert.match(await diff.innerText(), /原价/);
  assert.doesNotMatch(await diff.innerText(), /另一位用户的改动/);
  await button("已核对，继续编辑草稿").click();
  await diff.getByText(/另一位用户的改动/).waitFor();
  await button("保存文件").click();
  await workspace.getByText("已保存修改").waitFor();
  assert.deepEqual(writes, ["r0", "r1"].map(expected_revision => ({ path: "账单.txt", content: changed, expected_revision })));
  assert.equal(await diff.count(), 0);
  await workspace.getByRole("group", { name: "编辑中的文件" }).getByRole("button").click();
  assert.equal(await editor.inputValue(), "第二份草稿");

  // A → B → A while the server still has the old revision of A.
  await button("保存文件").click();
  await button("保存中…").waitFor();
  await button("账单.txt").click();
  await workspace.getByLabel("文件源码").waitFor();
  const beforeSwitch = reads;
  await workspace.getByRole("group", { name: "编辑中的文件" }).getByRole("button").click();
  await button("保存中…").waitFor();
  assert.equal(await editor.inputValue(), "第二份草稿");
  assert(await editor.isDisabled());
  assert.equal(reads, beforeSwitch);
  savePending.resolve();
  await workspace.getByLabel("文件源码").getByText("第二份草稿").waitFor();
  assert.ok(reads > beforeSwitch);

  await page.getByRole("button", { name: "交付记录" }).click();
  await page.getByRole("button", { name: "浏览文件" }).click();
  const history = page.getByRole("region", { name: "第 1 次运行的文件" });
  await history.getByRole("button", { name: "账单.txt" }).click();
  await history.getByLabel("文件源码").waitFor();
  assert.equal(await history.getByRole("button", { name: /编辑文件|预览改动|保存文件/ }).count(), 0);
  assert.deepEqual(errors, []);
});

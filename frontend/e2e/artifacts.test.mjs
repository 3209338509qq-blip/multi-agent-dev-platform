import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { browserType } from "./browser.mjs";
import { createServer } from "vite";

test("artifact browser keeps source, clipboard and local preview scoped to their selection", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.routeWebSocket(/\/ws\/projects\//, socket => socket.onMessage(() => {}));
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "clipboard", { value: {
      writeText: text => new Promise((resolve, reject) => {
        window.copiedText = text;
        window.rejectCopy = reject;
      }),
    } });
  });

  const index = "src/frontend/index.html";
  const source = "src/backend/" + "a".repeat(80) + ".py";
  const slow = "src/backend/delayed.py";
  const long = "src/backend/long.py";
  const files = new Map([
    [index, '<h1>中文页面</h1><img src="/must-not-load"><script>document.title="已渲染"</script>'],
    [source, "x".repeat(600)], [slow, "迟到的响应"],
    [long, "İ 中文 [A.b?]\r\n" + ("x".repeat(600) + "\r\n").repeat(200) + "x".repeat(600) + "[a.B?]"],
  ]);
  const delayed = Promise.withResolvers();
  const launching = Promise.withResolvers();
  const stopped = { running: false, mode: null, url: null, port: null, available_modes: ["frontend", "backend", "fullstack"] };
  let status = stopped;
  let externalLoads = 0;
  await page.route("**/must-not-load", route => { externalLoads++; return route.abort(); });
  await page.route("**/api/**", async route => {
    const url = new URL(route.request().url());
    const json = data => route.fulfill({ json: data });
    switch (url.pathname.replace("/api/projects/demo", "")) {
      case "": return json({ id: "demo", name: "成果预览", status: "completed", tasks: [], config: {} });
      case "/runs": return json({ items: [], total: 0 });
      case "/metrics": return json({ total_runs: 0 });
      case "/artifacts": return json({ files: [...files].map(([path, text]) => ({ path, size: Buffer.byteLength(text) })) });
      case "/artifacts/file": {
        const path = url.searchParams.get("path");
        if (path === slow) await delayed.promise;
        const content = files.get(path);
        return json({ path, content, size: Buffer.byteLength(content), revision: "r1" });
      }
      case "/artifacts/download": return route.fulfill({ status: 503, json: { detail: "打包服务忙" } });
      case "/preview/status": return json(status);
      case "/preview/start":
        if (url.searchParams.get("mode") === "backend") {
          await launching.promise;
          return json(stopped);
        }
        status = { ...stopped, running: true, mode: url.searchParams.get("mode"), port: 9999, url: "http://127.0.0.1:9999" };
        return json(status);
      case "/preview/stop":
        status = stopped;
        return json(stopped);
      default: return route.fulfill({ status: 404, json: {} });
    }
  });
  await page.goto("http://127.0.0.1:" + vite.httpServer.address().port + "/#/projects/demo");
  await page.getByRole("heading", { name: "成果预览" }).waitFor();
  assert.equal(await page.getByRole("button", { name: "展开完整需求" }).count(), 0);
  const region = page.getByRole("region", { name: "成果文件" });
  const click = name => region.getByRole("button", { name, exact: true }).click();
  await click("试跑后端 API");
  await click("取消启动");
  await click("试跑全栈");
  await region.getByRole("link", { name: /试跑中（全栈）/ }).waitFor();
  launching.resolve();
  assert.equal(await region.getByRole("link", { name: /API 文档/ }).getAttribute("href"), status.url + "/docs");
  await click("停止试跑");
  await region.getByRole("button", { name: "试跑全栈" }).waitFor();

  // A Compose backend disables the host process launcher, not the in-browser HTML sandbox.
  status = { ...stopped, available_modes: [], disabled_reason: "容器中无法启动本机试跑。" };
  await click("刷新文件");
  await region.getByText(status.disabled_reason).waitFor();
  assert.equal(await region.getByRole("button", { name: /^试跑/ }).count(), 0);

  const request = page.waitForRequest(r => new URL(r.url()).searchParams.get("path") === slow);
  await click(slow);
  await request;
  await click(source);
  const code = region.locator("pre code");
  await code.waitFor();
  delayed.resolve();
  assert.equal(await code.textContent(), files.get(source));
  assert(await region.evaluate(el => [el, ...el.querySelectorAll(".preview-bar,.file-row,pre")]
    .every(node => node.scrollWidth <= node.clientWidth + 1)));
  const find = region.getByRole("searchbox", { name: "查找文件内容" });
  await find.fill("xx");
  await click("复制代码");
  assert.equal(await page.evaluate(() => window.copiedText), files.get(source));
  await click(index);
  assert.equal(await find.inputValue(), "");
  await click("沙箱预览");
  assert.equal(await find.count(), 0);
  await page.evaluate(() => window.rejectCopy(new Error("clipboard denied")));
  const frame = region.frameLocator("iframe");
  await frame.getByRole("heading", { name: "中文页面" }).waitFor();
  assert.equal(await frame.locator("title").textContent(), "已渲染");
  assert.equal(externalLoads, 0);
  assert.equal(await region.getByRole("alert").count(), 0);

  // A late clipboard rejection must not take the user back out of the sandbox or interrupt editing.
  await click("源码");
  await click("复制代码");
  await click("沙箱预览");
  await page.evaluate(() => window.rejectCopy(new Error("clipboard denied")));
  await frame.getByRole("heading", { name: "中文页面" }).waitFor();
  await click("源码");
  await click("复制代码");
  await click("编辑文件");
  await page.evaluate(() => window.rejectCopy(new Error("clipboard denied")));
  await region.getByLabel("编辑文件内容").fill("不应被干扰的草稿");
  assert.equal(await region.getByRole("alert").count(), 0);
  await click(source);
  await region.getByRole("group", { name: "编辑中的文件" }).getByRole("button").click();
  assert.equal(await region.getByLabel("编辑文件内容").inputValue(), "不应被干扰的草稿");
  page.once("dialog", dialog => dialog.accept());
  await click("放弃草稿");

  // Unwrapped source must reveal the result on both axes without changing the source.
  await click(long);
  await click("自动换行");
  const pane = region.locator("pre");
  const mark = code.locator("mark");
  await pane.press("Control+f");
  assert(await find.evaluate(el => el === document.activeElement));
  await find.fill("[a.b?]");
  await region.getByText("第 1 行 · 1/2").waitFor();
  assert.equal(await mark.textContent(), "[A.b?]");
  await find.dispatchEvent("keydown", { key: "Enter", isComposing: true });
  assert.equal(await mark.textContent(), "[A.b?]");
  await find.press("Enter");
  await region.getByText("第 202 行 · 2/2").waitFor();
  assert.equal(await mark.textContent(), "[a.B?]");
  assert.equal(await code.textContent(), files.get(long));
  assert(await mark.evaluate(el => {
    const box = el.closest("pre").getBoundingClientRect();
    const hit = el.getBoundingClientRect();
    return hit.top >= box.top && hit.bottom <= box.bottom && hit.left >= box.left && hit.right <= box.right;
  }));
  await find.press("Enter");
  assert.equal(await mark.textContent(), "[A.b?]");
  await find.press("Shift+Enter");
  assert.equal(await mark.textContent(), "[a.B?]");
  await click("上一处");
  assert.equal(await mark.textContent(), "[A.b?]");
  await click("下一处");
  assert.equal(await mark.textContent(), "[a.B?]");
  await find.fill("[");
  assert.equal(await mark.textContent(), "[");
  await find.fill("不存在");
  await region.getByText("无匹配", { exact: true }).waitFor();
  assert.equal(await mark.count(), 0);
  assert(await region.getByRole("button", { name: "下一处" }).isDisabled());
  await find.fill("x");
  await region.getByText("第 2 行 · 1/120600").waitFor();
  assert.equal(await mark.count(), 1);
  assert(await region.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
  await find.press("Escape");
  assert.equal(await find.inputValue(), "");
  assert.equal(await code.textContent(), files.get(long));
  await find.fill("中文");
  await click("编辑文件");
  assert.equal(await find.count(), 0);
  assert.equal(await region.getByLabel("编辑文件内容").inputValue(), files.get(long).replaceAll("\r\n", "\n"));
  await click("取消");
  assert.equal(await find.inputValue(), "");
  await click(index);
  await click("下载 ZIP");
  await region.getByRole("alert").filter({ hasText: "打包服务忙" }).waitFor();

  files.set(index, "刷新后的页面");
  await click("刷新文件");
  await code.getByText("刷新后的页面").waitFor();
  assert.equal(await region.locator("iframe").count(), 0);
  await region.getByRole("searchbox", { name: "筛选成果文件" }).fill("index");
  files.delete(index);
  await click("刷新文件");
  await click("清空筛选");
  await region.getByRole("button", { name: slow }).waitFor();
  assert.equal(await code.count(), 0);
  assert.deepEqual(errors, []);
});

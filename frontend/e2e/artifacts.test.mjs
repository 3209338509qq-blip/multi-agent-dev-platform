import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { createServer } from "vite";

test("artifact browser keeps source, clipboard and local preview scoped to their selection", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.routeWebSocket(/\/ws\/projects\//, socket => socket.onMessage(() => {}));
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "clipboard", { value: {
      writeText: () => new Promise((resolve, reject) => { window.rejectCopy = reject; }),
    } });
  });

  const index = "src/frontend/index.html";
  const source = "src/backend/" + "a".repeat(80) + ".py";
  const slow = "src/backend/delayed.py";
  const files = new Map([
    [index, '<h1>中文页面</h1><img src="/must-not-load"><script>document.title="已渲染"</script>'],
    [source, "x".repeat(600)], [slow, "迟到的响应"],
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
        return json({ path, content, size: Buffer.byteLength(content) });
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
  await click("复制代码");
  await click(index);
  await click("沙箱预览");
  await page.evaluate(() => window.rejectCopy(new Error("clipboard denied")));
  const frame = region.frameLocator("iframe");
  await frame.getByRole("heading", { name: "中文页面" }).waitFor();
  assert.equal(await frame.locator("title").textContent(), "已渲染");
  assert.equal(externalLoads, 0);
  assert.equal(await region.getByRole("alert").count(), 0);
  await click("下载 ZIP");
  await region.getByRole("alert").filter({ hasText: "打包服务忙" }).waitFor();

  files.set(index, "刷新后的页面");
  await click("刷新文件");
  await code.getByText("刷新后的页面").waitFor();
  assert.equal(await region.locator("iframe").count(), 0);
  await region.getByRole("searchbox").fill("index");
  files.delete(index);
  await click("刷新文件");
  await click("清空筛选");
  await region.getByRole("button", { name: slow }).waitFor();
  assert.equal(await code.count(), 0);
  assert.deepEqual(errors, []);
});

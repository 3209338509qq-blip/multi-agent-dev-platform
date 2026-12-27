import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { browserType } from "./browser.mjs";

test("source search pages through contextual matches and preserves the exact source", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)), server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 320, height: 740 }, colorScheme: "dark" });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  const path = "src/backend/app.py";
  const content = "标题😀 STOCK = stock\r\n" +
    Array.from({ length: 10 }, (_, n) => "stock = " + n).join("\r") +
    "\n" + "x".repeat(100000) + "Stock[0] # 最后一处";
  const size = Buffer.byteLength(content);
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "clipboard", { value: {
      writeText: async text => { window.copiedSource = text; },
    } });
  });
  await page.routeWebSocket(/\/ws\/projects\//, () => {});
  await page.route("**/api/**", route => {
    const endpoint = new URL(route.request().url()).pathname.replace("/api/projects/a", "");
    const send = json => route.fulfill({ json });
    switch (endpoint) {
      case "": return send({ id: "a", name: "库存", status: "completed", tasks: [], config: {} });
      case "/metrics": return send({ total_runs: 0 });
      case "/artifacts": return send({ files: [{ path, size }] });
      case "/artifacts/file": return send({ path, size, content, revision: "r1" });
      case "/preview/status": return send({ running: false });
      case "/runs": return send({ total: 0, items: [] });
      default: return route.fulfill({ status: 404, json: {} });
    }
  });
  await page.goto("http://127.0.0.1:" + vite.httpServer.address().port + "/#/projects/a/files");
  const files = page.getByRole("region", { name: "成果文件" });
  const button = name => files.getByRole("button", { name, exact: true });
  const find = files.getByRole("searchbox", { name: "查找文件内容" });
  const pane = files.getByLabel("文件源码");
  const list = files.getByRole("group", { name: "文件内匹配位置" });
  const hits = list.getByRole("button", { name: /第 \d+ 行/ });
  const focused = el => el.evaluate(node => document.activeElement === node);
  const fits = () => files.evaluate(el => [el, ...el.querySelectorAll(".source-find, .source-hit, .hit-header")]
    .every(node => node.scrollWidth <= node.clientWidth + 1));
  await button(path).click();
  await button("自动换行").click();
  await find.fill("stock");
  await find.dispatchEvent("keydown", { key: "ArrowDown", isComposing: true });
  assert.equal(await list.count(), 0);
  await find.press("ArrowDown");
  await list.getByText("1–5 / 13").waitFor();
  assert.equal(await hits.count(), 5);
  assert(await focused(hits.first()));
  assert.match(await hits.first().textContent(), /标题😀 STOCK = stock/);
  assert(await fits());

  // Two hits on the same line must remain separate. Keyboard navigation crosses pages.
  await page.keyboard.press("ArrowDown");
  assert(await focused(hits.nth(1)));
  await files.getByText("第 1 行 · 2/13").waitFor();
  await page.keyboard.press("PageDown");
  await list.getByText("6–10 / 13").waitFor();
  assert(await focused(hits.nth(1)));
  await page.keyboard.press("End");
  assert(await focused(hits.last()));
  assert.match(await hits.last().textContent(), /Stock\[0\] # 最后一处/);
  assert((await hits.last().textContent()).length < 120);
  await page.keyboard.press("Enter");
  assert(await focused(pane));
  assert.equal(await list.count(), 0);
  await files.getByText("第 12 行 · 13/13").waitFor();
  assert.equal(await pane.locator("mark").textContent(), "Stock");
  assert.equal(await pane.textContent(), content.replace(/\r(?!\n)/g, "\n"));
  await button("复制代码").click();
  assert.equal(await page.evaluate(() => window.copiedSource), content);

  await button("匹配列表").click();
  await button("区分大小写").click();
  await list.getByText("1–5 / 11").waitFor();
  assert.equal(await pane.locator("mark").textContent(), "stock");
  await button("下一页匹配").click();
  assert(await focused(hits.first()));
  await button("上一页匹配").click();
  await hits.nth(3).click();
  await files.getByText("第 4 行 · 4/11").waitFor();
  assert(await focused(pane));
  await pane.press("Control+f");
  await find.fill("Stock");
  await files.getByText("第 12 行 · 1/1").waitFor();
  await find.fill("STock");
  assert(await button("匹配列表").isDisabled());
  await find.fill("x");
  await find.press("ArrowDown");
  await page.keyboard.press("End");
  await list.getByText("99996–100000 / 100000").waitFor();
  assert.equal(await hits.count(), 5);
  assert(await fits());
  await page.keyboard.press("Escape");
  assert.equal(await find.inputValue(), "x");
  assert(await focused(find));
  await find.press("Escape");
  assert.equal(await find.inputValue(), "");

  await page.setViewportSize({ width: 1280, height: 900 });
  await find.fill("x".repeat(512));
  await button("匹配列表").click();
  assert(await fits());
  await find.press("Control+g");
  assert.equal(await list.count(), 0);
  await files.getByLabel("目标行号").fill("3");
  await files.getByLabel("目标行号").press("Enter");
  assert.equal(await pane.locator("mark").textContent(), "stock = 1");
  // The third logical line must start on the third visual line even after a lone CR.
  assert.equal(await pane.evaluate(pre => {
    const top = pre.querySelector("mark").getBoundingClientRect().top - pre.querySelector("code").getBoundingClientRect().top;
    return Math.round(top / parseFloat(getComputedStyle(pre).lineHeight));
  }), 2);
  assert.deepEqual(errors, []);
});

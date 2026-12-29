import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { browserType } from "./browser.mjs";

test("source line navigation validates the range and returns to the exact match", { timeout: 30000 }, async t => {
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
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const content = "第一行\r\n\r\n🔎 票号 / 票号\r" + "一行\n".repeat(10000) + "最后的内容\n";
  const path = "src/backend/booking.py", size = Buffer.byteLength(content);
  const responses = {
    "": { id: "a", name: "票务", status: "completed", tasks: [], config: {} },
    "/metrics": { total_runs: 0 },
    "/artifacts": { files: [{ path, size }] },
    "/artifacts/file": { path, size, content, revision: "v1" },
    "/preview/status": { running: false },
    "/runs": { total: 0, items: [] },
  };
  await page.routeWebSocket(/\/ws\/projects\//, () => {});
  await page.route("**/api/**", route => {
    const json = responses[new URL(route.request().url()).pathname.replace("/api/projects/a", "")];
    return json ? route.fulfill({ json }) : route.fulfill({ status: 404, json: {} });
  });
  await page.goto("http://127.0.0.1:" + vite.httpServer.address().port + "/#/projects/a/files");
  const files = page.getByRole("region", { name: "成果文件" });
  const button = name => files.getByRole("button", { name, exact: true });
  const find = files.getByLabel("查找文件内容");
  const pane = files.getByLabel("文件源码");
  const input = files.getByLabel("目标行号");
  const focused = locator => locator.evaluate(node => node === document.activeElement);
  const fits = () => files.evaluate(el => [el, ...el.querySelectorAll(".source-find, .source-jump, .source-controls")]
    .every(node => node.scrollWidth <= node.clientWidth + 1));
  const checkLine = async (line, text) => {
    await files.getByText("第 " + line + " 行 · 共 10005 行", { exact: true }).waitFor();
    assert.equal(await pane.locator("mark").textContent(), text);
    assert(await focused(pane));
    assert(await pane.evaluate(node => {
      const box = node.getBoundingClientRect(), mark = node.querySelector("mark").getBoundingClientRect();
      return mark.top >= box.top - 1 && mark.bottom <= box.bottom + 1;
    }), "line " + line + " outside preview");
    assert(await fits());
  };
  await button(path).click();
  await find.fill("票号");
  await find.press("Enter");
  await find.press("Control+g");
  assert(await focused(input));
  assert.equal(await input.inputValue(), "3");
  for (const value of ["0", "-1", "10006", "3.5", "1e3", ""]) {
    await input.fill(value);
    await input.press("Enter");
    await files.getByText("请输入 1 至 10005 的整数").waitFor();
    assert(await focused(input));
    assert.equal(await input.getAttribute("aria-invalid"), "true");
    assert.equal(await pane.locator("mark").textContent(), "票号");
    assert(await fits());
  }
  await input.press("Escape");
  assert(await focused(find));
  await files.getByText("第 3 行 · 2/2").waitFor();
  await button("跳转到行").click();
  await button("末行").click();
  await checkLine(10005, "");
  assert(await button("下一行").isDisabled());
  await pane.press("Alt+ArrowDown");
  await checkLine(10005, "");
  await button("上一行").click();
  await checkLine(10004, "最后的内容");
  await pane.press("Control+g");
  await button("首行").click();
  await checkLine(1, "第一行");
  assert(await button("上一行").isDisabled());
  await pane.press("Alt+ArrowDown");
  await checkLine(2, "");
  await button("下一行").click();
  await checkLine(3, "🔎 票号 / 票号");
  await page.setViewportSize({ width: 1280, height: 900 });
  await pane.press("Control+g");
  await input.fill("5000");
  await input.press("Enter");
  await checkLine(5000, "一行");
  await button("返回匹配").click();
  await files.getByText("第 3 行 · 2/2").waitFor();
  assert(await focused(find));
  assert.equal(await find.inputValue(), "票号");
  assert.equal(await pane.locator("mark").textContent(), "票号");
  assert.equal(await pane.textContent(), content.replace(/\r(?!\n)/g, "\n"));
  assert.deepEqual(errors, []);
});

import assert from "node:assert/strict";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { browserType, nextControlKey } from "./browser.mjs";
import { createServer } from "vite";

test("quality reports validate evidence and isolate review filters and source targets", { timeout: 30000 }, async t => {
  // Mount just this panel. Keep the callback observable without fetching any project files.
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)), envFile: false,
    // This fixture adds a plugin and therefore has a different optimizer hash.
    // Reusing the app cache invalidates dependency URLs in other open pages.
    cacheDir: "node_modules/.vite-quality-" + browserType.name(),
    server: { host: "127.0.0.1", port: 0 },
    plugins: [{ name: "quality-fixture", transformIndexHtml: { order: "pre", handler: () => `
      <main id="root" class="workspace"></main>
      <script type="module">
        import { createElement } from "react";
        import { createRoot } from "react-dom/client";
        import "/src/index.css";
        import QualityPanel from "/src/pages/QualityPanel";
        window.calls = [];
        createRoot(document.getElementById("root")).render(createElement(QualityPanel, {
          projectId: "fixture", tasks: window.tasks, onLocate: (path, line) => window.calls.push([path, line])
        }));
      </script>` } }],
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 320, height: 740 }, hasTouch: true, colorScheme: "dark" });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.setDefaultTimeout(5000);
  const report = { passed: 3, failed: 0, skipped: 1, total: 4, report_valid: true, smoke_only: false };
  const testTask = (id, data, status = "success") => ({
    id, title: id, agent_role: "test", status, output_data: { ...report, ...data },
  });
  const reviewTask = (id, issues) => ({
    id, title: id, agent_role: "review", status: "failed", output_data: { issues, verdict: "REQUEST_CHANGES" },
  });
  const invalid = ["../secrets", "/tmp/file", "C:\\file", "src//empty", "src/.env", "https://example.com"];
  await page.addInitScript(tasks => { window.tasks = tasks; }, [
    testTask("有效报告", {}), testTask("报告失效", { report_valid: false }),
    testTask("计数矛盾", { total: 5 }), testTask("基础检查", { smoke_only: true }),
    testTask("未运行", {}, "blocked"), testTask("正在重试", {}, "retrying"),
    reviewTask("第一轮", [
      { severity: "HIGH", file: "backend/app.py", line: "L12–L15", description: "余额异常", suggestion: "增加校验" },
      { severity: "medium", file: "src/frontend/index.html", line: 4, description: "键盘操作" },
      { severity: "low", file: "./frontend/main.js", line: "8-2", description: "样式" },
      ...invalid.map(file => ({ file, severity: "other" })),
      null, "<img src=x>", { severity: "未知".repeat(100), description: "x".repeat(500) },
    ]),
    reviewTask("第二轮", [{ severity: "low", description: "不跟随第一轮筛选" }]),
    reviewTask("多文件", Array.from({ length: 35 }, (_, i) => ({
      file: i === 0 ? "frontend/" + "a".repeat(200) + ".js" : i % 2 ? "./backend/api.py" : "src/backend/api.py",
      line: i + 1, severity: i % 3 ? "medium" : "high", description: "检查 [余额] " + i, suggestion: "保留快照",
    }))),
  ]);
  await page.goto("http://127.0.0.1:" + vite.httpServer.address().port);
  const panel = page.getByRole("region", { name: "质量报告" });
  await panel.getByText("通过 3", { exact: true }).waitFor();
  assert.equal(await panel.getByText("测试报告缺失或无效。").count(), 2);
  await panel.getByText("已阻塞", { exact: true }).waitFor();
  await panel.getByText(/仅执行基础检查/).waitFor();
  const first = panel.locator(".quality-result", { has: page.getByText("第一轮", { exact: true }) });
  const filter = name => first.getByRole("button", { name, exact: true });
  const search = first.getByRole("searchbox", { name: "搜索审查问题" });
  const high = filter("高 1");
  await high.press("Enter");
  assert.equal(await high.getAttribute("aria-pressed"), "true");
  await page.keyboard.press(nextControlKey);
  assert(await filter("中 1").evaluate(el => el === document.activeElement));
  for (const term of [" APP.PY ", "余额", "校验"]) {
    await search.fill(term);
    assert.equal(await first.getByRole("listitem").count(), 1);
  }
  await search.fill("键盘操作");
  await first.getByText("没有匹配的问题").waitFor();
  await panel.getByText("查看问题（1）", { exact: true }).click();
  await panel.getByText("不跟随第一轮筛选").waitFor();
  await filter("清空筛选").press("Enter");
  assert.equal(await search.inputValue(), "");
  assert(await search.evaluate(el => el === document.activeElement));
  assert.equal(await first.getByRole("listitem").count(), 12);
  assert.equal(await first.locator("img").count(), 0);
  const locate = first.getByRole("button", { name: /查看源码/ });
  assert.equal(await locate.count(), 3);
  for (const button of await locate.all()) await button.press("Enter");
  assert.deepEqual(await page.evaluate(() => window.calls), [
    ["src/backend/app.py", 12], ["src/frontend/index.html", 4], ["src/frontend/main.js", undefined],
  ]);
  const many = panel.locator(".quality-result", { has: page.getByText("多文件", { exact: true }) });
  await many.getByText("查看问题（35）").click();
  const scope = many.getByRole("combobox", { name: "按文件筛选审查问题" });
  const box = many.getByRole("searchbox");
  const rows = many.getByRole("listitem");
  assert.equal(await scope.locator("option").count(), 3);
  await scope.selectOption("src/backend/api.py");
  await box.fill("[余额]  保留快照  API.PY");
  assert.equal(await rows.count(), 16);
  assert.equal(await rows.first().locator("mark").count(), 3);
  await box.press("PageDown");
  await many.getByText("匹配 34 / 35 项 · 第 2 / 3 页").waitFor();
  await box.press("PageUp");
  await many.getByText(/第 1 \/ 3 页/).waitFor();
  await many.getByRole("button", { name: "下一页" }).press("Enter");
  assert(await rows.first().evaluate(node => node === document.activeElement && node.value === 18));
  await page.keyboard.press("Escape");
  assert(await box.evaluate(node => node === document.activeElement));
  await box.press("PageDown");
  await box.press("Enter");
  assert.equal(await rows.count(), 2);
  assert(await rows.first().evaluate(node => node === document.activeElement && node.value === 34));
  await page.keyboard.press(nextControlKey);
  await page.keyboard.press("Enter");
  assert.deepEqual(await page.evaluate(() => window.calls.at(-1)), ["src/backend/api.py", 34]);
  await many.getByRole("button", { name: "高 12" }).click();
  assert.equal(await rows.count(), 11);
  await many.getByRole("button", { name: "清空筛选" }).click();
  assert.equal(await scope.inputValue(), "");
  assert.equal(await first.getByRole("listitem").count(), 12);
  for (const width of [320, 390, 768, 1280]) {
    await page.setViewportSize({ width, height: 800 });
    await page.emulateMedia({ colorScheme: width === 320 ? "dark" : "light" });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert(await panel.evaluate(el => el.scrollWidth <= el.clientWidth));
    if (width <= 390) assert(await first.locator("button").evaluateAll(
      buttons => buttons.every(button => button.offsetHeight >= 44)));
  }
  if (process.env.MADP_E2E_EVIDENCE_DIR) {
    await many.getByText("查看问题（35）").click();
    await high.click();
    await panel.screenshot({ path: join(process.env.MADP_E2E_EVIDENCE_DIR, "quality-triage.png") });
  }
  assert.deepEqual(errors, []);
});

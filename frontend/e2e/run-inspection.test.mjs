import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { browserType } from "./browser.mjs";

const term = "e.[5]+";
const trace = "首行消息\n" + ("轨道🚄İ".repeat(26) + "\n").repeat(90) +
  "上一层 E.[5]+ 重试\n" + "后续".repeat(90) + "\n底部原因 e.[5]+ 库存不符";
const attempt = (id, error = null, status = error ? "failed" : "success") => ({
  id, task_id: "t1", agent_role: "backend", status, model: "model-" + id,
  started_at: "2026-10-09T09:00:00Z", duration_ms: 1400, error,
});

test("run diagnostics stay local and reveal exact error text in the correct attempt", { timeout: 30000 }, async t => {
  const server = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)), envFile: false,
    server: { host: "127.0.0.1", port: 0, hmr: false, watch: null },
  });
  t.after(() => server.close());
  await server.listen();
  const base = "http://127.0.0.1:" + server.httpServer.address().port + "/#/projects/";
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 320, height: 705 }, colorScheme: "dark" });
  page.setDefaultTimeout(5000);
  const errors = [], calls = [];
  const delayed = Promise.withResolvers();
  t.after(() => delayed.resolve());
  let rows = [
    attempt("early", "短诊断 E.[5]+ 网络中断"), ...Array.from({ length: 8 }, (_, i) => attempt("ok-" + i)),
    attempt("last", trace, "timeout"), attempt("late", "次页错误 " + term),
  ];
  page.on("pageerror", e => errors.push(e.message));
  await page.routeWebSocket(/\/ws\/projects\//, () => {});
  await page.route("**/api/**", async route => {
    const url = new URL(route.request().url());
    const [, id, endpoint] = url.pathname.match(/^\/api\/projects\/(\w+)(.*)$/) ?? [];
    const send = json => route.fulfill({ json });
    switch (endpoint) {
      case "": return send({ id, name: id, status: "completed", config: {},
        tasks: [{ id: "t1", title: "校验车次与余票", agent_role: "backend", dependency_ids: [], status: "failed" }] });
      case "/metrics": return send({ total_runs: 0 });
      case "/artifacts": return send({ files: [] });
      case "/preview/status": return send({ running: false });
      case "/runs": {
        const { status, offset, limit } = Object.fromEntries(url.searchParams);
        calls.push(url.search);
        if (status === "failed") await delayed.promise;
        const list = id === "other" ? [attempt("other", "独立项目")] :
          rows.filter(row => !status || row.status === status);
        return send({ total: list.length, items: list.slice(+offset, +offset + +limit) });
      }
      default: return route.fulfill({ status: 404, json: {} });
    }
  });

  await page.goto(base + "a/runs");
  const history = page.getByRole("region", { name: "运行记录" });
  const field = history.getByRole("searchbox", { name: "查找本页错误" });
  const finder = history.getByRole("search", { name: "本页错误查找" });
  const button = name => history.getByRole("button", { name, exact: true });
  const article = id => history.getByRole("article").filter({ hasText: "model-" + id });
  const focused = locator => locator.evaluate(n => document.activeElement === n);
  const marker = history.locator("article mark");
  await field.waitFor();
  const before = calls.length;
  await field.fill(term);
  await finder.getByText("1 / 3").waitFor();
  assert.equal(await finder.locator("mark").innerText(), "E.[5]+");
  assert.equal(await history.locator("details[open]").count(), 0);
  await field.press("ArrowUp");
  await finder.getByText("3 / 3").waitFor();
  await finder.getByText("第 10 条 · 校验车次与余票").waitFor();
  await finder.getByText(/底部原因/).waitFor();
  assert.doesNotMatch(await finder.innerText(), /后续|\uFFFD/);
  await field.dispatchEvent("keydown", { key: "Enter", isComposing: true });
  assert.equal(await marker.count(), 0);
  const evidence = process.env.MADP_E2E_EVIDENCE_DIR;
  if (evidence) await mkdir(evidence, { recursive: true });
  for (const width of [390, 641, 940, 1440, 320]) {
    await page.setViewportSize({ width, height: 705 });
    assert(await history.evaluate(n => n.scrollWidth <= n.clientWidth && n.getBoundingClientRect().right <= innerWidth));
    if (width < 600) assert(await finder.locator("button,input").evaluateAll(nodes =>
      nodes.every(n => n.getBoundingClientRect().height >= 44)));
    if (evidence && [320, 1440].includes(width)) {
      await finder.screenshot({ path: join(evidence, "run-finder-" + width + ".png") });
    }
  }
  await field.press("Enter");
  await article("last").locator("details[open] mark").waitFor();
  assert.equal(await marker.innerText(), term);
  assert(await focused(marker));
  assert.equal(await article("last").locator("details p").textContent(), trace);
  assert(await marker.evaluate(n => {
    const r = n.getBoundingClientRect(), p = n.parentElement.getBoundingClientRect();
    return r.top >= Math.max(0, p.top - 1) && r.bottom <= Math.min(innerHeight, p.bottom + 1);
  }), "Long, folded trace scrolled to its last occurrence");
  await marker.press("Escape");
  assert(await focused(field));
  await button("下一处错误匹配").click();
  await button("定位原文").click();
  await article("early").locator("mark").waitFor();
  await button("返回查找").click();
  assert(await focused(field));
  await field.fill("没有的错误");
  await finder.getByText("本页无匹配").waitFor();
  assert.equal(await marker.count(), 0);
  assert.equal(await history.getByRole("article").count(), 10);
  assert.equal(calls.length, before);
  assert.equal(page.url(), base + "a/runs");

  await field.fill(term);
  await field.press("ArrowDown");
  await field.press("Enter");
  assert.equal(await marker.innerText(), "E.[5]+");
  await button("返回查找").click();
  rows = [attempt("start", term), rows[9], ...rows.slice(0, 9), ...rows.slice(10)];
  await button("刷新记录").click();
  await article("start").waitFor();
  await finder.getByText("第 2 条 · 校验车次与余票").waitFor();
  assert.equal(await article("last").locator("mark").innerText(), "E.[5]+");
  assert(!await focused(marker), "A refresh should not steal focus");
  await button("下一页").click();
  await article("ok-7").waitFor();
  assert.equal(await field.inputValue(), "");
  assert.equal(await marker.count(), 0);
  await field.fill(term);
  await finder.getByText(/次页错误/).waitFor();
  await field.press("Escape");
  assert.equal(await field.inputValue(), "");
  const paused = page.waitForRequest("**/runs?*status=failed");
  await field.fill(term);
  await button("失败").click();
  const pending = await paused;
  const aborted = page.waitForEvent("requestfailed", r => r === pending);
  await page.goto(base + "other/runs");
  await article("other").waitFor();
  delayed.resolve();
  await aborted;
  assert.equal(await field.inputValue(), "");
  assert.equal(await history.getByRole("article").count(), 1);
  assert.equal(await history.getByText(/库存不符/).count(), 0);
  assert.deepEqual(errors, []);
});

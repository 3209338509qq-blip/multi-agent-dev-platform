import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { browserType } from "./browser.mjs";
import { createServer } from "vite";

test("event windows stay put across updates, round filters and task navigation", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    envFile: false,
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, reducedMotion: "reduce" });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  const tasks = ["backend", "frontend"].map(id => ({
    id, agent_role: id, title: id, status: "running", dependency_ids: [], retry_count: 0, max_retries: 2,
  }));
  await page.route("**/api/**", route => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/projects/a") return route.fulfill({
      json: { id: "a", name: "物流", status: "coding", config: {}, tasks },
    });
    if (path.endsWith("/metrics")) return route.fulfill({ json: { total_runs: 0 } });
    if (path.endsWith("/artifacts")) return route.fulfill({ json: { files: [] } });
    if (path.endsWith("/preview/status")) return route.fulfill({ json: { running: false } });
    return route.fulfill({ status: 404, json: {} });
  });
  let socket;
  await page.routeWebSocket(/\/ws\/projects\//, ws => { socket = ws; });
  await page.goto("http://127.0.0.1:" + vite.httpServer.address().port + "/#/projects/a", { timeout: 15000 });
  await page.getByText(/实时同步/).waitFor();
  const send = (seq, type, task_id, error) => socket.send(JSON.stringify({
    seq, type, task_id, payload: { error }, ts: "2026-06-30T12:00:00Z",
  }));
  send(1, "project_created");
  send(2, "project_cancelled");
  send(3, "project_completed");
  send(4, "project_started");
  send(5, "agent_failed", "backend", "历史异常");
  send(6, "task_started", "frontend");
  send(7, "project_started");
  send(8, "agent_failed", "frontend", "超时");
  send(9, "task_failed", "backend", "库存异常");
  send(10, "task_blocked", "frontend");
  send(11, "project_failed");
  send(12, "project_updated");
  send(13, "project_started");
  for (let i = 14; i <= 1013; i++) send(i, "task_started", "backend");

  const button = name => page.getByRole("button", { name, exact: true });
  const log = page.getByRole("log", { name: "实时事件" });
  const ids = () => log.locator("[data-event-seq]").evaluateAll(rows => rows.map(row => +row.dataset.eventSeq));
  const latest = button("回到最新事件 ↓");
  const round = page.getByRole("combobox", { name: "事件轮次" });
  const search = page.getByRole("searchbox", { name: "筛选事件类型" });
  const seqs = (from, n = 100) => Array.from({ length: n }, (_, i) => i + from);
  await log.locator('[data-event-seq="1013"]').waitFor();
  assert.deepEqual(await ids(), seqs(914));
  await log.focus();
  await page.keyboard.press("Home");
  await latest.waitFor();
  await page.waitForFunction(() => document.querySelector(".event-log").scrollTop === 0);
  await log.press("End");
  await latest.waitFor({ state: "hidden" });
  assert(await log.evaluate(el => el.scrollTop + el.clientHeight >= el.scrollHeight - 1));
  await log.press("Home");
  await latest.waitFor();
  send(1014, "agent_completed", "frontend");
  await page.getByText(/实时同步 · 1014 条/).waitFor();
  await page.getByText("正在回看 · 后续 1 条").waitFor();
  assert.equal(await log.getAttribute("aria-live"), "off");
  assert.deepEqual(await ids(), seqs(914));
  assert.equal(await log.evaluate(el => el.scrollTop), 0);
  await button("更早事件").press("Enter");
  assert.deepEqual(await ids(), seqs(814));
  assert(await log.evaluate(el => document.activeElement === el));
  await log.evaluate(el => { el.scrollTop = 184; });
  await button("交付记录").click();
  send(1015, "project_completed");
  await button("任务协作").click();
  await page.getByText(/实时同步 · 1015 条/).waitFor();
  assert.deepEqual(await ids(), seqs(814));
  assert.equal(await log.evaluate(el => el.scrollTop), 184);
  await button("后续事件").click();
  assert.deepEqual(await ids(), seqs(914));
  await button("后续事件").click();
  assert.deepEqual(await ids(), [1014, 1015]);
  await latest.click();
  assert.deepEqual(await ids(), seqs(916));
  assert.equal(await log.getAttribute("aria-live"), "polite");
  assert(await log.evaluate(el => el.scrollTop + el.clientHeight >= el.scrollHeight - 1));

  await search.fill("历史异常");
  assert.deepEqual(await ids(), [5], "search includes events outside the visible window");
  assert.equal(await log.locator("p mark").textContent(), "历史异常");
  await search.clear();
  for (const [value, expected] of [["2", [2]], ["3", [3]], ["4", [4, 5, 6]], ["7", seqs(7, 5)]]) {
    await round.selectOption(value);
    assert.deepEqual(await ids(), expected);
  }
  assert.match(await round.locator("option:checked").innerText(), /第 3 次运行 · 失败/);
  await button("前端开发 ›").click();
  await button("只看失败与阻塞").click();
  await search.fill("FrOnTend");
  assert.deepEqual(await ids(), [8, 10]);
  assert.deepEqual(await log.locator("code mark").allTextContents(), ["frontend", "frontend"]);
  await button("交付记录").click();
  await button("任务协作").click();
  assert.equal(await round.inputValue(), "7");
  assert.deepEqual(await ids(), [8, 10]);
  await search.fill("库存异常");
  await log.getByText("没有匹配的事件").waitFor();
  await button("清除事件筛选").click();
  assert(await search.evaluate(el => document.activeElement === el));
  assert.deepEqual(await ids(), [6, 8, 10, 1014], "clearing the event filter leaves the task selection intact");
  await button("取消筛选").click();
  await round.selectOption("13");
  for (const width of [320, 390, 768, 834, 1280]) {
    await page.setViewportSize({ width, height: 810 });
    await page.emulateMedia({ colorScheme: width < 768 ? "dark" : "light" });
    assert(await page.locator(".event-stream").evaluate(el =>
      el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth), "overflow at " + width);
    assert.deepEqual(await ids(), seqs(916));
  }

  // Pause even a one-row result where there is no scrollbar. Search the same
  // point in time across filters while a different tab receives new events.
  await round.selectOption("");
  await search.fill("超时");
  assert.deepEqual(await ids(), [8]);
  await button("暂停跟随").press("Enter");
  assert.equal(await log.getAttribute("aria-live"), "off");
  send(1016, "project_started");
  send(1017, "agent_failed", "backend", "İ 超时 ERR[0].* " + "x".repeat(5000));
  await page.getByText("已暂停跟随 · 共新增 2 条").waitFor();
  assert.deepEqual(await ids(), [8]);
  await button("交付记录").click();
  send(1018, "agent_failed", "frontend", "超时 err0");
  await button("任务协作").click();
  await page.getByText("已暂停跟随 · 共新增 3 条").waitFor();
  assert.equal(await round.locator('option[value="1016"]').count(), 0);
  await button("清除事件筛选").click();
  assert.deepEqual(await ids(), seqs(916));
  await search.fill("err[0].*");
  await log.getByText("没有匹配的事件").waitFor();
  await latest.press("Enter");
  await log.locator('[data-event-seq="1017"]').waitFor();
  assert.deepEqual(await ids(), [1017], "resume preserves literal case-insensitive search");
  assert.equal(await log.locator("p mark").textContent(), "ERR[0].*");
  const hitVisible = () => log.evaluate(el => {
    const hit = el.querySelector("p mark").getBoundingClientRect(), box = el.getBoundingClientRect();
    return el.scrollHeight > el.clientHeight && hit.top >= box.top && hit.bottom <= box.bottom;
  });
  assert(await hitVisible(), "a long traceback should reveal its matching text without pausing follow");
  assert.equal(await log.getAttribute("aria-live"), "polite");
  assert(await log.evaluate(el => document.activeElement === el));
  await button("暂停跟随").click();
  await button("交付记录").click();
  send(1019, "agent_failed", "frontend", "err[0].*");
  await button("任务协作").click();
  await page.getByText("已暂停跟随 · 共新增 1 条").waitFor();
  assert(await hitVisible(), "returning to a paused long traceback should preserve the hit");
  for (const width of [320, 390, 834]) {
    await page.setViewportSize({ width, height: 720 });
    assert(await page.locator(".event-stream").evaluate(el =>
      el.scrollWidth <= el.clientWidth && el.querySelector(".event-log").scrollWidth <=
      el.querySelector(".event-log").clientWidth), "long message overflow at " + width);
  }
  await latest.click();
  await log.locator('[data-event-seq="1019"]').waitFor();
  assert.deepEqual(await ids(), [1017, 1019]);
  assert.deepEqual(errors, []);
});

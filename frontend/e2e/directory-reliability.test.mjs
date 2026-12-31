import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { workbenchOrigin } from "./workbench.mjs";
import { browserType } from "./browser.mjs";

let browser;
before(async () => {
  browser = await browserType.launch();
});
after(async () => {
  await browser?.close();
});

function result(name) {
  return {
    total: 1, active: 0, failed: 0, completed: 1, page: 1, matched: 1,
    items: [{ id: "a", name, status: "completed", requirement: "统计库存",
      updated_at: "2026-01-01T00:00:00Z", task_count: 7, completed_tasks: 7 }],
  };
}

async function open(t, reply) {
  const page = await browser.newPage({ viewport: { width: 360, height: 780 } });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  t.after(async () => { await page.close(); assert.deepEqual(errors, []); });
  await page.route("**/api/**", route => {
    if (!route.request().url().endsWith("/api/projects/search")) return route.abort();
    return reply(route, route.request().postDataJSON());
  });
  await page.goto(await workbenchOrigin(t));
  await page.getByRole("article", { name: "仓库" }).waitFor();
  return page;
}

test("directory waits for IME confirmation and does not revive an older matching query", async t => {
  const queries = [];
  const gate = Promise.withResolvers();
  t.after(() => gate.resolve());
  const page = await open(t, async (route, { query }) => {
    queries.push(query);
    const repeated = query === "仓" && queries.filter(word => word === query).length > 1;
    if (repeated) await gate.promise;
    return route.fulfill({ json: result(repeated ? "仓位" : "仓库") });
  });
  const search = page.getByRole("searchbox", { name: "搜索项目" });
  await search.focus();
  await search.dispatchEvent("compositionstart");
  await search.fill("cang");
  // Keep an uncommitted candidate longer than the directory debounce.
  await page.evaluate(() => new Promise(resolve => setTimeout(resolve, 350)));
  assert(!queries.includes("cang"));
  await search.fill("仓");
  await search.dispatchEvent("compositionend");
  await page.getByText("匹配 1 / 1 个项目").waitFor();
  await search.fill("另一个");
  const next = page.waitForRequest(req => req.url().endsWith("/projects/search") && req.postDataJSON().query === "仓");
  await search.fill("仓");
  await next;
  assert.equal(await page.getByRole("article").count(), 0);
  gate.resolve();
  await page.getByRole("article", { name: "仓位" }).waitFor();
  assert.equal(await search.inputValue(), "仓");
  const names = page.getByRole("checkbox", { name: "仅搜名称" });
  await names.check();
  await search.focus();
  await search.dispatchEvent("compositionstart");
  await search.fill("");
  await search.fill("新");
  const committed = page.waitForRequest(req => req.url().endsWith("/projects/search") && req.postDataJSON().query === "新");
  await search.dispatchEvent("compositionend");
  assert.equal((await committed).postDataJSON().scope, "name");
  assert(await names.isChecked());
});

test("directory keeps stale warnings during retry and reconnects without waiting for a poll", async t => {
  let mode = "initial";
  let retryRequests = 0;
  const gate = Promise.withResolvers();
  t.after(() => gate.resolve());
  const page = await open(t, async route => {
    if (mode === "initial") return route.fulfill({ json: result("仓库") });
    if (mode === "failed") return route.fulfill({ status: 503, json: { detail: "维护中" } });
    if (mode === "retry") {
      retryRequests++;
      await gate.promise;
      return route.fulfill({ status: 503, json: { detail: "仍未恢复" } });
    }
    return route.fulfill({ json: result("已恢复") });
  });
  mode = "failed";
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  const warning = page.getByRole("alert").filter({ hasText: "当前显示上次加载的结果" });
  await warning.waitFor();
  mode = "retry";
  const retry = page.waitForRequest("**/api/projects/search");
  await warning.getByRole("button", { name: "重试" }).click();
  await retry;
  assert(await warning.isVisible());
  assert(await page.getByRole("article", { name: "仓库" }).isVisible());
  assert(await warning.getByRole("button", { name: "正在重试…" }).isDisabled());
  await page.evaluate(() => {
    window.dispatchEvent(new Event("focus"));
    document.dispatchEvent(new Event("visibilitychange"));
  });
  gate.resolve();
  await warning.filter({ hasText: "仍未恢复" }).waitFor();
  assert.equal(retryRequests, 1);
  mode = "online";
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await page.getByRole("article", { name: "已恢复" }).waitFor();
  assert(!await warning.isVisible());
});

test("malformed search responses are recoverable in both directory and palette", async t => {
  let broken = false;
  const page = await open(t, (route, { scope }) => {
    const data = result("仓库");
    if (broken) data.items = scope === "name" ? [null] : {};
    return route.fulfill({ json: data });
  });
  broken = true;
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await page.getByRole("alert").filter({ hasText: "当前显示上次加载的结果" }).waitFor();
  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog", { name: "快捷命令面板" });
  await dialog.getByText("项目搜索暂不可用").waitFor();
  broken = false;
  await dialog.getByRole("button", { name: "重试" }).click();
  await dialog.getByRole("option", { name: /仓库/ }).waitFor();
  await page.keyboard.press("Escape");
  await page.getByRole("alert").getByRole("button", { name: "重试" }).click();
  await page.getByRole("alert").waitFor({ state: "detached" });
});

test("palette retries the same query and page even with short project summaries", async t => {
  const searches = [];
  const page = await open(t, (route, { scope, query, page = 1 }) => {
    if (scope !== "name" || !query) return route.fulfill({ json: result("仓库") });
    searches.push([query, page]);
    const items = Array.from({ length: 13 }, (_, i) => ({
      id: "legacy-" + i, name: "库房 " + (i + 1), status: "completed",
    }));
    return route.fulfill({ json: {
      page, matched: 13, items: searches.length === 2 ? [null] : items.slice((page - 1) * 12, page * 12),
    } });
  });
  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog", { name: "快捷命令面板" });
  const field = dialog.getByLabel("搜索命令或项目");
  await field.fill("库房");
  await dialog.getByText("项目 1 / 2 页").waitFor();
  await field.press("PageDown");
  await dialog.getByText("项目搜索暂不可用").waitFor();
  await field.press("Enter");
  assert(await dialog.isVisible());
  await dialog.getByRole("button", { name: "重试" }).click();
  await dialog.getByRole("option", { selected: true, name: /库房 13/ }).waitFor();
  assert.deepEqual(searches, [["库房", 1], ["库房", 2], ["库房", 2]]);
  assert.equal(await field.inputValue(), "库房");
});

test("a stationary pointer cannot override keyboard selection when the command list scrolls", async t => {
  const page = await open(t, (route, { scope }) => {
    if (scope !== "name") return route.fulfill({ json: result("仓库") });
    return route.fulfill({ json: {
      matched: 12, page: 1,
      items: Array.from({ length: 12 }, (_, i) => ({ id: String(i), name: "库房 " + (i + 1), status: "completed" })),
    } });
  });
  await page.setViewportSize({ width: 360, height: 620 });
  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog", { name: "快捷命令面板" });
  const search = dialog.getByLabel("搜索命令或项目");
  const selected = dialog.getByRole("option", { selected: true });
  const penultimate = dialog.getByRole("option", { name: /库房 11/ });
  await penultimate.waitFor();
  await search.press("End");
  await selected.filter({ hasText: "库房 12" }).waitFor();
  const box = await penultimate.boundingBox();
  const x = Math.floor(box.x + box.width / 2), y = Math.floor(box.y + box.height / 2);
  await search.press("Home");
  await page.mouse.move(x, y);
  await search.press("End");
  // Reproduce WebKit's extra event over the option now underneath the same pointer.
  await penultimate.dispatchEvent("mousemove", { clientX: x, clientY: y });
  assert.match(await selected.innerText(), /库房 12/);
  await page.mouse.move(x + 5, y);
  await selected.filter({ hasText: "库房 11" }).waitFor();
  assert.equal(await search.getAttribute("aria-activedescendant"), await penultimate.getAttribute("id"));
});

import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { browserType } from "./browser.mjs";

const term = "退货[SKU+%_]";
const paragraph = "📚同一单号重试不能重复扣减，未发货整单回滚。".repeat(120);
const requirement = "İ\n" + paragraph + "\n退货[sku+%_] 拒绝超退\n" + paragraph + "\n" + term;
const projects = [
  { id: "order", name: "订单履约", requirement },
  { id: "by-name", name: term + " 查询", requirement },
].map(p => ({ ...p, status: "completed", completed_tasks: 7, task_count: 7, updated_at: "2026-12-20T08:10:00Z" }));

async function directory(t, brief = requirement) {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)), envFile: false,
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 320, height: 740 }, colorScheme: "dark" });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.addInitScript(() => Object.defineProperty(navigator, "clipboard", {
    value: { writeText: async value => { window.copied = value; } },
  }));
  await page.routeWebSocket(/\/ws\/projects\//, () => {});
  await page.route("**/api/**", route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const send = json => route.fulfill({ json });
    if (path === "/api/projects/search") {
      const { query, include_match, scope } = request.postDataJSON();
      const items = projects.filter(p => !query || scope !== "name" || p.name.includes(query))
        .map(p => ({
          ...p, requirement: p.requirement.slice(0, 160),
          match_excerpt: include_match && !p.name.includes(query) ? "拒绝重复记账，退货[sku+%_] 拒绝超退" : undefined,
        }));
      return send({ total: 2, matched: items.length, active: 0, failed: 0, completed: 2, page: 1, items });
    }
    const project = projects.find(p => path === "/api/projects/" + p.id);
    if (project) return send({ ...project, requirement: brief, tasks: [], config: {} });
    if (path === "/api/skills") return send([]);
    if (path.endsWith("/metrics")) return send({ total_runs: 0 });
    if (path.endsWith("/artifacts")) return send({ files: [] });
    if (path.endsWith("/preview/status")) return send({ running: false });
    if (path.endsWith("/runs")) return send({ total: 0, items: [] });
    return route.fulfill({ status: 404, json: {} });
  });
  const base = "http://127.0.0.1:" + vite.httpServer.address().port + "/";
  await page.goto(base);
  const search = page.getByRole("searchbox", { name: "搜索项目" });
  const card = page.getByRole("article", { name: "订单履约" });
  const reader = page.getByRole("search", { name: "需求查找" });
  const button = name => page.getByRole("button", { name, exact: true });
  await search.fill("  " + term + "  ");
  await card.locator("mark").waitFor();
  return { page, base, errors, search, card, reader, button };
}

test("late directory hit opens the full requirement and moves between literal matches", { timeout: 30000 }, async t => {
  const { page, base, errors, card, reader, button } = await directory(t);
  assert.equal(await card.locator("mark").textContent(), "退货[sku+%_]");
  assert.match(await card.innerText(), /拒绝超退/);
  await card.getByRole("button").press("Enter");
  const query = reader.getByRole("searchbox", { name: "查找需求内容" });
  const brief = page.locator("#project-brief");
  const marker = brief.locator("mark");
  const visibleMatch = () => page.waitForFunction(() => {
    const hit = document.querySelector("#project-brief mark");
    if (!hit) return false;
    const pane = hit.parentElement.getBoundingClientRect();
    const rect = hit.getBoundingClientRect();
    return rect.top >= pane.top && rect.bottom <= pane.bottom;
  });
  assert.equal(await query.inputValue(), term);
  assert.equal(page.url(), base + "#/projects/order");
  assert(!await page.evaluate(q => JSON.stringify([localStorage, sessionStorage, history.state]).includes(q), term));
  assert.equal(await marker.textContent(), "退货[sku+%_]");
  await visibleMatch();
  assert(await brief.evaluate(pane => pane.scrollTop > 0));
  assert.equal(await brief.textContent(), requirement);
  await query.dispatchEvent("keydown", { key: "Enter", isComposing: true });
  await query.dispatchEvent("keydown", { key: "Escape", isComposing: true });
  await reader.getByText("1 / 2").waitFor();
  await query.press("Shift+Enter");
  await reader.getByText("2 / 2").waitFor();
  assert.equal(await marker.textContent(), term);
  await visibleMatch();
  await query.press("Enter");
  await reader.getByText("1 / 2").waitFor();
  await button("下一处需求匹配").click();
  await button("上一处需求匹配").click();
  assert.equal(await marker.textContent(), "退货[sku+%_]");
  await button("复制需求").click();
  await page.getByText("已复制完整需求").waitFor();
  assert.equal(await page.evaluate(() => window.copied), requirement);
  await query.fill("未匹配");
  await reader.getByText("无匹配").waitFor();
  assert.equal(await marker.count(), 0);
  assert(await button("上一处需求匹配").isDisabled());
  await query.fill("拒绝超退");
  await reader.getByText("1 / 1").waitFor();
  await visibleMatch();
  await query.press("Escape");
  await page.waitForFunction(() => document.activeElement.textContent.trim() === "查找需求");
  assert.equal(await brief.getAttribute("data-folded"), "true");
  await button("查找需求").click();
  assert.equal(await query.inputValue(), "拒绝超退");
  await visibleMatch();
  for (const width of [320, 390, 681, 768, 1280]) {
    await page.setViewportSize({ width, height: 800 });
    assert(await reader.evaluate(node => document.documentElement.scrollWidth <= innerWidth &&
      node.scrollWidth <= node.clientWidth + 1), "reader fits " + width);
    await visibleMatch();
  }
  await page.reload();
  await button("查找需求").waitFor();
  assert.equal(await reader.count(), 0);
  assert.deepEqual(errors, []);
});

test("name matches, cancelled draft navigation and direct links never inherit a requirement query",
  { timeout: 30000 }, async t => {
    const { page, base, errors, search, card, reader, button } = await directory(t);
    await page.getByRole("article", { name: projects[1].name }).getByRole("button").click();
    await button("查找需求").waitFor();
    assert.equal(await reader.count(), 0);
    await page.goBack();
    await card.locator("mark").waitFor();
    assert.equal((await search.inputValue()).trim(), term);
    await button("新建项目").click();
    const draft = page.locator("#project-requirement");
    await draft.fill("密码：仅测试禁止暂存");
    await page.getByText(/未保存草稿/).waitFor();
    const dismissed = page.waitForEvent("dialog").then(async dialog => {
      assert.equal(dialog.type(), "confirm");
      await dialog.dismiss();
    });
    await card.getByRole("button").click();
    await dismissed;
    await page.waitForURL(base);
    assert.equal(await draft.inputValue(), "密码：仅测试禁止暂存");
    page.once("dialog", dialog => dialog.accept());
    await card.getByRole("link", { name: /成果文件/ }).click();
    await page.getByRole("region", { name: "成果文件" }).waitFor();
    assert.equal(await reader.count(), 0);
    await button("查找需求").click();
    assert.equal(await reader.getByRole("searchbox").inputValue(), "");
    assert.deepEqual(errors, []);
  });

test("jump from the endpoint index to a late route without exposing parameters", async t => {
  const brief = requirement + "\nGET /api/rentals/log\n" + paragraph + "\nGET /api/rentals?private=yes\nGET /api/rentals";
  const { page, base, errors, card, reader, button } = await directory(t, brief);
  await card.getByRole("button").click();
  await button("接口定位 · 2").click();
  const group = page.getByRole("group", { name: "需求中的接口" });
  assert.doesNotMatch(await group.innerText(), /private/);
  await button("定位 GET /api/rentals").press("Enter");
  await reader.getByText("2 / 3").waitFor();
  const query = reader.getByRole("searchbox");
  assert.equal(await query.inputValue(), "GET /api/rentals");
  assert.equal(await page.locator("#project-brief mark").textContent(), "GET /api/rentals");
  assert(await page.locator("#project-brief").evaluate(p => p.scrollTop > 0 && p.scrollWidth <= p.clientWidth + 1));
  await query.press("Enter");
  await reader.getByText("3 / 3").waitFor();
  assert.equal(await page.locator("#project-brief").textContent(), brief);
  assert.equal(page.url(), base + "#/projects/order");
  assert.deepEqual(errors, []);
});

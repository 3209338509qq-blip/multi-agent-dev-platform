import assert from "node:assert/strict";
import { test } from "node:test";
import { workbenchOrigin } from "./workbench.mjs";
import { browserType } from "./browser.mjs";

const repeated = "POST /api/trips/{ref}/hold";
const tableRoute = "`post` | `/api/trips/{ref}/hold`";
const brief = [
  "İ🚆\n" + repeated + "?token=hidden", "| " + tableRoute + " | 选座 |",
  "GET https://offsite.invalid/api/example", "POST /api/get/hold",
  ...Array.from({ length: 51 }, (_, i) => "GET /api/trips/" + (50 - i)),
  "**PATCH** **/api/trips/{ref}/hours**",
  "POST\t/api/trips/{ref}/hold#fragment",
].join("\n");

async function open(t, detail = false, overrides = {}) {
  const base = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 320, height: 760 }, colorScheme: "dark" });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.routeWebSocket(/\/ws\/projects\//, () => {});
  await page.route("**/*", route => {
    const request = route.request(), { origin, pathname } = new URL(request.url());
    if (origin === base) {
      if (!pathname.startsWith("/api/")) return route.continue();
      const send = json => route.fulfill({ json });
      if (pathname === "/api/projects/search") return send({
        page: 1, active: 0, completed: 0, failed: 0, matched: 0, total: 0, items: [],
      });
      if (request.method() === "GET") {
        if (pathname === "/api/system/status") return send({ llm: { configured: true } });
        if (pathname === "/api/skills") return send([]);
        if (pathname === "/api/projects/trips") return send({ id: "trips", name: "车次", status: "completed",
          requirement: brief, config: {}, tasks: [], task_count: 0, completed_tasks: 0, updated_at: "2026-12-28T12:00:00Z",
          ...overrides });
        if (pathname === "/api/projects/trips/metrics") return send({ total_runs: 0 });
        if (pathname === "/api/projects/trips/artifacts") return send({ files: [] });
        if (pathname === "/api/projects/trips/preview/status") return send({ running: false });
        if (pathname === "/api/projects/trips/runs") return send({ items: [], total: 0 });
      }
    }
    errors.push(request.method() + " " + pathname);
    return route.abort();
  });
  t.after(() => assert.deepEqual(errors, []));
  await page.goto(base + (detail ? "/#/projects/trips" : "/"));
  const button = name => page.getByRole("button", { name, exact: true });
  const group = page.getByRole("group", { name: "需求中的接口" });
  const filter = group.getByRole("searchbox", { name: "筛选接口" });
  const positions = group.getByRole("combobox", { name: "按行定位 " + repeated });
  const editor = page.locator("#project-requirement");
  const selected = () => editor.evaluate(field => ({ value: field.value.slice(field.selectionStart, field.selectionEnd),
    offset: field.selectionStart, focus: document.activeElement === field }));
  if (!detail) {
    await button("新建项目").click();
    await page.locator("#project-name").fill("车次");
    await editor.fill(brief);
    await page.locator(".guide-index > summary").click();
    await filter.waitFor();
  }
  return { page, group, filter, button, positions, editor, selected };
}

test("search beyond the first page by method and route without submitting a valid form", async t => {
  const { page, group, filter, button, editor, selected } = await open(t);
  const rows = group.locator(".endpoint-jump");
  assert.equal(await rows.count(), 24);
  assert.equal(await group.getByRole("status").innerText(), "54 / 54");
  const more = button("展开更多接口 · 还有 30 个");
  await filter.press("ArrowUp");
  await rows.last().press("ArrowDown");
  assert(await more.evaluate(el => el === document.activeElement));
  await more.press("Enter");
  assert.equal(await rows.count(), 48);
  assert(await rows.nth(24).evaluate(el => el === document.activeElement));
  await filter.fill("get   /api/Trips/5");
  assert.equal(await rows.count(), 2);
  await filter.press("Enter");
  const exact = "GET /api/trips/5";
  assert.deepEqual(await selected(), { value: exact, offset: brief.lastIndexOf(exact), focus: true });
  await filter.press("ArrowUp");
  const last = button("定位 GET /api/trips/50");
  assert(await last.evaluate(node => node === document.activeElement));
  await last.press("Escape");
  assert(await filter.evaluate(node => node.selectionEnd === node.value.length && document.activeElement === node));
  await filter.fill("GET hold"); // The word 'get' in a POST path is not a GET.
  await filter.press("Enter");
  assert.equal(await group.getByRole("status").innerText(), "无匹配");
  assert(await filter.evaluate(node => node === document.activeElement));
  await filter.fill("patch hours");
  await filter.dispatchEvent("keydown", { key: "Enter", isComposing: true, bubbles: true, cancelable: true });
  assert(await filter.evaluate(node => node === document.activeElement));
  await filter.press("Enter");
  const value = "**PATCH** **/api/trips/{ref}/hours**";
  assert.deepEqual(await selected(), { value, offset: brief.indexOf(value), focus: true });
  await filter.press("Escape");
  assert.equal(await filter.inputValue(), "");
  assert.equal(await rows.count(), 24);
  assert.equal(await editor.inputValue(), brief);
  for (const width of [320, 390, 781, 1040, 1440]) {
    await page.setViewportSize({ width, height: 760 });
    assert(await group.evaluate(el => document.documentElement.scrollWidth <= innerWidth &&
      [el, ...el.querySelectorAll(".endpoint-list, .endpoint-entry, button")].every(n => n.scrollWidth <= n.clientWidth + 1)));
  }
});

test("repeated routes locate original Markdown and exact UTF-16 offsets, including later pages", async t => {
  const { group, positions, editor, button, selected, filter } = await open(t);
  assert.doesNotMatch(await group.innerText(), /hidden|token|offsite|fragment/);
  await positions.selectOption({ label: "第 2 处 · 第 3 行" });
  assert.deepEqual(await selected(), { value: tableRoute, offset: brief.indexOf(tableRoute), focus: true });
  await positions.selectOption("2");
  const late = "POST\t/api/trips/{ref}/hold";
  assert.deepEqual(await selected(), { value: late, offset: brief.indexOf(late), focus: true });
  await button("定位 " + repeated).click();
  assert.deepEqual(await selected(), { value: repeated, offset: brief.indexOf(repeated), focus: true });
  await filter.fill("hours");
  const row = "📌 " + repeated + "\n";
  const next = row.repeat(80);
  await editor.fill(next);
  assert.equal(await filter.count(), 0);
  assert.equal(await group.getByRole("button").count(), 1);
  assert.equal(await positions.locator("option").count(), 26);
  await positions.selectOption("more");
  await positions.selectOption("back");
  await positions.selectOption("more");
  await positions.selectOption({ label: "第 48 处 · 第 48 行" });
  assert.deepEqual(await selected(), { value: repeated, offset: row.length * 47 + row.indexOf(repeated), focus: true });
  assert.equal(await editor.inputValue(), next);
});

test("endpoint filtering stays independent of the saved requirement search", async t => {
  const { page, button, positions, filter } = await open(t, true);
  assert.equal(await button("接口对照").count(), 0);
  await button("查找需求").click();
  const query = page.getByRole("searchbox", { name: "查找需求内容" });
  await query.fill("选座");
  await button("接口定位 · 54").click();
  await filter.fill("hold");
  await filter.press("Escape");
  assert.equal(await query.inputValue(), "选座");
  await positions.selectOption("2");
  const mark = page.locator("#project-brief mark");
  assert.equal(await mark.innerText(), "POST\t/api/trips/{ref}/hold");
  assert.equal(await mark.evaluate(m => m.previousSibling.textContent.length), brief.lastIndexOf("POST\t"));
  assert.equal(await page.locator("#project-brief").textContent(), brief);
  assert.equal(await filter.count(), 0);
});

function architect(id, design, status = "success") {
  return { id, agent_role: "architect", title: "接口设计", status, priority: 1, retry_count: 0,
    dependency_ids: [], created_at: "2026-12-28T12:00:00Z", output_data: { api_design: design } };
}

test("compare the latest architecture to the literal requirement without calling generated endpoints", async t => {
  const route = "/api/trains/{code}/seats";
  const requirement = ["GET " + route + "?start=1&debug=hidden 返回空闲座号字符串数组。",
    "POST /api/trains 新建车次", "GET /api/desk 查询账本", "GET /api/Desk 导出账本", "POST /api/trains 再次出现"].join("\n");
  const extra = "/api/archive/" + "a".repeat(140);
  const design = [
    { method: " get ", path: route + "#ignored", description: "查询区间余座",
      request: "start, end", response: "200: seats: string[]" },
    { method: "POST", path: "/api/trains?key=hidden", request: { code: "string" }, response: "201",
      request_example_types: { code: "string", legs: "object[]", internal: "invalid", amount: [], bad: "constructor", "<script>": "number" } },
    { method: "POST", path: "/api/trains", request: "code, rate", response: "201 或 200" },
    { method: "GET", path: "/api/desk", request: null, response: "<img src='/api/injected'>" },
    { method: "DELETE", path: extra, response: "x".repeat(1024) },
    false, null, { method: "GET", path: "https://offsite.invalid/api/external" },
  ];
  const { page, button } = await open(t, true, {
    tasks: [architect("old", []), architect("latest", design)], requirement, task_count: 2, completed_tasks: 2,
  });
  await button("接口对照").press("Enter");
  const panel = page.getByRole("region", { name: "需求与架构接口对照" });
  const current = panel.getByRole("status");
  const select = panel.getByRole("combobox", { name: "选择对照接口" });
  const filter = panel.getByRole("checkbox");
  assert.equal(await select.locator("option").count(), 5);
  assert.equal(await select.inputValue(), "GET " + route);
  assert.match(await panel.innerText(), /返回空闲座号字符串数组/);
  assert.match(await panel.innerText(), /200: seats: string\[\]/);
  assert.match(await panel.innerText(), /3 条设计未识别/);
  assert.doesNotMatch(await panel.textContent(), /hidden|ignored|offsite/);
  if (process.env.MADP_E2E_EVIDENCE_DIR) {
    await page.setViewportSize({ width: 1366, height: 950 });
    await page.locator(".project-heading").screenshot({ path: process.env.MADP_E2E_EVIDENCE_DIR + "/api-comparison.png" });
  }
  await button("定位需求原文 ↑").click();
  const mark = page.locator("#project-brief mark");
  const follow = button("联动原文");
  const search = page.getByRole("searchbox", { name: "查找需求内容" });
  assert.equal(await mark.textContent(), "GET " + route);
  assert.equal(await follow.getAttribute("aria-pressed"), "true");
  assert.equal(await page.locator("#project-brief").textContent(), requirement);
  assert(await panel.isVisible());
  if (process.env.MADP_E2E_EVIDENCE_DIR) {
    await page.locator(".brief-reader").screenshot({ path: process.env.MADP_E2E_EVIDENCE_DIR + "/api-linked.png" });
  }
  await filter.check();
  assert.equal(await select.locator("option").count(), 3);
  assert.equal(await select.inputValue(), "POST /api/trains");
  assert.equal(await mark.textContent(), "POST /api/trains");
  assert.match(await current.innerText(), /设计重复/);
  const fields = panel.getByRole("list", { name: "需求示例字段类型" });
  assert.deepEqual(await fields.locator("li").allTextContents(), ["code 字符串", "legs 对象数组"]);
  await fields.getByRole("listitem").filter({ hasText: /legs\s*对象数组/ }).waitFor();
  assert.match(await fields.innerText(), /legs\s*对象数组/);
  assert.deepEqual(await panel.locator("dd").allTextContents(), ['{"code":"string"}', "201", "code, rate", "201 或 200"]);
  await button("下一个对照接口").press("Enter");
  assert(await button("下一个对照接口").evaluate(node => node === document.activeElement));
  assert.equal(await mark.textContent(), "GET /api/Desk");
  assert.equal(await select.inputValue(), "GET /api/Desk");
  assert.match(await current.innerText(), /仅见于需求/);
  await button("下一个对照接口").click();
  assert.equal(await select.inputValue(), "DELETE " + extra);
  assert.match(await current.innerText(), /仅见于设计/);
  assert.equal(await mark.count(), 0);
  assert.equal(await search.inputValue(), "");
  assert.equal(await button("定位需求原文 ↑").count(), 0);
  for (const width of [320, 390, 700, 1059, 1060, 1440]) {
    await page.setViewportSize({ width, height: 800 });
    const original = await page.locator("#project-brief").boundingBox();
    const comparison = await panel.boundingBox();
    if (width >= 1060) assert(original.x + original.width < comparison.x, "Two columns at " + width);
    else assert(original.y + original.height < comparison.y, "Stacked comparison at " + width);
    assert.deepEqual(await panel.evaluate(el => [document.documentElement, el,
      ...el.querySelectorAll("div, dl, dd, button, code, select")].filter(n => n.scrollWidth > n.clientWidth + 1 ||
        n.getBoundingClientRect().right > innerWidth + 1)
      .map(n => [n.tagName, n.className, n.scrollWidth, n.clientWidth, n.getBoundingClientRect().right])), [], "Overflow at " + width);
  }
  await button("下一个对照接口").click();
  assert.equal(await select.inputValue(), "POST /api/trains");
  await button("上一个对照接口").click();
  await filter.uncheck();
  assert.equal(await select.inputValue(), "DELETE " + extra);
  await select.selectOption("GET /api/desk");
  assert.equal(await mark.textContent(), "GET /api/desk");
  assert.deepEqual(await panel.locator("dd").allTextContents(), ["无", "<img src='/api/injected'>"]);
  assert.equal(await panel.locator("img").count(), 0);
  // A fresh project read can replace/reorder every object in the response.
  design[3].response = "updated ledger";
  design.reverse();
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await panel.getByText("updated ledger", { exact: true }).waitFor();
  assert.equal(await select.inputValue(), "GET /api/desk");
  await search.fill("空闲座号");
  assert.equal(await follow.getAttribute("aria-pressed"), "false");
  await select.selectOption("POST /api/trains");
  assert.equal(await mark.textContent(), "空闲座号");
  await follow.click();
  assert.equal(await mark.textContent(), "POST /api/trains");
  await search.press("Enter");
  assert.equal(await follow.getAttribute("aria-pressed"), "false");
  assert((await mark.evaluate(node => node.nextSibling.textContent)).startsWith(" 再次出现"));
  await follow.click();
  await follow.click();
  await select.selectOption("GET /api/desk");
  assert.equal(await mark.textContent(), "POST /api/trains");
  await button("接口定位 · 4").click();
  assert.equal(await panel.count(), 0);
  assert.equal(await page.getByRole("group", { name: "需求中的接口" }).locator(".endpoint-jump").count(), 4);
});

test("a later architectural attempt hides the older comparison until it succeeds", async t => {
  const tasks = [architect("a", []), architect("b", [], "failed")];
  const { button, page } = await open(t, true, { tasks, task_count: 2, completed_tasks: 1 });
  await button("接口定位 · 54").waitFor();
  assert.equal(await button("接口对照").count(), 0);
  tasks[1].status = "success";
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await button("接口对照").click();
  assert.equal(await page.getByRole("combobox", { name: "选择对照接口" }).locator("option").count(), 54);
  tasks.push(architect("c", [], "running"));
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await button("接口对照").waitFor({ state: "detached" });
  assert.equal(await page.getByRole("region", { name: "需求与架构接口对照" }).count(), 0);
});

test("complete path casing wins when two resources differ only by letter case", async t => {
  const { editor, filter, selected } = await open(t);
  const lower = "GET /api/reservation", upper = "GET /api/Reservation";
  const content = brief + "\n" + lower + "\n" + upper;
  await editor.fill(content);
  for (const [query, value] of [["get  /api/Reservation", upper], ["/api/Reservation", upper],
    ["GET /api/reservation", lower], ["/API/RESERVATION", lower]]) {
    await filter.fill(query);
    await filter.press("Enter");
    assert.deepEqual(await selected(), { value, offset: content.indexOf(value), focus: true });
  }
});

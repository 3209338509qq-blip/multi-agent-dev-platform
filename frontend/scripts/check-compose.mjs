// Exercise the production bundle and the actual proxy, including WebSocket replay.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { chromium } from "playwright";

const [origin, id, name, scenario, root] = process.argv.slice(2);
const browser = await chromium.launch();
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.goto(origin);
  // Both real-model scenarios and the deterministic fixture use this check.
  const search = page.getByRole("searchbox", { name: "搜索项目" });
  const card = page.locator(".project-row", { hasText: name });
  if (scenario === "double") {
    const term = "SKU%_/";
    const delivered = page.getByRole("group", { name: "按状态筛选" }).getByRole("button", { name: "已交付" });
    await delivered.click();
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === origin + "/api/projects/search" && r.request().method() === "POST"
        && r.request().postDataJSON().query === term),
      search.fill(term),
    ]);
    const { items: [item] } = await response.json();
    assert.equal(item.id, id);
    assert.ok(!item.requirement.includes("Sku%_/"));
    assert.ok(item.match_excerpt.endsWith("Sku%_/交付凭证"));
    const hit = card.locator("mark");
    await hit.waitFor();
    assert.equal(await hit.innerText(), "Sku%_/");
    assert.match(await card.innerText(), /交付凭证/);
    assert.equal(page.url(), origin + "/");
    await card.press("Enter");
    const reader = page.getByRole("searchbox", { name: "查找需求内容" });
    assert.equal(await reader.inputValue(), term);
    assert.equal(page.url(), origin + "/#/projects/" + id);
    const marker = page.locator("#project-brief mark");
    assert.equal(await marker.innerText(), "Sku%_/");
    assert.ok(await marker.evaluate(node => {
      const pane = node.parentElement;
      const line = node.getClientRects()[0], box = pane.getBoundingClientRect();
      return pane.scrollTop > 0 && line.top >= box.top && line.bottom <= box.bottom;
    }), "The matching line must be visible without manually scrolling the requirement");
    await page.goBack();
    await hit.waitFor();
    assert.equal(page.url(), origin + "/");
    assert.equal(await search.inputValue(), term);
    assert.equal(await delivered.getAttribute("aria-pressed"), "true");
    console.log("PostgreSQL excerpt, requirement navigation and directory filters passed");
  }
  await search.fill(name);
  await page.getByText("匹配 1 / 1 个项目").waitFor();
  assert.match(await card.innerText(), /7\/7 任务/);
  await card.click();
  await page.waitForURL(origin + "/#/projects/" + id);
  await page.getByRole("heading", { name, exact: true }).waitFor();
  await page.getByText(/实时同步/).waitFor();
  const snapshot = await page.evaluate(id => new Promise((resolve, reject) => {
    const ws = new WebSocket("/ws/projects/" + id + "?after_seq=0");
    const starts = new Set();
    let pong = false, completed, launchBudget, finalBudget;
    const deadline = setTimeout(() => reject(new Error("Timed out replaying events")), 10000);
    ws.onopen = () => ws.send(JSON.stringify({ type: "ping" }));
    ws.onerror = () => reject(new Error("WebSocket failure"));
    ws.onmessage = ({ data }) => {
      const event = JSON.parse(data);
      if (event.type === "project_started") {
        starts.add(event.seq);
        launchBudget = event.payload?.token_budget;
      }
      if (event.type === "pong") pong = true;
      if (event.type === "project_completed") {
        completed = event.payload?.delivery;
        finalBudget = event.payload?.token_budget;
      }
      if (pong && completed) {
        clearTimeout(deadline);
        ws.close();
        resolve({ run: starts.size, commit: completed.commit, tests: completed.tests, launchBudget, finalBudget });
      }
    };
  }), id);
  assert.ok(snapshot.run > 0);
  assert.match(snapshot.commit, /^[a-f0-9]{40}(?:[a-f0-9]{24})?$/);
  const receipt = page.getByRole("region", { name: "本次交付" });
  const short = snapshot.commit.slice(0, 10);
  await receipt.getByText(short, { exact: true }).waitFor();
  const { passed, total } = snapshot.tests;
  await receipt.getByText(new RegExp("测试通过 " + passed + " / " + total + "(?:$| )")).waitFor();
  await receipt.getByRole("button", { name: "版本详情" }).click();
  await page.waitForURL(origin + "/#/projects/" + id + "/deliveries");
  const archive = page.waitForEvent("download");
  const response = page.waitForResponse(res => /\/deliveries\/\d+\/download$/.test(res.url()));
  await receipt.getByRole("button", { name: "下载交付 ZIP" }).click();
  const download = await archive;
  assert.ok(download.suggestedFilename().endsWith("-run-" + snapshot.run + "-" + short + ".zip"));
  assert.equal(await download.failure(), null);
  const headers = (await response).headers();
  const hash = createHash("sha256").update(await readFile(await download.path())).digest();
  assert.equal(headers["x-delivery-commit"], snapshot.commit);
  assert.equal(headers["content-digest"], "sha-256=:" + hash.toString("base64") + ":");
  assert.equal(await receipt.locator(".zip-result code").textContent(), hash.toString("hex"));
  const saved = JSON.parse(await readFile(join(root, "evidence.json"), "utf8"));
  assert.equal(saved.project_id, id);
  assert.equal(snapshot.commit, saved.delivery.commit);
  assert.deepEqual(snapshot.tests, saved.delivery.tests);
  if (saved.fresh_run) assert.equal(snapshot.run, saved.fresh_run.starts);
  if (scenario === "dispatch") {
    assert.equal(snapshot.launchBudget, saved.project_token_budget);
    assert.equal(snapshot.finalBudget, saved.project_token_budget);
  }
  assert.equal(hash.toString("hex"), saved.delivery_sha256, "Browser ZIP differs from API downloads");
  console.log("Delivery receipt and ZIP match WebSocket replay and saved API downloads", short, passed, total);
  if (scenario === "rail" || scenario === "dispatch") {
    const compare = page.getByRole("button", { name: "接口对照", exact: true });
    await compare.click();
    const panel = page.getByRole("region", { name: "需求与架构接口对照" });
    const select = panel.getByRole("combobox", { name: "选择对照接口" });
    const query = scenario === "rail" ? "GET /api/trains/{code}/seats" : "GET /api/trucks/{code}/space";
    await select.selectOption(query);
    await panel.getByRole("button", { name: "定位需求原文 ↑" }).click();
    assert.equal(await page.locator("#project-brief mark").textContent(), query);
    assert.equal(await select.inputValue(), query);
    await page.locator(".project-heading").screenshot({ path: join(root, "workbench-contract.png") });
    if (scenario === "dispatch") {
      await select.selectOption("POST /api/orders");
      const fields = panel.getByRole("list", { name: "需求示例字段类型" });
      await fields.getByRole("listitem").filter({ hasText: /legs\s*对象数组/ }).waitFor();
      assert.match(await fields.innerText(), /legs\s*对象数组/);
      await panel.screenshot({ path: join(root, "workbench-order-types.png") });
    }
    await compare.click();
    console.log("Architecture comparison and requirement jump passed");
  }
  if (scenario === "double") {
    await receipt.getByText("测试通过 1 / 1", { exact: true }).waitFor();
    await receipt.getByText("审查通过", { exact: true }).waitFor();
    const publicationRequests = [];
    page.on("request", request => {
      if (new URL(request.url()).pathname.endsWith("/publish-github")) publicationRequests.push(request.method());
    });
    await page.getByRole("button", { name: "推送到 GitHub", exact: true }).click();
    const publish = page.getByRole("form", { name: "推送到 GitHub" });
    await publish.getByText(/Compose 服务未安装 GitHub CLI/).waitFor();
    assert(await publish.locator("button[type=submit]").isDisabled());
    await publish.getByRole("button", { name: "取消", exact: true }).click();
    assert.deepEqual(publicationRequests, []);
    const budget = page.locator(".run-budget");
    await budget.locator("summary").click();
    const breakdown = budget.getByRole("list", { name: "本次运行各角色用量" });
    await breakdown.getByText("后端开发").waitFor();
    assert.equal(await breakdown.getByText("上报 36").count(), 5);
    await budget.locator("summary").click();
    // Exercise the production UI, PostgreSQL filters and the fixture's actual files.
    await page.getByRole("button", { name: "运行历史", exact: true }).click();
    const history = page.getByRole("region", { name: "运行记录" });
    const scope = history.getByRole("combobox", { name: "运行轮次" });
    await scope.selectOption({ index: 1 });
    await page.waitForURL(/\/runs\?start=\d+$/);
    await history.getByRole("heading", { name: "Agent 执行记录 · 7 次" }).waitFor();
    const states = history.getByRole("group", { name: "按执行状态筛选" });
    await states.getByRole("button", { name: "失败", exact: true }).click();
    await history.getByRole("heading", { name: "Agent 执行记录 · 0 次" }).waitFor();
    await states.getByRole("button", { name: "成功", exact: true }).click();
    await history.getByRole("heading", { name: "Agent 执行记录 · 7 次" }).waitFor();
    const sorted = page.waitForResponse(res => new URL(res.url()).searchParams.get("sort") === "duration");
    await history.getByRole("button", { name: "耗时优先" }).click();
    const runs = (await (await sorted).json()).items;
    assert.equal(runs.length, 7);
    const times = runs.map(run => run.duration_ms);
    assert.deepEqual(times, [...times].sort((a, b) => b - a));
    await page.getByRole("button", { name: "成果文件", exact: true }).click();
    await page.waitForURL(origin + "/#/projects/" + id + "/files");
    await page.reload();
    const files = page.getByRole("region", { name: "成果文件" });
    await files.getByRole("button", { name: "src/backend/calc.py", exact: true }).click();
    await files.getByRole("searchbox", { name: "查找文件内容" }).fill("DOUBLE(N)");
    await files.locator("mark", { hasText: "double(n)" }).waitFor();
    console.log("Production run filters, file deep link and source search passed");
  }
  await page.getByRole("button", { name: /模型就绪/ }).click();
  await page.getByText(/指向容器自身/).waitFor();
  assert.equal(await page.locator("#cfg-sandbox option[value=docker]").isDisabled(), true);
  assert.equal(await page.locator("#cfg-api-key").inputValue(), "");
  if (scenario === "rail" || scenario === "dispatch") {
    assert.equal(await page.getByRole("combobox", { name: "后端生成方式" }).inputValue(), "split");
  }
  if (scenario === "dispatch") assert.equal(await page.locator("#cfg-budget").inputValue(), String(saved.project_token_budget));
  if (scenario === "double") {
    const mode = page.getByRole("combobox", { name: "后端生成方式" });
    assert.equal(await mode.inputValue(), "single");
    await mode.selectOption("split");
    await page.getByText(/多一次模型请求/).waitFor();
  }
  await page.getByRole("button", { name: "保存并热生效" }).click();
  await page.getByText(/已保存到 Compose 数据卷/).waitFor();
  assert.deepEqual(errors, []);
  console.log("Chromium, WebSocket ping, event replay and Compose settings passed");
} finally {
  await browser.close();
}

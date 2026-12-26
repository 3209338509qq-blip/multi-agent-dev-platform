// Exercise the production bundle and the actual proxy, including WebSocket replay.
import assert from "node:assert/strict";
import { chromium } from "playwright";

const [origin, id, name, scenario] = process.argv.slice(2);
const browser = await chromium.launch();
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.goto(origin);
  // Both real-model scenarios and the deterministic fixture use this check.
  const search = page.getByRole("searchbox", { name: "搜索项目" });
  await search.fill(name);
  await page.getByText("匹配 1 / 1 个项目").waitFor();
  const card = page.locator(".project-row", { hasText: name });
  assert.match(await card.innerText(), /7\/7 任务/);
  await card.click();
  await page.waitForURL(origin + "/#/projects/" + id);
  await page.getByRole("heading", { name, exact: true }).waitFor();
  await page.getByText(/实时同步/).waitFor();
  const snapshot = await page.evaluate(id => new Promise((resolve, reject) => {
    const ws = new WebSocket("/ws/projects/" + id + "?after_seq=0");
    const starts = new Set();
    let pong = false, completed;
    const deadline = setTimeout(() => reject(new Error("Timed out replaying events")), 10000);
    ws.onopen = () => ws.send(JSON.stringify({ type: "ping" }));
    ws.onerror = () => reject(new Error("WebSocket failure"));
    ws.onmessage = ({ data }) => {
      const event = JSON.parse(data);
      if (event.type === "project_started") starts.add(event.seq);
      if (event.type === "pong") pong = true;
      if (event.type === "project_completed") completed = event.payload?.delivery;
      if (pong && completed) {
        clearTimeout(deadline);
        ws.close();
        resolve({ run: starts.size, commit: completed.commit, tests: completed.tests });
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
  await receipt.getByRole("button", { name: "下载交付 ZIP" }).click();
  const download = await archive;
  assert.ok(download.suggestedFilename().endsWith("-run-" + snapshot.run + "-" + short + ".zip"));
  assert.equal(await download.failure(), null);
  console.log("Delivery receipt and ZIP match WebSocket replay", short, passed, total);
  if (scenario === "double") {
    await receipt.getByText("测试通过 1 / 1", { exact: true }).waitFor();
    await receipt.getByText("审查通过", { exact: true }).waitFor();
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
  await page.getByRole("button", { name: "保存并热生效" }).click();
  await page.getByText(/已保存到 Compose 数据卷/).waitFor();
  assert.deepEqual(errors, []);
  console.log("Chromium, WebSocket ping, event replay and Compose settings passed");
} finally {
  await browser.close();
}

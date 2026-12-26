// Exercise the production bundle and the actual proxy, including WebSocket replay.
import assert from "node:assert/strict";
import { chromium } from "playwright";

const [origin, id, name] = process.argv.slice(2);
const browser = await chromium.launch();
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.goto(origin);
  await page.getByRole("searchbox", { name: "搜索项目" }).fill("一个数字的两倍");
  await page.getByText("匹配 1 / 1 个项目").waitFor();
  const card = page.locator(".project-row", { hasText: name });
  assert.match(await card.innerText(), /7\/7 任务/);
  await card.click();
  await page.waitForURL(origin + "/#/projects/" + id);
  await page.getByRole("heading", { name, exact: true }).waitFor();
  await page.getByText(/实时同步/).waitFor();
  const events = await page.evaluate(id => new Promise((resolve, reject) => {
    const ws = new WebSocket("/ws/projects/" + id + "?after_seq=0");
    const seen = new Set();
    const deadline = setTimeout(() => reject(new Error("Timed out replaying events")), 10000);
    ws.onopen = () => ws.send(JSON.stringify({ type: "ping" }));
    ws.onerror = () => reject(new Error("WebSocket failure"));
    ws.onmessage = ({ data }) => {
      seen.add(JSON.parse(data).type);
      if (seen.has("pong") && seen.has("project_completed")) {
        clearTimeout(deadline);
        ws.close();
        resolve([...seen]);
      }
    };
  }), id);
  assert.ok(events.includes("project_started"));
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

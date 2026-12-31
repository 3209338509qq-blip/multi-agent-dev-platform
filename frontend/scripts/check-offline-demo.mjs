// Run the actual two-service launcher twice. All data belongs to this test.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, mkdir, readFile, rm } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { browserType } from "../e2e/browser.mjs";

const root = fileURLToPath(new URL("../../", import.meta.url));
const host = "127.0.0.1";
const evidence = process.env.MADP_E2E_EVIDENCE_DIR;

async function ports() {
  const servers = [createServer(), createServer()];
  try {
    for (const server of servers) {
      server.listen(0, host);
      await once(server, "listening");
    }
    return servers.map(server => server.address().port);
  } finally {
    await Promise.all(servers.map(server => new Promise(resolve => server.close(resolve))));
  }
}

test("offline delivery and vocabulary progress survive a launcher restart", { timeout: 150000 }, async t => {
  const data = await mkdtemp(join(tmpdir(), "madp 演示 "));
  const [workbenchPort, wordsPort] = await ports();
  const origin = "http://" + host + ":" + workbenchPort;
  const words = "http://" + host + ":" + wordsPort;
  const launcher = join(root, "scripts/run-offline-demo.command");
  let processHandle;
  async function stop() {
    if (!processHandle || processHandle.exitCode !== null || processHandle.signalCode !== null) return;
    const done = once(processHandle, "exit");
    processHandle.kill("SIGTERM");
    await done;
  }
  t.after(async () => {
    await stop();
    await rm(data, { recursive: true, force: true });
  });
  async function start() {
    processHandle = spawn(launcher, [], {
      cwd: root, stdio: "ignore",
      env: { ...process.env, MADP_DEMO_PLATFORM_PORT: String(workbenchPort), MADP_DEMO_WORDS_PORT: String(wordsPort),
        MADP_DEMO_DATA: data, MADP_NO_OPEN: "1", LLM_API_KEY: "unused-fixture", REDIS_URL: "redis://127.0.0.1:1" },
    });
    const deadline = Date.now() + 30000;
    while (Date.now() < deadline && processHandle.exitCode === null) {
      try {
        const json = url => fetch(url, { signal: AbortSignal.timeout(1000) }).then(response => response.json());
        if ((await json(origin + "/demo-health")).mode === "madp-offline-demo" &&
            (await json(words + "/health")).service === "madp-dailywords") return;
      } catch { /* Both services must be ready. */ }
      await delay(150);
    }
    const logs = await Promise.all(["平台日志.txt", "单词应用日志.txt"].map(file =>
      readFile(join(data, file), "utf8").catch(() => "")));
    assert.fail("Offline launcher failed. " + logs.map(log => log.slice(-900)).join("\n"));
  }
  await start();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const errors = [];
  context.on("page", tab => tab.on("pageerror", error => errors.push(error.message)));
  const page = await context.newPage();
  const get = async path => {
    const response = await page.request.get(origin + path);
    assert.equal(response.status(), 200, path);
    return response.json();
  };
  assert.deepEqual((await get("/health/ready")).checks, { database: "ok", redis: "disabled" });
  const projects = await get("/api/projects");
  assert.equal(projects.length, 1);
  const path = "/api/projects/" + projects[0].id;
  assert.equal((await page.request.get(origin + "/api/system/config")).status(), 403);
  assert.equal((await page.request.put(origin + "/api/system/config", { data: {} })).status(), 403);
  assert.equal((await page.request.delete(origin + "/api/system/config/api-key")).status(), 403);
  assert.equal((await page.request.post(origin + "/api/system/test-llm")).status(), 403);
  assert.equal((await page.request.post(origin + path + "/publish-github")).status(), 403);
  await page.goto(origin);
  const link = page.getByRole("link", { name: /打开词汇应用/ });
  assert.equal(await link.getAttribute("href"), words + "/");
  await page.getByRole("button", { name: /打开项目 六级单词学习助手/ }).click();
  await page.getByRole("button", { name: "运行 Agent" }).click();
  const receipt = page.getByRole("region", { name: "本次交付" });
  await receipt.waitFor({ timeout: 45000 });
  const detail = await get(path);
  assert.equal(detail.status, "completed");
  assert.equal(detail.tasks.length, 7);
  assert(detail.tasks.every(task => task.status === "success"));
  const report = detail.tasks.find(task => task.agent_role === "test").output_data;
  assert(report.report_valid && report.total > 0 && report.passed === report.total);
  await receipt.getByText(new RegExp("测试通过 " + report.passed + " / " + report.total)).waitFor();
  await receipt.getByText("仅核对示例文件").waitFor();
  await page.locator(".metrics-mini").getByText("模型调用", { exact: true }).waitFor();
  assert.equal(await page.locator(".run-budget").count(), 0);
  const markdown = await page.request.get(origin + path + "/report");
  assert.match(await markdown.text(), /仅核对示例文件/);
  assert.equal(await page.getByRole("button", { name: "推送到 GitHub" }).count(), 0);
  for (const width of [320, 768, 1280, 390]) {
    await page.setViewportSize({ width, height: 844 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "width " + width);
    assert(await link.evaluate(node => node.offsetHeight >= 44));
  }
  const events = await get(path + "/events");
  const delivery = events.find(event => event.type === "project_completed").payload.delivery;
  assert.match(delivery.commit, /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/);
  assert.equal(delivery.tests.passed, report.passed);
  const open = context.waitForEvent("page");
  await link.click();
  const app = await open;
  const item = app.locator("#dailyList .word-item").first();
  const id = await item.getAttribute("data-id");
  const favorite = item.locator('[title="收藏"]');
  await favorite.click();
  await item.locator('[title="收藏"][aria-pressed="true"]').waitFor();
  await item.getByRole("button", { name: "掌握", exact: true }).click();
  await item.getByText("已掌握", { exact: true }).waitFor();
  if (evidence) {
    await mkdir(evidence, { recursive: true });
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: join(evidence, "demo-workbench.png") });
    await app.screenshot({ path: join(evidence, "demo-words.png") });
  }
  await app.close();
  await page.getByRole("button", { name: "成果文件", exact: true }).click();
  const file = "src/frontend/README.md";
  await page.getByRole("button", { name: file, exact: true }).click();
  await page.getByRole("button", { name: "编辑文件", exact: true }).click();
  const editor = page.getByLabel("编辑文件内容");
  const edited = await editor.inputValue() + "\n保留离线工作区的编辑。\n";
  await editor.fill(edited);
  await page.getByRole("button", { name: "保存文件", exact: true }).click();
  await page.getByText("已保存修改").waitFor();
  await page.reload();
  await page.getByRole("button", { name: "继续迭代" }).click();
  await page.locator("#iterate-feedback").fill("保留手动编辑并重新核对交付");
  await page.getByRole("button", { name: "提交迭代并运行" }).click();
  await receipt.getByRole("heading", { name: /第 2 次运行/ }).waitFor({ timeout: 45000 });
  const current = await get(path + "/artifacts/file?path=" + encodeURIComponent(file));
  assert.equal(current.content, edited);
  const done = (await get(path + "/events")).filter(event => event.type === "project_completed");
  assert.equal(done.length, 2);
  const latest = done[1].payload.delivery;
  assert.notEqual(latest.commit, delivery.commit);
  assert.equal(latest.tests.passed, report.passed);
  const version = seq => get(path + "/deliveries/" + seq + "/artifacts/file?path=" + encodeURIComponent(file));
  assert.notEqual((await version(done[0].seq)).content, edited);
  assert.equal((await version(done[1].seq)).content, edited);
  await context.close();
  await stop();
  await start();
  const second = await browser.newPage();
  const after = await (await second.request.get(origin + "/api/projects")).json();
  assert.deepEqual(after.map(row => row.id), [detail.id]);
  await second.goto(origin + "/#/projects/" + detail.id);
  await second.getByText(latest.commit.slice(0, 10), { exact: true }).waitFor();
  await second.goto(words);
  const same = second.locator(`#dailyList .word-item[data-id="${id}"]`);
  await same.getByText("已掌握", { exact: true }).waitFor();
  assert.equal(await same.locator('[title="收藏"]').getAttribute("aria-pressed"), "true");
  assert.deepEqual(errors, []);
  t.diagnostic(`${report.passed} pytest cases, 7 tasks, 2 Git versions, edited file, favorite and mastery persisted`);
});

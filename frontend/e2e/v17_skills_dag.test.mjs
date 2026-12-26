import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, rm } from "node:fs/promises";
import { createServer as createTCPServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { test } from "node:test";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { browserType } from "./browser.mjs";
import { createServer as createViteServer } from "vite";

const backendDir = fileURLToPath(new URL("../../backend/", import.meta.url));
const frontendDir = fileURLToPath(new URL("../", import.meta.url));
const python = resolve(process.env.MADP_E2E_PYTHON || join(backendDir, ".venv/bin/python"));

async function availablePort() {
  const probe = createTCPServer();
  await new Promise((done, fail) => {
    probe.once("error", fail);
    probe.listen(0, "127.0.0.1", done);
  });
  const { port } = probe.address();
  await new Promise((done) => probe.close(done));
  return port;
}

async function until(description, check, timeout = 15000) {
  const stop = Date.now() + timeout;
  while (Date.now() < stop) {
    const value = await check();
    if (value) return value;
    await delay(50);
  }
  assert.fail("Timed out waiting for " + description);
}

test("v1.7.0: edit custom skill and inspect layered parallel DAG relations", { timeout: 90000 }, async (t) => {
  const state = await mkdtemp(join(tmpdir(), "madp-v17-"));
  const backendPort = await availablePort();
  const vitePort = await availablePort();
  const backendURL = "http://127.0.0.1:" + backendPort;
  const pageErrors = [];
  const log = [];

  const backend = spawn(python, ["tests/browser_fixture.py"], {
    cwd: backendDir,
    env: {
      ...process.env,
      DATABASE_URL: "sqlite+aiosqlite:///" + join(state, "data/platform.db"),
      WORKSPACE_ROOT: join(state, "workspace"),
      TASK_MAX_RETRIES: "0",
      LLM_API_KEY: "",
      MADP_E2E_STATE: state,
      MADP_E2E_BACKEND_PORT: String(backendPort),
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  backend.stdout.on("data", d => log.push(d.toString()));
  backend.stderr.on("data", d => log.push(d.toString()));

  let vite;
  let browser;
  t.after(async () => {
    try {
      await browser?.close();
      await vite?.close();
      if (backend.exitCode === null && backend.signalCode === null) {
        const exited = once(backend, "exit");
        backend.kill("SIGTERM");
        await exited;
      }
      assert.deepEqual(pageErrors, []);
    } finally {
      await rm(state, { recursive: true, force: true });
    }
  });

  await until("backend health", async () => {
    if (backend.exitCode !== null) throw new Error(log.join(""));
    return fetch(backendURL + "/health").then(r => r.ok, () => false);
  });

  vite = await createViteServer({
    root: frontendDir,
    server: {
      host: "127.0.0.1",
      port: vitePort,
      hmr: false,
      strictPort: true,
      proxy: { "/api": { target: backendURL }, "/ws": { target: backendURL } },
    },
  });
  await vite.listen();
  const base = "http://127.0.0.1:" + vitePort;

  browser = await browserType.launch();
  const context = await browser.newContext({ baseURL: base });
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  page.on("pageerror", err => pageErrors.push(err.message));

  await page.goto(base);

  // 1. Custom Skill create -> inspect -> edit -> delete
  await page.getByRole("button", { name: "技能管理" }).click();
  await page.getByRole("button", { name: /新建技能/ }).click();
  await page.locator("#sk-name").fill("v17-style");
  await page.locator("#sk-title").fill("初始技能名称");
  await page.locator("#sk-desc").fill("初始技能说明");
  await page.locator("#sk-body").fill("初始指令内容 v1");
  await page.getByRole("button", { name: "保存自定义技能" }).click();
  await page.getByText(/已创建/).waitFor();
  await page.locator(".skill-preview").getByText("初始指令内容 v1").waitFor();

  await page.getByRole("button", { name: "编辑技能" }).click();
  assert.equal(await page.locator("#sk-name").isDisabled(), true);
  await page.locator("#sk-title").fill("已更新技能名称");
  await page.locator("#sk-body").fill("更新后指令内容 v2");
  await page.getByRole("button", { name: "保存技能修改" }).click();
  await page.getByRole("status").getByText(/已更新/).waitFor();
  await page.locator(".skill-preview").getByText("已更新技能名称").waitFor();
  await page.locator(".skill-preview").getByText("更新后指令内容 v2").waitFor();

  const skillRow = page.locator(".skill-item").filter({ hasText: "v17-style" });
  await t.test("stale edits preserve the draft, merge role changes and reject stale deletion", async t => {
    const other = await context.newPage();
    t.after(() => other.close());
    other.setDefaultTimeout(10000);
    other.on("pageerror", err => pageErrors.push(err.message));
    await other.goto(base);
    await other.getByRole("button", { name: "技能管理" }).click();
    await other.locator(".skill-item-btn").filter({ hasText: "v17-style" }).click();
    await other.getByRole("button", { name: "编辑技能" }).click();
    await other.locator("#sk-title").fill("第二窗口名称");
    await other.getByRole("checkbox", { name: "Review 审查" }).check();
    other.once("dialog", dialog => dialog.dismiss());
    await other.keyboard.press("Escape");
    assert.equal(await other.locator("#sk-title").inputValue(), "第二窗口名称");

    await page.getByRole("button", { name: "编辑技能" }).click();
    await page.locator("#sk-body").fill("第一窗口的最新指令");
    await page.getByRole("checkbox", { name: "Frontend 前端" }).uncheck();
    await page.getByRole("button", { name: "保存技能修改" }).click();
    await page.locator(".skill-preview").getByText("第一窗口的最新指令").waitFor();

    await other.getByRole("button", { name: "保存技能修改" }).click();
    await other.getByRole("alert").filter({ hasText: "技能已被修改或删除" }).waitFor();
    assert.equal(await other.locator("#sk-title").inputValue(), "第二窗口名称");
    await other.getByRole("button", { name: "核对最新版本" }).click();
    await other.getByRole("alert").getByText("第一窗口的最新指令").waitFor();
    assert(await other.getByRole("button", { name: "保存技能修改" }).isDisabled());
    await other.getByRole("button", { name: "合并到草稿" }).click();
    assert.equal(await other.locator("#sk-body").inputValue(), "第一窗口的最新指令");
    assert.equal(await other.locator("#sk-title").inputValue(), "第二窗口名称");
    assert.equal(await other.getByRole("checkbox", { name: "Frontend 前端" }).isChecked(), false);
    assert.equal(await other.getByRole("checkbox", { name: "Review 审查" }).isChecked(), true);
    await other.getByRole("button", { name: "保存技能修改" }).click();
    await other.locator(".skill-preview").getByText("第二窗口名称").waitFor();

    page.once("dialog", dialog => dialog.accept());
    await skillRow.getByRole("button", { name: "删除" }).click();
    await page.getByRole("alert").filter({ hasText: "技能已被修改或删除" }).waitFor();
    await skillRow.getByText("第二窗口名称").waitFor();
  });

  page.once("dialog", dialog => dialog.accept());
  await skillRow.getByRole("button", { name: "删除" }).click();
  await page.getByText(/已删除自定义技能 v17-style/).waitFor();
  await page.getByRole("button", { name: "关闭技能管理" }).click();

  // 2. Layered parallel DAG visualizer
  await page.getByRole("button", { name: /新建项目/ }).click();
  await page.getByPlaceholder("项目名称").fill("DAG 并行拓扑验收");
  await page.getByPlaceholder("描述你的软件需求...").fill("验收分层并行 DAG 视图与上下游高亮");
  await page.getByRole("button", { name: "创建项目", exact: true }).click();
  await page.getByRole("button", { name: "运行 Agent" }).click();
  // This step includes creating a Python environment, running pytest and
  // committing the delivery. Keep the shorter UI timeout for other actions.
  await page.getByText("7/7 已完成", { exact: true }).waitFor({ timeout: 30000 });

  const dag = page.locator(".dag-flow");
  const order = await page.locator(".task-list .role-mark").allInnerTexts();
  assert.deepEqual(order.slice(0, 2), ["PM", "AR"]);
  assert.deepEqual(order.slice(2, 4).sort(), ["BE", "FE"]);
  assert.deepEqual(order.slice(-3), ["QA", "CR", "GT"]);
  for (const width of [1280, 900, 768, 390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    assert(await dag.evaluate(el => el.scrollWidth <= el.clientWidth), "pipeline at " + width);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "page at " + width);
    const last = dag.getByRole("button", { name: /GT · Git 交付/ });
    assert(await last.evaluate(el => el.getBoundingClientRect().right <= innerWidth));
  }
  await dag.getByRole("button", { name: /GT · Git 交付/ }).click();
  const inspector = page.getByRole("region", { name: "任务详情" });
  await page.waitForFunction(() => document.activeElement?.getAttribute("aria-label") === "任务详情");
  assert((await inspector.boundingBox()).y < 844);
  await page.getByRole("button", { name: "取消筛选" }).click();
  await page.setViewportSize({ width: 1280, height: 844 });
  const parallelLayer = dag.locator('[data-parallel="true"]');
  await parallelLayer.waitFor();
  const parallelIndex = await parallelLayer.getAttribute("data-dag-layer");
  assert.ok(parallelIndex !== null);
  const beBtn = parallelLayer.getByRole("button", { name: /BE · 后端开发/ });
  const feBtn = parallelLayer.getByRole("button", { name: /FE · 前端开发/ });
  await beBtn.waitFor();
  await feBtn.waitFor();

  await dag.getByRole("button", { name: /QA · 自动测试/ }).click();
  assert.equal(await beBtn.getAttribute("data-relation"), "upstream");
  assert.equal(await feBtn.getAttribute("data-relation"), "upstream");
  const crBtn = dag.getByRole("button", { name: /CR · 代码审查/ });
  assert.equal(await crBtn.getAttribute("data-relation"), "downstream");
});

import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdir, mkdtemp, readFile, rm } from "node:fs/promises";
import { createServer as createTCPServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { test } from "node:test";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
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

test("v1.5.0 workbench: edit project, export report, inline edit artifact, command palette", { timeout: 90000 }, async (t) => {
  const state = await mkdtemp(join(tmpdir(), "madp-v15-"));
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
      strictPort: true,
      proxy: { "/api": { target: backendURL }, "/ws": { target: backendURL } },
    },
  });
  await vite.listen();
  const base = "http://127.0.0.1:" + vitePort;

  browser = await chromium.launch();
  const context = await browser.newContext({ baseURL: base, acceptDownloads: true });
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  page.on("pageerror", err => pageErrors.push(err.message));

  // 1. 创建项目并测试「编辑项目」修改名称与需求
  await page.goto(base);
  await page.getByRole("button", { name: /新建项目/ }).click();
  await page.getByPlaceholder("项目名称").fill("原始项目名");
  await page.getByPlaceholder("描述你的软件需求...").fill("验收初始需求");
  const createdResp = page.waitForResponse(r => r.url().endsWith("/api/projects") && r.request().method() === "POST");
  await page.getByRole("button", { name: "创建项目", exact: true }).click();
  const created = await (await createdResp).json();

  await page.getByRole("button", { name: "编辑项目" }).click();
  await page.locator("#edit-project-name").fill("已编辑工作台项目");
  await page.locator("#edit-project-req").fill("验收编辑后的需求");
  await page.getByRole("button", { name: "保存修改" }).click();
  await page.getByText("项目信息已更新").waitFor();
  await page.reload();
  await page.getByRole("heading", { name: "已编辑工作台项目" }).waitFor();
  await page.getByText("验收编辑后的需求").waitFor();

  // 2. 运行项目并验证「导出报告 (.md)」
  await page.getByRole("button", { name: "运行 Agent" }).click();
  await page.getByText("7/7 已完成", { exact: true }).waitFor();

  await page.getByRole("button", { name: "测试与审查" }).click();
  const dlDir = join(state, "downloads");
  await mkdir(dlDir, { recursive: true });
  const reportDlPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "导出报告 (.md)" }).click();
  const reportDl = await reportDlPromise;
  assert.match(reportDl.suggestedFilename(), /^report-.*\.md$/);
  const reportPath = join(dlDir, reportDl.suggestedFilename());
  await reportDl.saveAs(reportPath);
  const reportText = await readFile(reportPath, "utf8");
  assert.match(reportText, /已编辑工作台项目/);

  // 3. 在线编辑成果文件并验证持久化
  await page.getByRole("button", { name: /说明\.txt/ }).click();
  await page.locator("pre code").getByText("成果验收：你好，世界！").waitFor();
  await page.getByRole("button", { name: "编辑文件" }).click();
  await page.getByLabel("编辑文件内容").fill("在线编辑后保存的内容\n");
  await page.getByRole("button", { name: "保存文件" }).click();
  await page.getByText("已保存修改").waitFor();
  await page.locator("pre code").getByText("在线编辑后保存的内容").waitFor();

  // 刷新确认磁盘已写入
  await page.reload();
  await page.getByRole("button", { name: /说明\.txt/ }).click();
  await page.locator("pre code").getByText("在线编辑后保存的内容").waitFor();

  // 4. 测试 ⌘K 快捷命令面板跳转回项目列表
  await page.getByRole("button", { name: /快捷命令/ }).click();
  const palette = page.getByRole("dialog", { name: "快捷命令面板" });
  await palette.waitFor();
  await palette.getByLabel("搜索命令或项目").fill("返回项目列表");
  await palette.getByRole("option", { name: /返回项目列表/ }).click();
  await page.getByRole("heading", { name: "项目列表" }).waitFor();
  assert.ok(created.id);
});

import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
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
      // Hot updates reset unsaved edits while the second tab is open.
      watch: null,
      hmr: false,
      strictPort: true,
      proxy: { "/api": { target: backendURL }, "/ws": { target: backendURL } },
    },
  });
  await vite.listen();
  const base = "http://127.0.0.1:" + vitePort;

  browser = await browserType.launch();
  const context = await browser.newContext({ baseURL: base, acceptDownloads: true });
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  page.on("pageerror", err => pageErrors.push(err.message));

  // 1. 创建项目并测试「编辑项目」修改名称与需求
  const entry = await page.goto(base);
  const headers = entry.headers();
  assert.match(headers["content-security-policy"], /frame-ancestors 'self'/);
  assert.equal(headers["x-frame-options"], "SAMEORIGIN");
  assert.equal(headers["referrer-policy"], "same-origin");
  assert.equal(headers["x-content-type-options"], "nosniff");
  await page.getByRole("button", { name: /新建项目/ }).click();
  await page.getByPlaceholder("项目名称").fill("原始项目名");
  await page.getByPlaceholder("描述你的软件需求...").fill("验收初始需求");
  const createdResp = page.waitForResponse(r => r.url().endsWith("/api/projects") && r.request().method() === "POST");
  await page.getByRole("button", { name: "创建项目", exact: true }).click();
  const created = await (await createdResp).json();

  await page.getByRole("button", { name: "编辑项目" }).click();
  const changes = { name: "已编辑工作台项目", requirement: "验收编辑后的需求" };
  await page.locator("#edit-project-name").fill(changes.name);
  await page.locator("#edit-project-req").fill(changes.requirement);
  await page.locator("#project-draft-summary").getByText("软件需求", { exact: true }).waitFor();
  assert.equal(await page.locator("#edit-project-req").inputValue(), changes.requirement);
  const savedResponse = page.waitForResponse(r => r.request().method() === "PATCH" &&
    new URL(r.url()).pathname === "/api/projects/" + created.id);
  await page.getByRole("button", { name: "保存修改" }).click();
  const saved = await savedResponse;
  assert.deepEqual(saved.request().postDataJSON(), changes);
  assert.equal(saved.status(), 200);
  const acknowledgement = await saved.json();
  assert.equal(acknowledgement.name, changes.name);
  assert.equal(acknowledgement.requirement, changes.requirement);
  await page.getByText("项目信息已更新").waitFor();
  const persisted = await page.request.get("/api/projects/" + created.id + "?include_inputs=false");
  assert.equal((await persisted.json()).requirement, changes.requirement);
  await page.reload();
  await page.getByRole("heading", { name: changes.name }).waitFor();
  await page.locator("#project-brief").waitFor();
  assert.equal(await page.locator("#project-brief").textContent(), changes.requirement);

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

  // A second page can save, but the first page must keep its draft and show the new revision.
  const workspace = page.getByRole("region", { name: "成果文件" });
  const target = join(created.workspace_path, "src/backend/说明.txt");
  const editor = workspace.getByLabel("编辑文件内容");
  const save = workspace.getByRole("button", { name: "保存文件" });
  await workspace.getByRole("button", { name: "编辑文件" }).click();
  await editor.fill("窗口一的草稿");
  await workspace.getByRole("button", { name: /index\.html/ }).click();
  await workspace.getByRole("button", { name: "刷新文件" }).click();
  await workspace.getByRole("group", { name: "编辑中的文件" }).getByRole("button").click();
  assert.equal(await editor.inputValue(), "窗口一的草稿");
  const editorURL = page.url();
  const leave = page.waitForEvent("dialog");
  const back = page.getByRole("button", { name: /返回列表/ }).click();
  const warning = await leave;
  assert.match(warning.message(), /未保存的文件草稿/);
  await warning.dismiss();
  await back;
  await page.waitForURL(editorURL);
  assert.equal(await editor.inputValue(), "窗口一的草稿");
  const second = await context.newPage();
  second.on("pageerror", err => pageErrors.push(err.message));
  await second.goto(page.url());
  await second.getByRole("button", { name: /说明\.txt/ }).click();
  await second.getByRole("button", { name: "编辑文件" }).click();
  await second.getByLabel("编辑文件内容").fill("窗口二的新内容");
  await second.getByRole("button", { name: "保存文件" }).click();
  await second.getByText("已保存修改").waitFor();
  await second.close();

  const [conflict] = await Promise.all([
    page.waitForResponse(r => r.request().method() === "PUT" && r.url().endsWith("/artifacts/file")),
    save.click(),
  ]);
  assert.equal(conflict.status(), 409);
  await workspace.getByText("窗口二的新内容", { exact: true }).waitFor();
  assert.equal(await readFile(target, "utf8"), "窗口二的新内容");
  assert.equal(await editor.inputValue(), "窗口一的草稿");
  assert(await save.isDisabled());
  const backup = page.waitForEvent("download");
  await workspace.getByRole("button", { name: "下载草稿" }).click();
  assert.equal(await readFile(await (await backup).path(), "utf8"), "窗口一的草稿");
  await page.setViewportSize({ width: 375, height: 900 });
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  if (process.env.MADP_E2E_EVIDENCE_DIR) {
    await mkdir(process.env.MADP_E2E_EVIDENCE_DIR, { recursive: true });
    await workspace.locator(".file-preview").screenshot({
      path: join(process.env.MADP_E2E_EVIDENCE_DIR, "editor-conflict.png"), animations: "disabled",
    });
  }
  await workspace.getByRole("button", { name: "已核对，继续编辑草稿" }).click();
  await editor.fill("窗口二的新内容 + 窗口一的草稿");
  await save.click();
  await workspace.getByText("已保存修改").waitFor();
  assert.equal(await readFile(target, "utf8"), "窗口二的新内容 + 窗口一的草稿");
  await page.setViewportSize({ width: 1280, height: 900 });

  // A stale diff must not overwrite an external edit. A confirmed fresh restore updates both panels.
  await page.getByRole("button", { name: "交付记录" }).click();
  const history = page.getByRole("region", { name: "交付记录" });
  await history.getByRole("button", { name: "对比工作区" }).click();
  await history.locator(".delivery-changes summary").click();
  await history.getByRole("button", { name: "恢复到工作区" }).click();
  await writeFile(target, "外部编辑\r\n");
  await history.getByRole("button", { name: "确认恢复" }).click();
  await history.getByRole("alert").filter({ hasText: "刷新差异" }).waitFor();
  assert.equal(await readFile(target, "utf8"), "外部编辑\r\n");
  await history.getByRole("button", { name: "刷新差异" }).click();
  await history.locator(".delivery-changes summary").click();
  await history.getByRole("button", { name: "恢复到工作区" }).click();
  await history.getByRole("button", { name: "确认恢复" }).click();
  await history.getByText("两个版本的文件内容相同。").waitFor();
  await workspace.getByText("成果验收：你好，世界！").waitFor();
  assert.equal(await readFile(target, "utf8"), "成果验收：你好，世界！\n");

  // Preserve a draft even when a confirmed restore replaces its source in the same tab.
  await writeFile(target, "第一行\r\n第二行\r\n");
  await workspace.getByRole("button", { name: "刷新文件" }).click();
  await workspace.locator("pre code").getByText("第一行").waitFor();
  await workspace.getByRole("button", { name: "编辑文件" }).click();
  await editor.fill("改过的第一行\n第二行\n");
  await save.click();
  await history.locator(".delivery-changes summary").click();
  assert.equal(await readFile(target, "utf8"), "改过的第一行\r\n第二行\r\n");
  await workspace.getByRole("button", { name: "编辑文件" }).click();
  await editor.fill("恢复前未保存的内容");
  await history.getByRole("button", { name: "恢复到工作区" }).click();
  await history.getByRole("button", { name: "确认恢复" }).click();
  await workspace.getByText("工作区文件已变化，草稿仍保留。").waitFor();
  assert.equal(await editor.inputValue(), "恢复前未保存的内容");
  assert(await save.isDisabled());
  page.once("dialog", dialog => dialog.accept());
  await workspace.getByRole("button", { name: "放弃草稿" }).click();
  await workspace.locator("pre code").getByText("成果验收：你好，世界！").waitFor();

  // 4. 测试 ⌘K 快捷命令面板跳转回项目列表
  await page.getByRole("button", { name: /快捷命令/ }).click();
  const palette = page.getByRole("dialog", { name: "快捷命令面板" });
  await palette.waitFor();
  await palette.getByLabel("搜索命令或项目").fill("返回项目列表");
  await palette.getByRole("option", { name: /返回项目列表/ }).click();
  await page.getByRole("heading", { name: "项目列表" }).waitFor();
  assert.ok(created.id);
});

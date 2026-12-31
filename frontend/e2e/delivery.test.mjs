import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { once } from "node:events";
import { access, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer as createTCPServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { after, before, describe, test } from "node:test";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { browserType } from "./browser.mjs";
import { createServer as createViteServer } from "vite";

const backendDir = fileURLToPath(new URL("../../backend/", import.meta.url));
const frontendDir = fileURLToPath(new URL("../", import.meta.url));
const python = resolve(process.env.MADP_E2E_PYTHON || join(backendDir, ".venv/bin/python"));
const evidenceDir = process.env.MADP_E2E_EVIDENCE_DIR;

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

async function json(response, status = 200) {
  const body = await response.json();
  assert.equal(response.status(), status, JSON.stringify(body));
  return body;
}

async function exists(path) {
  return access(path).then(() => true, () => false);
}

const projectURL = (base, id) => base + "/#/projects/" + id;
const projectAPI = (id) => "/api/projects/" + id;
const byRole = (project, role) => project.tasks.find((task) => task.agent_role === role);
const retained = ({ id, output_data, dependency_ids, finished_at }) => ({
  id, output_data, dependency_ids: [...dependency_ids].sort(), finished_at,
});
const getProject = async (page, id) => json(await page.request.get(projectAPI(id)));

async function history(page, id, after = 0) {
  const events = [];
  while (true) {
    const pageEvents = await json(await page.request.get(projectAPI(id) + "/events", {
      params: { after_seq: after },
    }));
    if (!pageEvents.length) return events;
    events.push(...pageEvents);
    after = pageEvents.at(-1).seq + 1;
  }
}

function renderedSeqs(page) {
  return page.getByRole("log").locator("[data-event-seq]").evaluateAll(
    (nodes) => nodes.map((node) => Number(node.dataset.eventSeq)),
  );
}

async function evidence(page, filename) {
  if (!evidenceDir) return;
  await page.mouse.move(0, 0);
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
  await page.screenshot({ path: join(evidenceDir, filename), fullPage: true, animations: "disabled" });
}

async function verifyFile(page, scope, label, filename, content) {
  const downloading = page.waitForEvent("download", { timeout: 8000 });
  await scope.getByRole("button", { name: label, exact: true }).click();
  const download = await downloading;
  assert.equal(download.suggestedFilename(), filename);
  assert.deepEqual(await readFile(await download.path()), Buffer.from(content));
}

describe("integrated demo with FastAPI, SQLite, Vite and " + browserType.name(), { concurrency: false }, () => {
  // Each scenario has its own deadline. Sharing the browser and backend
  // must not let one slow project exhaust the time available to all others.
  const scenario = (name, run) => test(name, { timeout: 90000 }, run);
  let state;
  let base;
  let backendPort;
  let backendURL;
  const log = [];
  const pageErrors = [];
  let backend;
  let vite;
  let browser;

  async function startBackend() {
    backend = spawn(python, ["tests/browser_fixture.py"], {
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
    backend.stdout.on("data", (data) => log.push(data.toString()));
    backend.stderr.on("data", (data) => log.push(data.toString()));
    backend.on("error", (error) => log.push(String(error)));
    await until("backend health", async () => {
      if (backend.exitCode !== null || backend.signalCode !== null) {
        throw new Error(log.join(""));
      }
      return fetch(backendURL + "/health").then((r) => r.ok, () => false);
    });
  }

  async function stopBackend(signal) {
    if (!backend?.pid || backend.exitCode !== null || backend.signalCode !== null) return;
    const exited = once(backend, "exit");
    backend.kill(signal);
    const [, received] = await exited;
    if (signal === "SIGKILL") assert.equal(received, signal);
  }

  before(async () => {
    state = await mkdtemp(join(tmpdir(), "madp-browser-"));
    if (evidenceDir) await mkdir(evidenceDir, { recursive: true });
    backendPort = await availablePort();
    backendURL = "http://127.0.0.1:" + backendPort;
    await startBackend();
    const vitePort = await availablePort();
    vite = await createViteServer({
      root: frontendDir,
      // 使用仓库里的 Vite 代理配置，测试进程无需文件监听和热更新。
      server: {
        host: "127.0.0.1", port: vitePort, strictPort: true, watch: null, hmr: false,
        proxy: { "/api": { target: backendURL }, "/ws": { target: backendURL } },
      },
    });
    await vite.listen();
    base = "http://127.0.0.1:" + vite.httpServer.address().port;
    browser = await browserType.launch();
  }, { timeout: 90000 });

  after(async () => {
    try {
      await browser?.close();
      await vite?.close();
      await stopBackend("SIGTERM");
      if (evidenceDir) await writeFile(join(evidenceDir, "backend.log"), log.join(""));
      assert.deepEqual(pageErrors, []);
    } finally {
      if (state) await rm(state, { recursive: true, force: true });
    }
  }, { timeout: 30000 });

  async function openPage() {
    const context = await browser.newContext({ baseURL: base, acceptDownloads: true });
    const page = await context.newPage();
    page.on("pageerror", (error) => pageErrors.push(error.message));
    return page;
  }

  async function createProject(page, name, requirement) {
    return json(await page.request.post("/api/projects", {
      data: { name, requirement, config: { acceptance_flag: "配置保留" } },
    }), 201);
  }

  scenario("workspace templates, responsive views and paginated searches use real projects", async s => {
    const page = await openPage();
    s.after(() => page.context().close());
    page.setDefaultTimeout(6000);
    const button = name => page.getByRole("button", { name, exact: typeof name === "string" });
    const rows = page.locator(".project-row");
    await page.goto(base);
    await button(/个人词汇练习/).click();
    assert.equal(await page.locator("#project-name").inputValue(), "每日词汇复习助手");
    page.once("dialog", d => d.accept());
    await button("清除草稿").click();
    await button("收起表单").click();
    for (let i = 0; i < 13; i++) {
      const title = i === 0 ? "A".repeat(255) : "排期 " + String(i).padStart(2, "0");
      await createProject(page, title, "日程".repeat(180) + "仓库%_" + i);
    }
    await page.reload();
    await page.getByText("第 1 / 2 页").waitFor();
    assert.equal(await rows.count(), 12);
    assert.match(await rows.first().innerText(), /排期 12/);
    await page.getByLabel("项目排序").selectOption("name");
    await rows.first().getByText("A".repeat(255)).waitFor();
    await button("待启动").click();
    await page.getByText("匹配 13 / 13 个项目").waitFor();
    for (const width of [320, 360, 390, 768, 1024, 1280, 1440]) {
      await page.setViewportSize({ width, height: 844 });
      await page.emulateMedia({ colorScheme: width === 768 ? "dark" : "light", reducedMotion: "reduce" });
      for (const name of ["卡片视图", "列表视图"]) {
        await button(name).click();
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), name + width);
        assert(await rows.first().evaluate(el => el.scrollWidth <= el.clientWidth), name + width);
      }
    }
    await button("下一页").click();
    await page.getByText("第 2 / 2 页").waitFor();
    assert.equal(await rows.count(), 1);
    await rows.first().click();
    await page.getByRole("heading", { name: "排期 12" }).waitFor();
    const brief = page.locator("#project-brief");
    assert(await brief.evaluate(el => el.scrollHeight > el.clientHeight));
    await button("展开完整需求").click();
    assert(await brief.evaluate(el => el.scrollHeight === el.clientHeight));
    await button("收起需求").click();
    await button(/返回列表/).click();
    await page.getByText("第 2 / 2 页").waitFor();
    assert.equal(await button("列表视图").getAttribute("aria-pressed"), "true");
    assert.equal(await button("待启动").getAttribute("aria-pressed"), "true");
    await page.getByRole("searchbox", { name: "搜索项目" }).fill("仓库%_11");
    await page.getByText("匹配 1 / 13 个项目").waitFor();
    assert.match(await rows.innerText(), /排期 11/);
    await button(/查看失败/).click();
    await page.getByText("匹配 0 / 13 个项目").waitFor();
    await button("清空筛选").click();
    await page.getByText("第 1 / 2 页").waitFor();
    await page.reload();
    await page.locator('.project-list[data-layout="list"]').waitFor();

    // A committed create can lose its response on the way back to the browser.
    // Reload the draft and retry against the real API, not a stubbed receipt.
    await button("新建项目").click();
    await page.locator("#project-name").fill("断线重试");
    await page.locator("#project-requirement").fill("验收创建时断线");
    let created;
    const keys = [];
    await page.route("**/api/projects", async route => {
      keys.push(route.request().headers()["idempotency-key"]);
      if (keys.length > 1) return route.continue();
      const result = await route.fetch();
      created = await json(result, 201);
      return route.abort();
    });
    await button("创建项目").click();
    await page.getByText(/上次创建尚未确认/).waitFor();
    page.once("dialog", dialog => dialog.accept());
    await button("库存台账").click();
    await button("撤销套用").click();
    await page.getByText(/上次创建尚未确认/).waitFor();
    await page.reload();
    await page.getByText(/上次创建尚未确认/).waitFor();
    assert.equal(await page.locator("#project-name").inputValue(), "断线重试");
    await button("创建项目").click();
    await page.getByRole("heading", { name: "断线重试" }).waitFor();
    assert.equal(new URL(page.url()).hash, "#/projects/" + created.id);
    assert.match(keys[0], /^[a-f0-9]{32}$/);
    assert.deepEqual(keys, [keys[0], keys[0]]);
    assert.equal(await page.evaluate(() => sessionStorage.getItem("madp:project-draft:v1")), null);
    const projects = await json(await page.request.get("/api/projects"));
    assert.equal(projects.filter(p => p.name === "断线重试").length, 1);
  });

  scenario("concurrent project edits merge selected fields without losing the latest plan", async s => {
    const page = await openPage();
    s.after(() => page.context().close());
    const other = await openPage();
    s.after(() => other.context().close());
    page.setDefaultTimeout(8000);
    other.setDefaultTimeout(8000);
    const { id } = await createProject(page, "并行编辑", "验收原始需求");
    for (const tab of [page, other]) {
      await tab.goto(projectURL(base, id));
      await tab.getByRole("button", { name: "编辑项目" }).click();
      await tab.locator("#edit-skill-acceptance-plan").waitFor();
    }
    await page.getByLabel("项目名称", { exact: true }).fill("本地改名");
    await page.locator("#edit-skill-webapp-testing").check();
    await page.getByRole("button", { name: "收起编辑" }).click();
    await page.getByRole("button", { name: "继续编辑草稿" }).click();
    assert.equal(await page.locator("#edit-project-name").inputValue(), "本地改名");
    await other.locator("#edit-project-req").fill("验收新版需求");
    await other.locator("#edit-skill-acceptance-plan").check();
    await other.getByRole("button", { name: "保存修改" }).click();
    await other.getByText("项目信息已更新").waitFor();
    await page.getByRole("button", { name: "保存修改" }).click();
    const form = page.getByRole("form", { name: "编辑项目信息" });
    await form.getByText("项目已更新，你的草稿仍保留。").waitFor();
    assert(await form.getByRole("button", { name: "保存修改" }).isDisabled());
    assert.equal((await getProject(page, id)).name, "并行编辑");
    await page.setViewportSize({ width: 375, height: 900 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    if (evidenceDir) await form.screenshot({ path: join(evidenceDir, "project-conflict.png"), animations: "disabled" });
    await form.getByRole("button", { name: "合并到草稿" }).click();
    assert.equal(await page.locator("#edit-project-req").inputValue(), "验收新版需求");
    assert(await page.locator("#edit-skill-acceptance-plan").isChecked());
    assert(await page.locator("#edit-skill-webapp-testing").isChecked());
    await form.getByRole("button", { name: "保存修改" }).click();
    await page.getByText("项目信息已更新").waitFor();
    const final = await getProject(page, id);
    assert.equal(final.name, "本地改名");
    assert.equal(final.requirement, "验收新版需求");
    assert.deepEqual(final.config.skill_ids, ["acceptance-plan", "webapp-testing"]);
    assert.deepEqual(final.tasks[0].input_data, { project_name: final.name, requirement: final.requirement });
    await other.getByRole("button", { name: "运行 Agent" }).click();
    await other.getByText(/项目信息已变化/).waitFor();
    assert.equal((await getProject(other, id)).status, "planning");
  });

  scenario("deleted skill stays visible and can be removed without blocking renames", async s => {
    const page = await openPage();
    s.after(() => page.context().close());
    page.setDefaultTimeout(8000);
    const name = "obsolete-skill";
    await json(await page.request.post("/api/skills", { data: {
      name, title: "旧技能", description: "测试", roles: ["backend"], instructions: "测试指令",
    } }), 201);
    const { id } = await json(await page.request.post("/api/projects", { data: {
      name: "旧项目", requirement: "验收技能", config: { skill_ids: [name] },
    } }), 201);
    await json(await page.request.delete("/api/skills/" + name));
    await page.goto(projectURL(base, id));
    await page.getByRole("button", { name: "编辑项目" }).click();
    await page.getByText(name + " · 不可用").waitFor();
    await page.locator("#edit-project-name").fill("新名称");
    await page.getByRole("button", { name: "保存修改" }).click();
    await page.getByText("项目信息已更新").waitFor();
    assert.deepEqual((await getProject(page, id)).config.skill_ids, [name]);
    await page.getByRole("button", { name: "编辑项目" }).click();
    const removed = page.getByRole("checkbox", { name: /obsolete-skill/ });
    await removed.uncheck();
    await removed.check();
    await removed.uncheck();
    await page.locator("#edit-skill-webapp-testing").check();
    await page.getByRole("button", { name: "保存修改" }).click();
    await page.getByText("项目信息已更新").waitFor();
    assert.deepEqual((await getProject(page, id)).config.skill_ids, ["webapp-testing"]);
  });

  scenario("reconnect recovers a failed detail request without new events", async (s) => {
    const page = await openPage();
    s.after(() => page.context().close());
    const { id, name } = await createProject(page, "详情恢复验收", "等待网络恢复");
    let offline = true;
    await page.route("**" + projectAPI(id) + "?include_inputs=false", (route) => offline
      ? route.fulfill({ status: 503, json: { detail: "详情暂不可用" } })
      : route.continue());
    await page.routeWebSocket(/\/ws\/projects\//, (socket) => {
      if (offline) return socket.close();
      // Keep the recovered connection idle so no replay can trigger a refresh.
      socket.onMessage(() => {});
    });
    await page.goto(projectURL(base, id));
    await page.getByRole("alert").filter({ hasText: "详情暂不可用" }).waitFor({ timeout: 5000 });
    offline = false;
    await page.getByRole("heading", { name }).waitFor({ timeout: 5000 });
    assert.equal(await page.getByRole("alert").count(), 0);
  });

  scenario("create, run, preview UTF-8 and download exact ZIP bytes", async (s) => {
    const page = await openPage();
    s.after(() => page.context().close());
    await page.goto(base);
    await page.getByRole("button", { name: /新建项目/ }).click();
    await page.getByRole("textbox", { name: "项目名称", exact: true }).fill("成果交付验收");
    const planSkill = page.getByRole("checkbox", { name: /验收驱动的计划/ });
    const webSkill = page.getByRole("checkbox", { name: /Web 应用可测性/ });
    await planSkill.waitFor();
    assert(await webSkill.isChecked());
    await planSkill.uncheck();
    await page.getByPlaceholder("描述你的软件需求...").fill("验收中文成果生成");
    const created = page.waitForResponse((r) => r.url().endsWith("/api/projects") && r.request().method() === "POST");
    await page.getByRole("button", { name: "创建项目", exact: true }).click();
    const { id, status, config } = await json(await created, 201);
    assert.deepEqual(config.skill_ids, ["webapp-testing", "verification-before-completion"]);
    assert.equal(status, "planning");
    assert.deepEqual(await json(await page.request.get(projectAPI(id) + "/artifacts")), { files: [] });
    await page.getByText("暂无可用成果文件", { exact: true }).waitFor();
    assert(await page.getByRole("button", { name: "下载 ZIP" }).isDisabled());
    await page.getByRole("button", { name: "运行 Agent" }).click();
    await page.getByText("7/7 已完成", { exact: true }).waitFor();
    await page.getByText(/本次运行 Token 用量 [1-9]/).waitFor();
    await page.getByText("project_completed", { exact: true }).waitFor();
    assert.equal(byRole(await getProject(page, id), "test").output_data.passed, 1);
    assert.equal(await page.getByText("技能 · webapp-testing", { exact: true }).count(), 2);
    assert.equal(await page.getByText("技能 · acceptance-plan", { exact: true }).count(), 0);

    await page.getByRole("button", { name: "架构设计 ›" }).click();
    await page.getByText("查看任务产出").click();
    await page.getByRole("region", { name: "任务详情" }).getByText(/api_design/).waitFor();
    await page.getByRole("searchbox", { name: "筛选事件类型" }).fill("agent_completed");
    assert.equal(await page.getByRole("log").locator("[data-event-seq]").count(), 1);
    await page.getByRole("button", { name: "查看该任务的执行记录" }).click();
    const runs = page.getByRole("region", { name: "运行记录" });
    await runs.getByText(/Agent 执行记录 · 1 次/).waitFor();
    await runs.getByRole("combobox", { name: "按任务筛选运行记录" }).selectOption("");
    await runs.getByText(/Agent 执行记录 · 7 次/).waitFor();
    assert.equal(await runs.getByRole("article").count(), 7);
    await page.setViewportSize({ width: 390, height: 844 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.getByRole("button", { name: "测试与审查" }).click();
    await page.getByText("通过 1", { exact: true }).waitFor();
    await page.getByText("暂无审查结论").waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.getByRole("button", { name: "任务协作" }).click();
    await page.getByRole("button", { name: "取消筛选" }).click();
    await page.getByRole("searchbox", { name: "筛选事件类型" }).clear();
    await page.getByRole("button", { name: "刷新文件" }).click();
    await page.getByRole("button", { name: /raw\.bin/ }).click();
    await page.getByRole("alert").filter({ hasText: "Only UTF-8 text can be previewed" }).waitFor();
    await verifyFile(page, page, "下载文件", "raw.bin", [0, 255, 16]);
    assert.equal(await page.getByRole("button", { name: /fixture-secret/ }).count(), 0);
    assert.equal((await page.request.get(projectAPI(id) + "/artifacts/file", {
      params: { path: "src/backend/.fixture-secret" },
    })).status(), 403);
    await page.getByRole("button", { name: /说明\.txt/ }).click();
    const chinese = "成果验收：你好，世界！\n";
    await page.locator("pre code").getByText(chinese.trim()).waitFor();
    assert.equal(await page.locator("pre code").textContent(), chinese);

    const downloading = page.waitForEvent("download");
    await page.getByRole("button", { name: "下载 ZIP" }).click();
    const download = await downloading;
    assert.equal(download.suggestedFilename(), "project-" + id + ".zip");
    const zipPath = join(state, "delivery.zip");
    await download.saveAs(zipPath);
    const archived = JSON.parse(execFileSync(python, [
      "-c",
      "import json,sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); print(json.dumps({n:z.read(n).hex() for n in z.namelist()}))",
      zipPath,
    ], { encoding: "utf8" }));
    const expected = {
      "src/backend/说明.txt": Buffer.from(chinese).toString("hex"),
      "src/backend/raw.bin": "00ff10",
      "src/backend/requirements.txt": Buffer.from("# No additional packages for this fixture\n").toString("hex"),
      "src/backend/tests/test_demo.py": Buffer.from("def test_delivery():\n    assert 2 + 2 == 4\n").toString("hex"),
      "src/frontend/index.html": Buffer.from("<p>验收前端</p>\n").toString("hex"),
    };
    assert.deepEqual(archived, expected);
    s.diagnostic("ZIP entries verified byte-for-byte: " + Object.keys(archived).join(", "));
    await evidence(page, "01-delivery.png");
  });

  scenario("REST fallback and a second iteration retain the original plan", async (s) => {
    const page = await openPage();
    s.after(() => page.context().close());
    const { id } = await createProject(page, "断线迭代验收", "验收离线事件同步");
    await page.routeWebSocket(/\/ws\/projects\//, socket => socket.close());
    await page.goto(projectURL(base, id));
    await page.getByRole("button", { name: "运行 Agent" }).click();
    await page.getByText("project_completed", { exact: true }).waitFor();
    await page.getByText("7/7 已完成", { exact: true }).waitFor();
    const before = await getProject(page, id);
    await page.getByRole("button", { name: "继续迭代" }).click();
    const feedback = page.getByLabel("补充需求或修改意见");
    await feedback.fill("保留已有页面并增加筛选");
    await json(await page.request.patch(projectAPI(id), { data: { name: "新版迭代项目" } }));
    const submit = page.getByRole("button", { name: "提交迭代并运行" });
    await submit.click();
    await page.getByText("项目已更新，迭代草稿仍保留。").waitFor();
    assert(await submit.isDisabled());
    assert.equal(await feedback.inputValue(), "保留已有页面并增加筛选");
    assert.equal((await getProject(page, id)).config.iterations, undefined);
    await page.getByRole("button", { name: "基于最新项目继续" }).click();
    await submit.click();
    await page.getByText("project_completed", { exact: true }).nth(1).waitFor();
    await page.getByText("7/7 已完成", { exact: true }).waitFor();
    const after = await getProject(page, id);
    assert.equal(after.status, "completed");
    assert.equal(after.config.iterations.length, 1);
    for (const role of ["pm", "architect"]) {
      assert.deepEqual(retained(byRole(before, role)), retained(byRole(after, role)));
    }
    const rest = await history(page, id);
    assert.deepEqual(await renderedSeqs(page), rest.map(e => e.seq));
    await page.getByRole("searchbox", { name: "筛选事件类型" }).fill("后端开发");
    assert((await renderedSeqs(page)).length > 0);
    assert((await renderedSeqs(page)).length < rest.length);
    await page.setViewportSize({ width: 375, height: 812 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.equal(await page.getByText(/已启动第 .* 轮增量迭代/).count(), 0);
    assert(await page.locator(".project-heading .actions button").evaluateAll(buttons =>
      buttons.length === 3 && buttons.every(button => button.getBoundingClientRect().height >= 44)));
    const budget = page.locator(".run-budget");
    await budget.locator("summary").click();
    const inspect = budget.getByRole("button", { name: "查看本次执行记录" });
    assert(await inspect.evaluate(node => !node.closest(".actions") && node.getBoundingClientRect().height >= 44));
    assert.equal(await page.locator(".project-heading .actions button").count(), 3);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await budget.locator("summary").click();
    await evidence(page, "05-mobile-iteration.png");
    const receipt = page.getByRole("region", { name: "本次交付" });
    await receipt.getByText("测试通过 1 / 1", { exact: true }).waitFor();
    const scopeHint = receipt.getByText("仅统计后端用例 · 查看网页自检步骤");
    assert(await scopeHint.evaluate(node => node.getBoundingClientRect().height >= 44));
    await scopeHint.press("Enter");
    await receipt.getByText(/连续提交两笔不同的数据/).waitFor();
    await receipt.getByText(/慢网下交替操作两个表单/).waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    const scopeReport = await (await page.request.get(projectAPI(id) + "/report")).text();
    assert.match(scopeReport, /本节统计后端 pytest 用例。网页交互需另行验证/);
    await scopeHint.press("Enter");
    // The scripted review in browser_fixture succeeds without recording a verdict.
    await receipt.getByText("未记录审查结论", { exact: true }).waitFor();
    assert.equal(await receipt.getByText("审查通过", { exact: true }).count(), 0);
    await receipt.getByRole("button", { name: "版本详情" }).click();
    const deliveries = page.getByRole("region", { name: "交付记录" });
    assert.equal(await deliveries.getByRole("article").count(), 2);
    await deliveries.getByText("第 2 次运行 · 迭代 #1").waitFor();
    await deliveries.getByText("保留已有页面并增加筛选").waitFor();
    assert.equal(await deliveries.getByText("测试通过 1 / 1", { exact: true }).count(), 2);
    const starts = rest.filter(e => e.type === "project_started");
    assert.equal(starts.length, 2);
    const searchDeliveries = deliveries.getByRole("searchbox", { name: "搜索交付记录" });
    await searchDeliveries.fill("#1");
    await deliveries.getByRole("button", { name: /失败 0/ }).click();
    await deliveries.getByText(/没有符合条件的记录/).waitFor();
    await receipt.getByRole("button", { name: "版本详情" }).click();
    assert.equal(await searchDeliveries.inputValue(), "");
    assert.equal(await deliveries.getByRole("article").count(), 2);
    await deliveries.getByRole("button", { name: "查看第 2 次运行的执行记录" }).click();
    const runs = page.getByRole("region", { name: "运行记录" });
    const scope = runs.getByRole("combobox", { name: "运行轮次" });
    await runs.getByRole("heading", { name: "Agent 执行记录 · 5 次" }).waitFor();
    assert.equal(await scope.inputValue(), String(starts[1].seq));
    assert.ok(page.url().endsWith("/runs?start=" + starts[1].seq));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await runs.getByRole("button", { name: "失败", exact: true }).click();
    await runs.getByRole("heading", { name: "Agent 执行记录 · 0 次" }).waitFor();
    await budget.locator("summary").click();
    await inspect.click();
    await runs.getByRole("heading", { name: "Agent 执行记录 · 5 次" }).waitFor();
    assert.equal(await scope.inputValue(), String(starts[1].seq));
    assert(await page.getByRole("button", { name: "运行历史", exact: true }).evaluate(el => el === document.activeElement));
    await evidence(page, "run-iteration.png");
    await page.reload();
    await runs.getByRole("heading", { name: "Agent 执行记录 · 5 次" }).waitFor();
    await runs.getByRole("button", { name: "成功", exact: true }).click();
    await scope.selectOption(String(starts[0].seq));
    await runs.getByRole("heading", { name: "Agent 执行记录 · 7 次" }).waitFor();
    assert.equal(await runs.getByRole("button", { name: "成功", pressed: true }).count(), 1);
    await page.goBack();
    await runs.getByRole("heading", { name: "Agent 执行记录 · 5 次" }).waitFor();
    await runs.getByRole("button", { name: "清除筛选" }).click();
    await runs.getByRole("heading", { name: "Agent 执行记录 · 12 次" }).waitFor();
    assert.equal(await scope.inputValue(), "");
    await page.getByRole("button", { name: "交付记录" }).click();
    await deliveries.getByText("第 2 次运行 · 迭代 #1").waitFor();
    const versions = deliveries.getByRole("article");
    await versions.first().getByRole("button", { name: "对比版本" }).click();
    await versions.first().getByText("共 1 个变更文件", { exact: false }).waitFor();
    await versions.first().locator(".delivery-changes summary").click();
    await versions.first().getByText("+<p>验收前端 · 新增筛选</p>", { exact: true }).waitFor();
    await verifyFile(page, versions.first(), "下载第 1 次文件", "run-1-index.html", "<p>验收前端</p>\n");
    await verifyFile(page, versions.first(), "下载第 2 次文件", "run-2-index.html", "<p>验收前端 · 新增筛选</p>\n");
    const download = page.waitForEvent("download");
    await versions.last().getByRole("button", { name: "下载此版本 ZIP" }).click();
    const oldZip = join(state, "first-delivery.zip");
    await (await download).saveAs(oldZip);
    assert.equal(await versions.last().locator(".zip-result code").textContent(),
      createHash("sha256").update(await readFile(oldZip)).digest("hex"));
    assert.equal(execFileSync(python, ["-c",
      "import sys,zipfile; print(zipfile.ZipFile(sys.argv[1]).read('src/frontend/index.html').decode().strip())",
      oldZip], { encoding: "utf8" }).trim(), "<p>验收前端</p>");
    await evidence(page, "06-version-diff.png");
    const current = versions.first();
    await current.getByRole("button", { name: "对比工作区" }).click();
    await current.getByText("两个版本的文件内容相同。").waitFor();
    const local = join(state, "workspace", "projects", id, "src/frontend/index.html");
    await writeFile(local, "<p>本地手动修改</p>\n");
    const snapshot = page.waitForEvent("download");
    await receipt.getByRole("button", { name: "下载交付 ZIP" }).click();
    const archive = await snapshot;
    const digest = createHash("sha256").update(await readFile(await archive.path())).digest("hex");
    assert.equal(await receipt.locator(".zip-result code").textContent(), digest);
    const repeat = page.waitForEvent("download");
    await current.getByRole("button", { name: "下载此版本 ZIP" }).click();
    assert.deepEqual(await readFile(await (await repeat).path()), await readFile(await archive.path()));
    assert.equal(await current.locator(".zip-result code").textContent(), digest);
    assert.match(archive.suggestedFilename(), /-run-2-[a-f0-9]{10}\.zip$/);
    assert.equal(execFileSync(python, ["-c",
      "import sys,zipfile; print(zipfile.ZipFile(sys.argv[1]).read('src/frontend/index.html').decode().strip())",
      await archive.path()], { encoding: "utf8" }).trim(), "<p>验收前端 · 新增筛选</p>");
    await current.getByRole("button", { name: "刷新差异" }).click();
    await current.locator(".delivery-changes summary").click();
    await current.getByText("+<p>本地手动修改</p>", { exact: true }).waitFor();
    await verifyFile(page, current, "下载工作区文件", "index.html", "<p>本地手动修改</p>\n");
    await verifyFile(page, current, "下载第 2 次文件", "run-2-index.html", "<p>验收前端 · 新增筛选</p>\n");
    await evidence(page, "07-workspace-diff.png");
    await current.getByRole("button", { name: "浏览文件" }).click();
    const files = current.getByRole("region", { name: "第 2 次运行的文件" });
    const query = files.getByRole("searchbox", { name: "筛选版本文件" });
    await query.fill("说明");
    await files.getByRole("button", { name: /说明\.txt/ }).click();
    await files.getByText("成果验收：你好，世界！").waitFor();
    await verifyFile(page, files, "下载文件", "run-2-说明.txt", "成果验收：你好，世界！\n");
    await query.clear();
    await files.getByRole("button", { name: /raw\.bin/ }).click();
    await files.getByRole("alert").filter({ hasText: "Only UTF-8" }).waitFor();
    await verifyFile(page, files, "下载文件", "run-2-raw.bin", [0, 255, 16]);
    await files.getByRole("button", { name: /index\.html/ }).click();
    await files.getByText("<p>验收前端 · 新增筛选</p>").waitFor();
    await files.getByRole("button", { name: "沙箱预览" }).click();
    await files.frameLocator("iframe").getByText("验收前端 · 新增筛选", { exact: true }).waitFor();
    await files.getByRole("button", { name: "源码" }).click();
    assert.equal(await files.getByRole("button", { name: /试跑/ }).count(), 0);
    assert.equal(await readFile(local, "utf8"), "<p>本地手动修改</p>\n");
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    if (evidenceDir) {
      for (const [width, name] of [[375, "08-history-mobile"], [1280, "09-history-desktop"]]) {
        await page.setViewportSize({ width, height: 1050 });
        await current.evaluate(el => el.scrollIntoView({ block: "center", behavior: "instant" }));
        await current.screenshot({ path: join(evidenceDir, name + ".png"), animations: "disabled" });
      }
    }
    await page.setViewportSize({ width: 375, height: 960 });
    const first = versions.last();
    await first.getByRole("button", { name: "从此版本新建项目" }).click();
    const form = first.getByRole("form", { name: "从交付新建项目" });
    const create = form.getByRole("button", { name: "创建并打开副本" });
    assert(await create.isDisabled());
    await form.getByLabel("新项目名称").fill("旧版独立副本");
    await form.getByLabel("新项目需求").fill("验收保留初版页面，新增收藏功能");
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await first.getByRole("button", { name: "收起新建表单" }).click();
    await first.getByRole("button", { name: "从此版本新建项目" }).click();
    assert.equal(await form.getByLabel("新项目需求").inputValue(), "验收保留初版页面，新增收藏功能");
    if (evidenceDir) await first.screenshot({ path: join(evidenceDir, "10-fork.png"), animations: "disabled" });
    await create.click();
    await page.getByRole("heading", { name: "旧版独立副本" }).waitFor();
    const copyId = page.url().split("/").at(-1);
    assert.notEqual(copyId, id);
    const copy = await getProject(page, copyId);
    assert.equal(copy.status, "planning");
    assert.equal(copy.config.forked_from.project_id, id);
    assert.equal(await readFile(join(copy.workspace_path, "src/frontend/index.html"), "utf8"), "<p>验收前端</p>\n");
    await page.getByRole("button", { name: "运行 Agent" }).click();
    await page.getByText("project_completed", { exact: true }).waitFor();
    assert.equal((await getProject(page, copyId)).status, "completed");
    await page.getByRole("link", { name: /来源项目/ }).click();
    await page.getByRole("heading", { name: "新版迭代项目" }).waitFor();
    assert.equal(await readFile(local, "utf8"), "<p>本地手动修改</p>\n");
  });

  scenario("reject mismatched Git snapshots and retest manual edits without regenerating", async s => {
    const page = await openPage();
    s.after(() => page.context().close());
    page.setDefaultTimeout(12000);
    const { id, workspace_path: root } = await createProject(page, "交付一致性", "验收重试前的源码变化");
    const ignore = join(root, ".gitignore");
    const defaults = ".agent/\n.env\n.venv/\n__pycache__/\n.pytest_cache/\n";
    await writeFile(ignore, defaults + "src/backend/说明.txt\n");
    await page.goto(projectURL(base, id));
    await page.getByRole("button", { name: "运行 Agent" }).click();
    await page.getByRole("button", { name: "重新运行" }).waitFor();
    const failed = await getProject(page, id);
    assert.match(byRole(failed, "git").error, /源码与测试版本不一致/);
    assert.equal(byRole(failed, "test").status, "success");
    await writeFile(ignore, defaults);
    const source = join(root, "src/backend/说明.txt");
    await writeFile(source, "手工修订后的内容");
    await page.getByRole("button", { name: "重新运行" }).click();
    await page.getByText("project_completed", { exact: true }).waitFor();
    const events = await history(page, id);
    const roles = events.filter(e => e.type === "agent_started").map(e => e.payload.role);
    for (const role of ["pm", "architect", "frontend", "backend"]) assert.equal(roles.filter(r => r === role).length, 1);
    for (const role of ["test", "review", "git"]) assert.equal(roles.filter(r => r === role).length, 2);
    const completed = events.find(e => e.type === "project_completed");
    const file = await page.request.get(projectAPI(id) + "/deliveries/" + completed.seq + "/download", {
      params: { path: "src/backend/说明.txt" },
    });
    assert.equal(await file.text(), "手工修订后的内容");
    await page.getByRole("button", { name: "交付记录" }).click();
    const historyView = page.getByRole("region", { name: "交付记录" });
    await historyView.getByText("源码已变化，旧验证结果已失效").waitFor();
    assert.equal(await historyView.getByRole("button", { name: "下载此版本 ZIP" }).count(), 1);
    const report = await (await page.request.get(projectAPI(id) + "/report")).text();
    assert.match(report, /源码已变化 · 通过 1\/1/);
    if (evidenceDir) await historyView.screenshot({ path: join(evidenceDir, "retest.png"), animations: "disabled" });
  });

  scenario("failed generated tests keep diagnostics and block Git", async (s) => {
    const page = await openPage();
    s.after(() => page.context().close());
    const { id } = await createProject(page, "失败诊断验收", "验收断言失败与配置");
    await page.goto(projectURL(base, id));
    await page.getByRole("button", { name: "运行 Agent" }).click();
    await page.getByText("project_failed", { exact: true }).waitFor();
    const errorsOnly = page.getByRole("button", { name: "只看失败与阻塞" });
    await errorsOnly.click();
    const visibleTypes = await page.getByRole("log").locator(".event-row small").allTextContents();
    assert(visibleTypes.includes("project_failed"));
    assert(visibleTypes.every(type => type.endsWith("_failed") || type === "task_blocked"));
    await errorsOnly.click();
    await page.getByRole("log").getByText("project_started", { exact: true }).waitFor();
    await page.getByText("查看测试诊断", { exact: true }).click();
    await page.locator(".task-diagnostic pre").getByText(/fixture assertion failed/).waitFor();
    await page.getByRole("button", { name: "测试与审查" }).click();
    await page.getByText("失败 1", { exact: true }).waitFor();
    await page.getByText("已阻塞", { exact: true }).waitFor();
    await page.getByRole("button", { name: "定位报错 · tests/test_demo.py:2", exact: true }).click();
    await page.getByText(/测试报错位置 · 第 2 行/).waitFor();
    await page.getByLabel("文件源码").locator("mark", { hasText: "fixture assertion failed" }).waitFor();
    await evidence(page, "pytest-source-location.png");
    await page.getByRole("button", { name: "任务协作" }).click();
    const project = await getProject(page, id);
    assert.equal(byRole(project, "test").output_data.failed, 1);
    assert.equal(byRole(project, "review").status, "blocked");
    assert.equal(byRole(project, "git").status, "blocked");
    await page.evaluate(() => scrollTo(0, 0));
    await evidence(page, "04-failed-diagnostics.png");
    await page.getByRole("button", { name: "交付记录" }).click();
    const deliveries = page.getByRole("region", { name: "交付记录" });
    await deliveries.getByText("测试未通过 0 / 1 · 失败 1 · 退出码 1", { exact: true }).waitFor();
    assert.equal(await deliveries.getByText(/测试通过/).count(), 0);
    const report = await (await page.request.get(projectAPI(id) + "/report")).text();
    assert.match(report, /历次运行结果[\s\S]+未通过 · 通过 0\/1，失败 1/);
    await evidence(page, "failed-delivery-history.png");
  });

  scenario("concurrent run, cancel offline, and replay 2 pages without gaps or duplicates", async (s) => {
    const controller = await openPage();
    const observer = await openPage();
    s.after(() => Promise.all([controller.context().close(), observer.context().close()]));
    const { id } = await createProject(controller, "取消与事件验收", "验收暂停与配置");
    const cursorRequests = [];
    let offline = false;
    let observerSocket;
    await observer.routeWebSocket(/\/ws\/projects\//, (socket) => {
      cursorRequests.push(Number(new URL(socket.url()).searchParams.get("after_seq")));
      if (offline) return socket.close();
      observerSocket = socket;
      socket.connectToServer();
    });
    await Promise.all([observer.goto(projectURL(base, id)), controller.goto(projectURL(base, id))]);
    const starts = await Promise.all([controller, observer, controller].map(
      (page) => page.request.post(projectAPI(id) + "/run"),
    ));
    assert.deepEqual(starts.map((r) => r.status()).sort(), [200, 409, 409]);
    // The frontend finishes independently. Drain its last event before taking
    // the offline snapshot, including frames already delivered but not rendered.
    await until("paused backend and finished frontend", async () => {
      const project = await getProject(controller, id);
      return byRole(project, "backend")?.status === "running" && byRole(project, "frontend")?.status === "success";
    });
    const seen = (await history(controller, id)).map(event => event.seq);
    await until("observer caught up before disconnect", async () =>
      (await renderedSeqs(observer)).at(-1) === seen.at(-1));
    assert.deepEqual(await renderedSeqs(observer), seen);
    offline = true;
    await observerSocket.close();
    const { count } = await json(await controller.request.post("/api/e2e/projects/" + id + "/legacy-events"));
    await controller.getByRole("button", { name: "取消运行" }).click();
    await controller.getByText("project_cancelled", { exact: true }).waitFor();
    assert(await exists(join(state, "stopped-" + id)));
    assert.deepEqual(await renderedSeqs(observer), seen);
    const cancelled = await getProject(controller, id);
    assert.equal(cancelled.status, "cancelled");
    assert.equal(byRole(cancelled, "backend").status, "cancelled");
    assert.equal(byRole(cancelled, "pm").status, "success");
    assert.equal(byRole(cancelled, "architect").status, "success");

    const rest = await history(controller, id);
    assert(rest.length > 500);
    assert.equal(rest.filter((event) => event.type === "project_cancelled").length, 1);
    const legacy = rest.filter((event) => event.type === "legacy_fixture");
    assert.equal(legacy.length, count);
    assert(legacy.every((event) => event.payload.seq === event.seq && event.seq > 0));
    const inclusive = await json(await controller.request.get(projectAPI(id) + "/events", {
      params: { after_seq: seen.at(-1) },
    }));
    assert.equal(inclusive[0].seq, seen.at(-1));

    offline = false;
    await observer.getByText("project_cancelled", { exact: true }).waitFor();
    const seqs = rest.map((event) => event.seq);
    for (const page of [observer, controller]) {
      const latest = await renderedSeqs(page);
      assert.deepEqual(latest, seqs.slice(-100));
      const all = [...latest];
      const older = page.getByRole("button", { name: "更早事件" });
      while (await older.isEnabled()) {
        await older.click();
        const batch = await renderedSeqs(page);
        assert(batch.length > 0 && batch.length <= 100 && batch.at(-1) < all[0]);
        all.unshift(...batch);
      }
      assert.deepEqual(all, seqs);
      await page.getByRole("button", { name: "回到最新事件" }).click();
      assert.deepEqual(await renderedSeqs(page), latest);
    }
    assert.equal(new Set(seqs).size, seqs.length);
    assert(cursorRequests.slice(1).includes(seen.at(-1) + 1));
    const hash = createHash("sha256").update(JSON.stringify(seqs)).digest("hex");
    s.diagnostic("Two sessions and REST agreed on " + rest.length + " ordered events, including " + count +
      " legacy rows. Ordered cursor SHA-256: " + hash);
    await evidence(observer, "02-reconnected.png");
  });

  scenario("SIGKILL and restart preserve successful task IDs, outputs, and dependencies", async (s) => {
    const page = await openPage();
    s.after(() => page.context().close());
    const { id } = await createProject(page, "重启恢复验收", "验收暂停与配置");
    await page.goto(projectURL(base, id));
    await page.getByRole("button", { name: "运行 Agent" }).click();
    const interrupted = await until("backend running after PM, Architect, and Frontend finished", async () => {
      const project = await getProject(page, id);
      return byRole(project, "backend")?.status === "running" &&
        byRole(project, "frontend").status === "success" && project;
    });
    const roles = ["pm", "architect", "frontend"];
    const before = roles.map((role) => retained(byRole(interrupted, role)));
    assert.deepEqual(before[1].dependency_ids, [before[0].id]);
    assert.deepEqual(before[2].dependency_ids, [before[1].id]);
    await stopBackend("SIGKILL");
    assert.equal(await exists(join(state, "stopped-" + id)), false);
    await startBackend();
    await page.reload();
    await page.getByRole("button", { name: "重新运行" }).waitFor();
    const recovered = await getProject(page, id);
    assert.equal(recovered.status, "failed");
    assert.equal(byRole(recovered, "backend").status, "failed");
    assert.deepEqual(roles.map((role) => retained(byRole(recovered, role))), before);
    const recovery = (await history(page, id)).filter((event) => event.type === "project_failed");
    assert.equal(recovery.length, 1);
    assert.match(recovery[0].payload.reason, /backend restart/);

    await writeFile(join(state, "release-" + id), "");
    await page.getByRole("button", { name: "重新运行" }).click();
    await page.getByText("7/7 已完成", { exact: true }).waitFor();
    await page.getByText("project_completed", { exact: true }).waitFor();
    const completed = await getProject(page, id);
    assert.deepEqual(roles.map((role) => retained(byRole(completed, role))), before);
    assert.deepEqual(completed.tasks.map((task) => task.id).sort(), interrupted.tasks.map((task) => task.id).sort());
    const terminals = (await history(page, id)).filter((event) => /^project_(failed|completed|cancelled)$/.test(event.type));
    assert.deepEqual(terminals.map((event) => event.type), ["project_failed", "project_completed"]);
    s.diagnostic("SIGKILL left the SQLite file intact; one recovery event and one subsequent completion were recorded.");
    await evidence(page, "03-recovered.png");
  });
});

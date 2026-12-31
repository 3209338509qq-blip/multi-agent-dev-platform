import assert from "node:assert/strict";
import { test } from "node:test";
import { browserType } from "./browser.mjs";
import { workbenchOrigin } from "./workbench.mjs";

test("project navigation, diagnostics and draft protection", { timeout: 45000 }, async t => {
  const appOrigin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const url = appOrigin + "/#/projects/a";
  const path = "src/backend/app.py";

  async function open(s, project, view = "", content = "original") {
    const page = await browser.newPage({ viewport: { width: 360, height: 740 } });
    s.after(() => page.close());
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    s.after(() => assert.deepEqual(errors, []));
    let socket;
    await page.routeWebSocket(/\/ws\/projects\//, ws => { socket = ws; });
    await page.route("**/api/**", route => {
      const endpoint = new URL(route.request().url()).pathname.replace("/api/projects/a", "");
      const send = json => route.fulfill({ json });
      switch (endpoint) {
        case "/api/system/config": return send({ llm_model: "demo-model", llm_base_url: "https://example.invalid/v1",
          has_api_key: true, max_parallel_tasks: 1, project_token_budget: 2000, debug_max_rounds: 1 });
        case "/api/system/test-llm": return send({ ok: false, latency_ms: 52, error: "模型接口返回 HTTP 502，请检查上游服务" });
        case "": return send({ id: "a", name: "小仓库", status: "completed", config: {},
          requirement: "管理库存", tasks: [], updated_at: "2026-04-02T03:33:22Z", ...project });
        case "/metrics": return send({ total_runs: 0 });
        case "/artifacts": return send({ files: [{ path, size: 8 }] });
        case "/artifacts/file": return send({ path, size: content.length, content, revision: "v1" });
        case "/runs": return send({ total: 0, items: [] });
        case "/preview/status": return send({ running: false });
        default: return route.fulfill({ status: 404, json: {} });
      }
    });
    await page.goto(url + view);
    const nav = page.getByRole("navigation", { name: "项目视图" });
    await nav.waitFor();
    const tab = name => nav.getByRole("button", { name, exact: true });
    return { page, nav, tab, send: event => socket.send(JSON.stringify(event)) };
  }

  await t.test("unsaved code is never silently excluded from an iteration or rerun", async s => {
    const { page } = await open(s, { status: "failed" }, "/files");
    const click = name => page.getByRole("button", { name, exact: true }).click();
    const writes = [], messages = [];
    await page.route("**/api/projects/a/**", route => {
      if (route.request().method() !== "POST") return route.fallback();
      writes.push(route.request().url());
      return route.fulfill({ json: { status: "started", project_id: "different", iteration: 2 } });
    });
    page.on("dialog", dialog => {
      messages.push(dialog.message());
      return messages.length <= 2 ? dialog.dismiss() : dialog.accept();
    });
    await click(path);
    await click("编辑文件");
    const draft = page.getByLabel("编辑文件内容");
    await draft.fill("新代码，尚未保存");
    await click("重新运行");
    await click("继续迭代");
    const feedback = page.locator("#iterate-feedback");
    await feedback.fill("保留迭代需求");
    await click("提交迭代并运行");
    assert.equal(messages.length, 2);
    for (const message of messages) assert.match(message, /未保存的文件/);
    assert.deepEqual(writes, []);
    await click("提交迭代并运行");
    await page.getByText(/无法确认迭代是否启动/).waitFor();
    assert.equal(await feedback.inputValue(), "保留迭代需求");
    assert.equal(await draft.inputValue(), "新代码，尚未保存");
    assert.equal(writes.length, 1);
  });

  await t.test("file links and browser history retain edits, only leaving the project prompts", async s => {
    const { page, tab } = await open(s, {}, "/files");
    assert.equal(await tab("成果文件").getAttribute("aria-current"), "page");
    assert.equal(await page.getByRole("heading", { name: "任务进度" }).count(), 0);
    const dialogs = [];
    page.on("dialog", async dialog => { dialogs.push(dialog.message()); await dialog.dismiss(); });
    await page.getByRole("button", { name: path, exact: true }).click();
    await page.getByRole("button", { name: "编辑文件", exact: true }).click();
    const editor = page.getByLabel("编辑文件内容");
    await editor.fill("pending change");
    await tab("任务协作").click();
    await page.getByRole("heading", { name: "任务进度" }).waitFor();
    assert.equal(page.url(), url);
    await tab("运行历史").click();
    await page.getByRole("region", { name: "运行记录" }).waitFor();
    assert.equal(page.url(), url + "/runs");
    await page.goBack();
    await page.getByRole("heading", { name: "任务进度" }).waitFor();
    await page.goBack();
    await page.locator('[aria-label="成果文件"][aria-current="page"]').waitFor();
    assert.equal(await editor.inputValue(), "pending change");
    assert.deepEqual(dialogs, []);
    await tab("回到项目顶部").click();
    assert.equal(await page.evaluate(() => document.activeElement.id), "project-title");
    const denied = page.waitForEvent("dialog");
    await page.getByRole("button", { name: /返回列表/ }).click();
    await denied;
    await page.waitForURL(url + "/files");
    assert.equal(dialogs.length, 1);
    assert.equal(await editor.inputValue(), "pending change");
  });

  const task = { id: "t1", agent_role: "test", title: "业务测试", dependency_ids: [] };
  await t.test("a blocked repair shows the brief and failed cases without trusting error strings", async s => {
    const output = [
      "app.py:2: in test_second_leg", "E   assert 409 == 201",
      "FAILED tests/test_app.py::test_second_leg - AssertionError",
      "FAILED tests/test_app.py::test_arrival[lost]", "FAILED tests/test_app.py::test_arrival[paid]",
      "FAILED tests/test_app.py::test_arrival[paid]", "FAILED ../private.py::test_bad",
      "FAILED /tmp/app.py::test_bad", "FAILED https://example.invalid/app.py::test_bad",
    ].join("\n");
    const failure = { ...task, status: "failed", error: "测试可能发生冲突", output_data: {
      report_valid: true, passed: 87, failed: 4, total: 91, skipped: 0, output, repair_blocked: "test_conflict",
    } };
    const { page, tab } = await open(s, { status: "failed", requirement: "第 2 段发车 <b>按当前版本</b>",
      tasks: [failure, { ...failure, id: "other", output_data: { ...failure.output_data, repair_blocked: true } }],
    }, "", "首行\n校验步骤\n结尾");
    const blocked = page.getByRole("region", { name: "失败诊断" });
    await blocked.getByRole("button", { name: "查看质量报告" }).click();
    const comparison = page.getByRole("region", { name: "测试与需求核对" });
    await comparison.getByText("自动修复已停止").waitFor();
    assert.deepEqual(await comparison.getByRole("listitem").allTextContents(),
      ["test_second_leg", "test_arrival[lost]", "test_arrival[paid]"]);
    await comparison.getByText("对照原始需求").press("Enter");
    await comparison.getByText("第 2 段发车 <b>按当前版本</b>", { exact: true }).waitFor();
    assert.equal(await comparison.locator("a, b").count(), 0);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.getByRole("button", { name: "定位报错 · app.py:2" }).first().click();
    await page.getByLabel("文件源码").locator("mark", { hasText: "校验步骤" }).waitFor();
    await tab("测试与审查").click();
    assert(await comparison.locator("details").evaluate(el => el.open));
  });

  await t.test("pytest locations are bounded, deduplicated and opened only through the file inventory", async s => {
    const output = [
      "tests/test_app.py:194: in test_board", "E   KeyError: 5", "src/backend/tests/test_app.py:194: KeyError",
      "file src/backend/tests/test_app.py, line 55", "E       fixture 'client' not found",
      "file ../private.py, line 22", "file /tmp/private.py, line 22", "file src/frontend/app.py, line 2",
      "  ./app.py:2: in read_state", "/tmp/private.py:3: in test", "C:\\user\\a.py:4: in main",
      "../escape.py:5: in main", "tests/%2e%2e/private.py:6: in main", "src/frontend/app.py:7: in main",
      "tests/index.py:0: in test", "https://example.invalid/test.py:9: in forge", "tests/file.py:12345678: too big",
    ].join("\r\n");
    const { page, tab } = await open(s, { status: "failed", tasks: [
      { ...task, status: "failed", output_data: { passed: 59, failed: 2, skipped: 0, total: 61, report_valid: true, output } },
    ] }, "/quality", "开始\r\n读取票据状态\r\n完成");
    const reads = [];
    page.on("request", req => {
      if (req.url().includes("/artifacts/file?")) reads.push(new URL(req.url()).searchParams.get("path"));
    });
    const group = page.getByRole("group", { name: "测试报错位置" });
    await group.getByText(/核对对象的字段名和数组下标/).waitFor();
    await page.getByText("找不到测试夹具 client。请核对测试函数的参数名与 pytest 夹具的注册名。").waitFor();
    await group.getByRole("button", { name: "定位报错 · tests/test_app.py:55" }).waitFor();
    assert.equal(await group.getByRole("button").count(), 3);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await group.getByRole("button", { name: /test_app.py:194/ }).click();
    await page.getByText(/找不到测试报错指向的文件/).waitFor();
    assert.deepEqual(reads, []);
    await tab("测试与审查").click();
    await group.getByRole("button", { name: "定位报错 · app.py:2", exact: true }).press("Enter");
    await page.getByText(/测试报错位置 · 第 2 行/).waitFor();
    await page.getByLabel("文件源码").locator("mark", { hasText: "读取票据状态" }).waitFor();
    assert.deepEqual(reads, [path]);
  });

  await t.test("review issues navigate only to indexed sources, keeping drafts and CRLF line numbers", async s => {
    const issues = [
      { file: "backend/app.py", line: "L122-L127" }, { file: path, line: 800 },
      { file: "missing.py", line: 1 }, { file: "../app.py", line: 19 },
    ];
    const source = "前言\r\n" + "代码\r\n".repeat(120) + "核对库存\r\n结尾";
    const { page, tab } = await open(s, { tasks: [
      { ...task, agent_role: "review", status: "success", output_data: { issues } },
    ] }, "/quality", source);
    const reads = [];
    page.on("request", req => {
      if (req.url().includes("/artifacts/file?")) reads.push(new URL(req.url()).searchParams.get("path"));
    });
    async function locate(pattern) {
      await tab("测试与审查").click();
      const filter = page.getByRole("searchbox", { name: "搜索审查问题" });
      if (!await filter.isVisible()) await page.getByText("查看问题（4）").click();
      if (!reads.length) await filter.fill(".py");
      assert.equal(await filter.inputValue(), ".py");
      assert.equal(await page.getByRole("button", { name: /查看源码 ·/ }).count(), 3);
      await page.getByRole("button", { name: pattern }).click();
      await page.waitForURL(url + "/files");
    }
    await page.getByRole("searchbox", { name: "筛选成果文件" }).fill("does-not-match");
    await locate(/查看源码 · backend/);
    const pane = page.getByLabel("文件源码");
    await pane.locator("mark", { hasText: "核对库存" }).waitFor();
    await tab("任务协作").click();
    await page.getByRole("button", { name: "刷新文件", exact: true }).click();
    await tab("任务协作").focus();
    await pane.locator("mark", { hasText: "核对库存" }).waitFor();
    assert(await tab("任务协作").evaluate(el => el === document.activeElement));
    await tab("成果文件").click();
    assert.equal(await page.getByRole("searchbox", { name: "筛选成果文件" }).inputValue(), "");
    assert(await pane.evaluate(el => el.scrollTop > 0));
    await pane.press("Control+g");
    await page.getByLabel("目标行号").fill("1");
    await page.getByLabel("目标行号").press("Enter");
    await pane.locator("mark", { hasText: "前言" }).waitFor();
    const search = page.getByRole("searchbox", { name: "查找文件内容" });
    await search.fill("结尾");
    await page.getByText("第 123 行 · 1/1").waitFor();
    await locate(/查看源码 · src/);
    await page.getByText("行号超出范围，共 123 行").waitFor();
    assert.equal(await pane.locator("mark").count(), 0);
    await page.getByRole("button", { name: "编辑文件", exact: true }).click();
    const editor = page.getByLabel("编辑文件内容");
    await editor.fill("不可丢失的草稿");
    const before = reads.length;
    await locate(/查看源码 · missing/);
    await page.getByText(/找不到审查指向的文件/).waitFor();
    assert.equal(reads.length, before);
    await locate(/查看源码 · backend/);
    await page.getByText(/已保留编辑中的草稿/).waitFor();
    assert.equal(await editor.inputValue(), "不可丢失的草稿");
    // Revisiting a source may re-fetch it. Only indexed paths may be requested.
    assert.ok(reads.length > before && reads.every(value => value === path));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  });
  await t.test("a gateway failure opens settings without submitting credentials or restarting work", async s => {
    const { page } = await open(s, { status: "failed", tasks: [
      { ...task, agent_role: "review", status: "failed", error: "模型接口返回 HTTP 502，请检查上游服务" },
    ] }, "/files");
    const writes = [];
    page.on("request", req => {
      if (req.method() !== "GET") writes.push(new URL(req.url()).pathname);
    });
    await page.getByRole("button", { name: path, exact: true }).click();
    await page.getByRole("button", { name: "编辑文件", exact: true }).click();
    const draft = page.getByLabel("编辑文件内容");
    await draft.fill("审查前保留草稿");
    const button = page.getByRole("button", { name: "检查模型设置" });
    await button.click();
    const dialog = page.getByRole("dialog", { name: "模型与运行设置" });
    await dialog.getByText(/可能产生费用/).waitFor();
    assert.deepEqual(writes, []);
    await dialog.getByRole("button", { name: "测试连通性" }).click();
    await dialog.getByText(/连通失败.*HTTP 502/).waitFor();
    await dialog.getByRole("button", { name: "关闭设置" }).click();
    assert(await button.evaluate(el => el === document.activeElement));
    assert.equal(await draft.inputValue(), "审查前保留草稿");
    assert.deepEqual(writes, ["/api/system/test-llm"]);
    assert.equal(page.url(), url + "/files");
  });
  for (const error of [
    "模型返回的 JSON 未闭合（第 1 行，第 4156 列）。",
    "模型返回的 JSON 包含无效字符、无效数值或过深的嵌套。",
    "JSON missing required fields: ['requirements']",
  ]) await t.test("invalid model output offers recovery without another write: " + error, async s => {
    const { page } = await open(s, { status: "failed", tasks: [
      { ...task, agent_role: "architect", status: "failed", error },
    ] });
    await page.setViewportSize({ width: 320, height: 568 });
    const writes = [];
    page.on("request", req => { if (req.method() !== "GET") writes.push(req.url()); });
    const failure = page.getByRole("region", { name: "失败诊断" });
    await failure.getByText(/手动重新运行/).waitFor();
    assert(await failure.evaluate(node => node.scrollWidth <= node.clientWidth));
    await failure.getByRole("button", { name: "检查模型设置" }).click();
    await page.locator("#cfg-model").waitFor();
    await page.keyboard.press("Escape");
    await failure.getByRole("button", { name: /查看.*执行记录/ }).click();
    await page.getByRole("region", { name: "运行记录" }).waitFor();
    assert.deepEqual(writes, []);
  });
  await t.test("failures link to the affected task and quality report on small screens", async s => {
    const { page, nav, tab } = await open(s, { status: "failed", tasks: [
      { ...task, status: "failed", error: "订单测试失败" },
      { id: "t2", agent_role: "review", title: "审查", status: "blocked", dependency_ids: ["t1"] },
    ] });
    const failure = page.getByRole("region", { name: "失败诊断" });
    await failure.getByText("订单测试失败").waitFor();
    assert.equal(await failure.getByRole("button", { name: "检查模型设置" }).count(), 0);
    await failure.getByText("1 项后续任务受阻").waitFor();
    await failure.getByRole("button", { name: /查看自动测试执行记录/ }).click();
    assert.equal(await page.getByLabel("按任务筛选运行记录").inputValue(), "t1");
    await failure.getByRole("button", { name: /查看质量报告/ }).click();
    await page.waitForURL(url + "/quality");
    await page.reload();
    await nav.waitFor();
    assert.equal(await tab("测试与审查").getAttribute("aria-current"), "page");
    await tab("任务协作").click();
    await page.getByRole("heading", { name: "任务进度" }).waitFor();
    for (const width of [320, 390, 681, 820, 1200]) {
      await page.setViewportSize({ width, height: 740 });
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
      await page.evaluate(() => scrollTo(0, document.body.scrollHeight));
      const rect = await nav.boundingBox();
      assert.ok(rect.y >= 0 && rect.y < 120, JSON.stringify({ width, rect }));
    }
  });

  await t.test("split backend generation shows the active stage and clears it at the next attempt", async s => {
    const { page, send } = await open(s, { status: "coding", tasks: [
      { ...task, agent_role: "backend", status: "running", started_at: new Date().toISOString() },
    ] });
    await page.setViewportSize({ width: 320, height: 640 });
    const active = page.getByRole("region", { name: "当前执行" });
    await page.getByText(/实时同步/).waitFor();
    let seq = 0;
    const event = (type, stage) => send({ type, seq: ++seq, task_id: task.id, ts: new Date().toISOString(),
      payload: { role: "backend", stage } });
    event("agent_started");
    event("agent_stage", "implementation");
    await active.getByText("1/2 生成实现").waitFor();
    event("agent_stage", "tests");
    await active.getByText("2/2 编写测试").waitFor();
    assert(await active.evaluate(node => node.scrollWidth <= node.clientWidth));
    event("agent_started");
    await active.getByText("2/2 编写测试").waitFor({ state: "detached" });
    event("agent_stage", "implementation");
    await active.getByText("1/2 生成实现").waitFor();
    event("project_started");
    await active.getByText("1/2 生成实现").waitFor({ state: "detached" });
  });

  await t.test("backend failure names only the interrupted stage and explains the cost of a new run", async s => {
    const model = { ...task, agent_role: "backend", status: "failed", error: "模型输出不是有效 JSON（第 1 行）。" };
    const { page, send } = await open(s, { status: "failed", tasks: [model] });
    await page.setViewportSize({ width: 320, height: 640 });
    await page.getByText(/实时同步/).waitFor();
    const writes = [];
    page.on("request", r => { if (r.method() !== "GET") writes.push(r.method()); });
    const failure = page.getByRole("region", { name: "失败诊断" });
    const suggest = failure.getByText(/选择分两次生成/);
    const explanation = failure.getByText(/已使用分阶段生成/);
    await suggest.waitFor();
    let seq = 0;
    const event = (type, stage, id = task.id) => send({ type, seq: ++seq, task_id: id, ts: new Date().toISOString(),
      payload: { role: "backend", stage } });
    const finish = () => {
      event("agent_failed");
      event("task_failed");
      event("project_failed", undefined, null);
    };
    event("agent_started");
    event("agent_stage", "implementation");
    event("agent_stage", "tests");
    event("task_completed", undefined, "other");
    finish();
    await failure.getByText("中断于 2/2 编写测试").waitFor();
    assert.match(await explanation.innerText(), /从生成实现开始.*费用/);
    assert.equal(await suggest.count(), 0);
    assert(await failure.evaluate(node => node.scrollWidth <= node.clientWidth));
    event("project_started", undefined, null);
    await suggest.waitFor();
    assert.equal(await explanation.count(), 0);
    event("agent_started");
    event("agent_stage", "implementation");
    finish();
    await failure.getByText("中断于 1/2 生成实现").waitFor();
    event("task_retrying");
    event("agent_started");
    finish();
    await suggest.waitFor();
    assert.equal(await failure.getByText(/中断于/).count(), 0);
    model.error = "模型接口返回 HTTP 502，模型网关未收到有效响应。";
    event("project_started", undefined, null);
    event("agent_started");
    event("agent_stage", "implementation");
    event("agent_stage", "tests");
    finish();
    await failure.getByText(/HTTP 502/).waitFor();
    await explanation.waitFor();
    await failure.getByRole("button", { name: /查看.*中断于 2\/2 编写测试/ }).click();
    await page.getByRole("region", { name: "运行记录" }).waitFor();
    assert.deepEqual(writes, []);
  });

  await t.test("live parallel tasks link to their own runs, including repeated inspections", async s => {
    const { page } = await open(s, { status: "coding", tasks: [
      { ...task, agent_role: "frontend", status: "running", started_at: new Date(Date.now() - 65000).toISOString() },
      { ...task, id: "t2", agent_role: "backend", status: "retrying" },
    ] });
    const active = page.getByRole("region", { name: "当前执行" });
    await active.getByText(/1:\d\d/).waitFor();
    await active.getByText(/后端开发 · 重试中/).click();
    const selector = page.getByLabel("按任务筛选运行记录");
    assert.equal(await selector.inputValue(), "t2");
    await active.getByText("前端开发").click();
    await page.waitForFunction(() => document.querySelector('[aria-label="按任务筛选运行记录"]')?.value === "t1");
  });
});

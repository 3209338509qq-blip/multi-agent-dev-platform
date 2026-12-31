import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";
import { browserType } from "./browser.mjs";
import { workbenchOrigin } from "./workbench.mjs";

async function setup(t) {
  const appOrigin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  page.on("console", m => { if (/regular expression/.test(m.text())) errors.push(m.text()); });

  const config = {
    llm_provider: "openai_compatible", llm_base_url: "https://example.invalid/v1", llm_model: "fixture",
    has_api_key: true, sandbox_backend: "local", project_token_budget: 12345, max_parallel_tasks: 2, debug_max_rounds: 3,
  };
  return { origin: appOrigin, page, errors, config };
}

test("settings remain reachable after a status failure and reject writes from stale tabs",
  { timeout: 30000 }, async t => {
    const { page, errors, origin, config } = await setup(t);
    const current = { ...config, revision: "a".repeat(32) };
    const calls = [];
    let failedRead = false;
    await page.route("**/api/**", route => {
      const req = route.request();
      const url = new URL(req.url());
      const json = (data, status = 200) => route.fulfill({ status, json: data });
      if (url.pathname === "/api/system/status") return json({}, 503);
      if (url.pathname === "/api/projects/search") {
        return json({ items: [], page: 1, total: 0, matched: 0, active: 0, failed: 0, completed: 0 });
      }
      if (req.method() === "GET" && url.pathname === "/api/system/config") {
        return failedRead ? json({}, 503) : json(current);
      }
      const remove = req.method() === "DELETE" && url.pathname === "/api/system/config/api-key";
      const revision = remove ? url.searchParams.get("expected_revision") : req.postDataJSON()?.expected_revision;
      calls.push([req.method(), url.pathname, revision]);
      if (current.revision !== revision) return json({ detail: "已变化" }, 409);
      if (!remove) return json({}, 400);
      current.has_api_key = false;
      current.revision = "c".repeat(32);
      return json(current);
    });
    await page.goto(origin);
    const button = name => page.getByRole("button", { name, exact: true });
    await button("模型设置").click();
    const model = page.locator("#cfg-model");
    await model.fill("keep-this");
    current.revision = "b".repeat(32);
    current.llm_model = "changed-elsewhere";
    await button("保存并热生效").click();
    await page.getByText(/当前输入已保留/).waitFor();
    assert(await button("保存并热生效").isDisabled());
    assert(await button("测试连通性").isDisabled());
    assert.equal(await model.inputValue(), "keep-this");
    const dialog = page.getByRole("dialog");
    await page.setViewportSize({ width: 320, height: 640 });
    assert(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth));
    page.once("dialog", d => d.dismiss());
    await button("重新读取设置").click();
    assert.equal(await model.inputValue(), "keep-this");
    failedRead = true;
    page.once("dialog", d => d.accept());
    await button("重新读取设置").click();
    await page.getByText(/读取失败，当前输入仍保留/).waitFor();
    assert.equal(await model.inputValue(), "keep-this");
    failedRead = false;
    page.once("dialog", d => d.accept());
    await button("重新读取设置").click();
    const forget = button("清除已保存的密钥");
    await forget.waitFor();
    assert.equal(await model.inputValue(), "changed-elsewhere");
    page.once("dialog", d => d.dismiss());
    await forget.click();
    assert.deepEqual(calls, [["PUT", "/api/system/config", "a".repeat(32)]]);
    page.once("dialog", d => d.accept());
    await forget.click();
    await page.getByText(/已清除工作台密钥/).waitFor();
    assert.deepEqual(calls[1], ["DELETE", "/api/system/config/api-key", "b".repeat(32)]);
    assert(await forget.isHidden());
    await button("测试连通性").click();
    await page.getByText(/请填写当前接口地址对应的 API Key/).waitFor();
    assert.equal(calls.length, 2);
    assert.deepEqual(errors, []);
  });

test("reloading after an unsuccessful save discards connectivity results for the unsaved key",
  { timeout: 30000 }, async t => {
    const { page, errors, origin, config } = await setup(t);
    await page.route("**/api/**", route => {
      const request = route.request();
      switch (new URL(request.url()).pathname) {
        case "/api/system/status":
          return route.fulfill({ json: { llm: { model: config.llm_model, configured: true } } });
        case "/api/projects/search":
          return route.fulfill({ json: { items: [], page: 1, total: 0, matched: 0, active: 0, completed: 0, failed: 0 } });
        case "/api/system/config":
          return request.method() === "GET" ? route.fulfill({ json: config })
            : route.fulfill({ status: 503, json: { detail: "暂时无法写入" } });
        case "/api/system/test-llm":
          assert.equal(request.postDataJSON().llm_api_key, "unsaved-fixture");
          return route.fulfill({ json: { ok: true, model: config.llm_model, latency_ms: 8 } });
        default: return route.abort();
      }
    });
    await page.goto(origin);
    const button = name => page.getByRole("button", { name });
    await button(/模型就绪/).click();
    const key = page.locator("#cfg-api-key");
    await key.fill("unsaved-fixture");
    await button("测试连通性").click();
    await page.getByText(/连通成功/).waitFor();
    await button("保存并热生效").click();
    await page.getByText(/暂时无法写入/).waitFor();
    page.once("dialog", popup => popup.accept());
    await button("重新读取设置").click();
    await page.getByText(/已读取最新设置/).waitFor();
    assert.equal(await key.inputValue(), "");
    assert.equal(await page.locator("#cfg-result").count(), 0);
    assert.deepEqual(errors, []);
  });

test("settings bind credentials to endpoints and skill changes preserve a project draft", { timeout: 30000 }, async t => {
  const { origin, page, errors, config } = await setup(t);
  const builtIn = { name: "webapp-testing", title: "可测性", roles: ["backend"], description: "验证", builtin: true };
  let readFails = true;
  let checks = 0;
  let skills = [builtIn];
  let updated;
  let submitted;
  await page.route("**/api/**", async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const respond = json => route.fulfill({ json });
    if (path === "/api/system/status") {
      return respond({ llm: { model: "fixture", base_url_host: "example.invalid", configured: true } });
    }
    if (path === "/api/system/config") {
      if (req.method() === "PUT") {
        updated = req.postDataJSON();
        return respond({ ...config, llm_base_url: updated.llm_base_url, llm_model: updated.llm_model });
      }
      if (readFails) return route.fulfill({ status: 503, json: { detail: "模拟读取失败" } });
      return respond(config);
    }
    if (path === "/api/system/test-llm") {
      checks++;
      return respond({ ok: true, model: "fixture", latency_ms: 3 });
    }
    if (path === "/api/skills") {
      if (req.method() === "POST") {
        const custom = { ...req.postDataJSON(), builtin: false };
        skills = [builtIn, custom];
        return respond(custom);
      }
      return respond(skills);
    }
    if (path === "/api/skills/api-example" && req.method() === "DELETE") {
      skills = [builtIn];
      return respond({ status: "deleted" });
    }
    if (path === "/api/projects/search") {
      return respond({ items: [], page: 1, total: 0, matched: 0, active: 0, completed: 0, failed: 0 });
    }
    if (path === "/api/projects") {
      if (req.method() === "POST") {
        submitted = req.postDataJSON();
        // Stop before navigating to a project detail route.
        return route.fulfill({ status: 409, json: { detail: "表单已捕获" } });
      }
      return respond([]);
    }
    errors.push(path);
    return route.abort();
  });

  await page.goto(origin);
  const click = name => page.getByRole("button", { name }).click();
  const id = name => page.locator("#" + name);
  await click(/模型就绪/);
  await page.getByText(/模拟读取失败/).waitFor();
  assert.equal(await id("cfg-model").count(), 0);
  readFails = false;
  await click("重新读取");
  await click("测试连通性");
  await page.getByText(/连通成功/).waitFor();
  await id("cfg-api-key").fill("new-key");
  await click("OpenAI");
  assert.equal(await id("cfg-api-key").inputValue(), "");
  assert.equal(await page.getByText(/连通成功/).count(), 0);
  await click("测试连通性");
  assert.equal(checks, 1);
  await id("cfg-api-key").fill("new-key");
  await id("cfg-sandbox").selectOption("docker");
  await page.getByText(/madp-test:local/).waitFor();
  await click("保存并热生效");
  await page.getByText(/下次运行/).waitFor();
  assert.equal(updated.project_token_budget, 12345);
  assert.equal(updated.sandbox_backend, "docker");
  assert.equal(await id("cfg-api-key").inputValue(), "");
  await click("关闭设置");

  await click(/新建项目/);
  await id("project-name").fill("暂存的项目");
  await id("project-requirement").fill("暂存的需求");
  const builtin = id("skill-webapp-testing");
  const custom = id("skill-api-example");
  await builtin.uncheck();
  await click("技能管理");
  await click(/新建技能/);
  await id("sk-name").fill("API-Example");
  await id("sk-title").fill("示例");
  await id("sk-desc").fill("说明");
  await id("sk-body").fill("文".repeat(5500));
  assert(await page.getByRole("button", { name: "保存自定义技能" }).isDisabled());
  await id("sk-body").fill("指令");
  await click("保存自定义技能");
  await page.getByText(/已创建/).waitFor();
  assert.equal(skills[1].name, "api-example");
  await click("关闭技能管理");
  await custom.waitFor();
  assert.equal(await builtin.isChecked(), false);
  assert.equal(await custom.isChecked(), false);
  await custom.check();
  await click("技能管理");
  page.once("dialog", d => d.accept());
  await click("删除");
  await page.getByText(/已删除自定义技能/).waitFor();
  await click("关闭技能管理");
  await custom.waitFor({ state: "detached" });
  await click("创建项目");
  await page.getByText(/表单已捕获/).waitFor();
  assert.equal(submitted.name, "暂存的项目");
  assert.equal(submitted.requirement, "暂存的需求");
  assert.deepEqual(submitted.config?.skill_ids ?? [], []);
  assert.deepEqual(errors, []);
});

test("settings protect unsaved values, validate before spending and keep only relevant test results",
  { timeout: 30000 }, async t => {
    const { origin, page, errors, config } = await setup(t);
    const attempts = [], saves = [];
    const fixture = "fixture-with-no-privileges";
    config.compose_mode = true;
    config.backend_split_tests = false;
    await page.route("**/api/**", route => {
      const req = route.request();
      const send = (json, status = 200) => route.fulfill({ json, status });
      switch (new URL(req.url()).pathname) {
        case "/api/system/status": return send({ llm: { model: "fixture", configured: true } });
        case "/api/projects/search": return send({ items: [], page: 1, total: 0, matched: 0, active: 0, completed: 0, failed: 0 });
        case "/api/system/config":
          if (req.method() !== "PUT") return send(config);
          saves.push(req.postDataJSON());
          if (saves.length === 1) return send({ detail: "临时失败 " + fixture }, 503);
          return send({ ...config, llm_model: "recorded", debug_max_rounds: 5,
            backend_split_tests: saves.at(-1).backend_split_tests });
        case "/api/system/test-llm":
          attempts.push(req.postDataJSON());
          if (attempts.length === 1) return send({ ok: false, error: "网络错误 " + fixture, latency_ms: 1 });
          return send({ ok: true, model: "fixture", latency_ms: 7 });
        default:
          errors.push(req.url());
          return route.abort();
      }
    });
    await page.goto(origin);
    const trigger = page.getByRole("button", { name: /模型就绪/ });
    const dialog = page.getByRole("dialog", { name: "模型与运行设置" });
    const button = name => dialog.getByRole("button", { name, exact: true });
    const field = id => dialog.locator("#cfg-" + id);
    const testConnection = () => button("测试连通性").click();
    const save = () => button("保存并热生效").click();
    const reachable = locator => locator.evaluate(node => {
      const box = node.getBoundingClientRect();
      return document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2) === node;
    });
    const expectInvalid = async id => {
      await dialog.locator("#cfg-issue").waitFor();
      assert.equal(await field(id).getAttribute("aria-invalid"), "true");
      assert.equal(await field(id).getAttribute("aria-describedby"), "cfg-issue");
      await page.waitForFunction(id => document.activeElement?.id === "cfg-" + id, id);
      assert(await reachable(field(id)), "invalid field must not be hidden by a sticky control");
    };
    const noEcho = async () => {
      assert(!(await dialog.innerText()).includes(fixture));
      assert(!await page.evaluate(secret =>
        JSON.stringify([window.localStorage, window.sessionStorage]).includes(secret), fixture));
    };
    await trigger.click();
    await field("model").waitFor();
    assert(await field("sandbox").locator("option[value=docker]").isDisabled());
    assert.equal(await field("generation").inputValue(), "single");
    await field("generation").selectOption("split");
    assert.match(await field("generation-note").innerText(), /多一次模型请求/);
    assert.equal(attempts.length, 0);
    await field("base-url").fill("https://example.invalid/v1?tag=x");
    await testConnection();
    await expectInvalid("base-url");
    await field("base-url").fill("https://example.invalid/v1/");
    await field("model").fill("  ");
    await save();
    await expectInvalid("model");
    await field("model").fill("fixture");
    await field("api-key").fill("包含非英文字符");
    await testConnection();
    await expectInvalid("api-key");
    assert.deepEqual([attempts, saves], [[], []]);

    await field("api-key").fill(fixture);
    await testConnection();
    await dialog.getByText(/连通失败.*网络错误/).waitFor();
    assert(await reachable(field("result")));
    await noEcho();
    assert.equal(await field("api-key").inputValue(), fixture);
    await testConnection();
    const success = dialog.getByText(/连通成功/);
    await success.waitFor();
    assert.equal(attempts.length, 2);
    assert.deepEqual(attempts[0], attempts[1]);
    assert.equal(attempts[0].llm_api_key, fixture);
    await dialog.getByText(/预算是单次运行的软上限/).waitFor();
    assert.equal(await field("budget").getAttribute("aria-describedby"), "cfg-budget-note");
    for (const [id, bad, good] of [["budget", "", "0"], ["parallel", "9", "1"], ["debug", "2.5", "8"]]) {
      await field(id).fill(bad);
      await save();
      await expectInvalid(id);
      await field(id).fill(good);
      if (id === "budget") {
        for (const zero of ["00", "0.0", "0"]) {
          await field(id).fill(zero);
          assert.match(await field("budget-note").innerText(), /当前不限制单次运行用量/);
        }
      }
      assert(await success.isVisible());
    }
    assert.deepEqual(saves, []);
    await field("model").fill("new");
    assert.equal(await success.count(), 0);
    await save();
    await dialog.getByText(/保存失败.*临时失败/).waitFor();
    assert.equal(await field("api-key").inputValue(), fixture);
    await noEcho();
    assert(await page.evaluate(() => !window.dispatchEvent(new Event("beforeunload", { cancelable: true }))));
    for (const leave of [
      () => page.keyboard.press("Escape"),
      () => button("关闭设置").click(),
      () => button("关闭").click(),
      () => page.mouse.click(2, 2),
      () => button("还原设置").click(),
    ]) {
      const confirm = page.waitForEvent("dialog");
      page.once("dialog", popup => popup.dismiss());
      await leave();
      assert.equal((await confirm).type(), "confirm");
      assert.equal(await field("model").inputValue(), "new");
      assert.equal(await field("api-key").inputValue(), fixture);
    }

    await save();
    await dialog.getByText(/已保存到 Compose 数据卷/).waitFor();
    assert.equal(saves.length, 2);
    assert.deepEqual(saves[0], saves[1]);
    assert.equal(saves[1].project_token_budget, 0);
    assert.equal(saves[1].backend_split_tests, true);
    assert.equal(await field("generation").inputValue(), "split");
    assert(!("backend_split_tests" in attempts[0]));
    assert.equal(await field("api-key").inputValue(), "");
    assert.equal(await field("model").inputValue(), "recorded");
    assert.equal(await field("debug").inputValue(), "5");
    assert.equal(await button("还原设置").count(), 0);
    assert(await page.evaluate(() => window.dispatchEvent(new Event("beforeunload", { cancelable: true }))));
    await testConnection();
    await success.waitFor();
    assert(!("llm_api_key" in attempts[2]));
    await button("OpenAI").click();
    assert.equal(await success.count(), 0);
    assert.equal(await button("OpenAI").getAttribute("aria-pressed"), "true");
    await testConnection();
    await expectInvalid("api-key");
    assert.equal(attempts.length, 3);
    for (const width of [320, 390, 684, 1280]) {
      await page.setViewportSize({ width, height: 740 });
      await dialog.evaluate(el => { el.scrollTop = 0; });
      assert(await reachable(button("保存并热生效")), "save is accessible above the fold at " + width);
      assert(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth &&
        el.getBoundingClientRect().width <= innerWidth &&
        [...el.querySelectorAll("form, .preset-row, .actions")].every(node => node.scrollWidth <= node.clientWidth + 1)),
        "settings horizontal overflow at " + width);
      if (width < 400) {
        assert.deepEqual(await dialog.locator("button, input, select").evaluateAll(nodes => nodes
          .filter(node => node.getBoundingClientRect().height < 44)
          .map(node => [node.id || node.textContent, node.getBoundingClientRect().height])), []);
      }
      const folder = process.env.MADP_E2E_EVIDENCE_DIR;
      if (folder && (width === 320 || width === 1280)) {
        await mkdir(folder, { recursive: true });
        await dialog.screenshot({ path: join(folder, "settings-" + width + ".png") });
      }
    }
    page.once("dialog", d => d.accept());
    await button("还原设置").click();
    assert.equal(await field("model").inputValue(), "recorded");
    assert.equal(await field("base-url").inputValue(), config.llm_base_url);
    assert.equal(await field("api-key").inputValue(), "");
    assert.equal(await dialog.getByRole("alert").count(), 0);
    assert.equal(await button("还原设置").count(), 0);
    assert.equal(attempts.length, 3);
    assert.equal(saves.length, 2);
    await page.setViewportSize({ width: 320, height: 568 });
    await button("测试连通性").focus();
    await dialog.evaluate(el => { el.scrollTop = el.scrollHeight; });
    await page.keyboard.press("Shift+Tab");
    assert(await field("api-key").evaluate(node => node === document.activeElement));
    assert(await reachable(field("api-key")), "reverse Tab must clear the sticky header");
    await field("model").fill("discarded");
    page.once("dialog", d => d.accept());
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "detached" });
    assert(await trigger.evaluate(el => document.activeElement === el));
    assert.deepEqual(errors, []);
  });

import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { browserType } from "./browser.mjs";
import { createServer } from "vite";

test("settings bind credentials to endpoints and skill changes preserve a project draft", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    envFile: false,
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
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

  await page.goto("http://127.0.0.1:" + vite.httpServer.address().port);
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

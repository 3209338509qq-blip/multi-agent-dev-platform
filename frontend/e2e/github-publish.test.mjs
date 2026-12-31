import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import test from "node:test";
import { browserType } from "./browser.mjs";
import { workbenchOrigin } from "./workbench.mjs";

test("GitHub publishing binds the reviewed version, name and visibility to a single request", { timeout: 65000 }, async t => {
  const origin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const evidence = process.env.MADP_E2E_EVIDENCE_DIR;
  if (evidence) await mkdir(evidence, { recursive: true });
  const valid = { repo_name: "demo", private: true, repo_url: "https://github.com/team/demo" };
  const version = n => "2026-12-21T00:00:01.00000" + n + "Z";
  const button = (scope, name) => scope.getByRole("button", { name, exact: true });

  async function open(s) {
    const page = await browser.newPage({ viewport: { width: 390, height: 800 } });
    page.setDefaultTimeout(5000);
    const writes = [], errors = [];
    s.after(async () => { await page.close(); assert.deepEqual(errors, []); });
    page.on("pageerror", err => errors.push(err.message));
    page.on("console", msg => { if (msg.text().includes("not a valid regular expression")) errors.push(msg.text()); });
    let revision = 1;
    const state = { reply: route => route.fulfill({ json: valid }),
      github: { cli_available: true, authenticated: true, account: "team" } };
    await page.routeWebSocket(/\/ws\/projects\//, () => {});
    await page.route("**/*", route => {
      const request = route.request(), url = new URL(request.url());
      if (url.origin !== origin) {
        errors.push("Unexpected external request");
        return route.abort();
      }
      if (!url.pathname.startsWith("/api/")) return route.continue();
      const resource = url.pathname.replace("/api/projects/abcd12", "");
      const send = json => route.fulfill({ json });
      if (resource === "/api/system/status") return send({ llm: { configured: false }, github: state.github, compose_mode: true });
      if (request.method() !== "GET") {
        writes.push({ method: request.method(), resource, updated: url.searchParams.get("expected_updated_at"),
          body: request.postDataJSON() });
        if (resource === "/publish-github") return state.reply(route);
        return route.abort();
      }
      if (!resource) return send({ id: "abcd12", name: "冷链 " + revision, updated_at: version(revision),
        config: { github_url: "https://github.com/../wrong" }, status: "completed", tasks: [] });
      if (resource === "/metrics") return send({ total_runs: 0 });
      if (resource === "/artifacts") return send({ files: [] });
      if (resource === "/preview/status") return send({ running: false, available_modes: [] });
      return route.fulfill({ status: 404, json: {} });
    });
    await page.goto(origin + "/#/projects/abcd12");
    const form = page.getByRole("form", { name: "推送到 GitHub" });
    const show = async () => {
      await button(page, "配置模型密钥").waitFor();
      await button(page, "推送到 GitHub").click();
      await form.getByText("已登录 · team", { exact: true }).waitFor();
    };
    await show();
    const name = form.getByLabel("仓库名称"), desc = form.getByLabel("仓库简介");
    const privacy = form.getByLabel(/设为私有仓库/), publicConsent = form.getByLabel(/确认允许任何人/);
    const submit = form.locator("button[type=submit]");
    const refresh = async () => {
      revision++;
      await page.evaluate(() => window.dispatchEvent(new Event("online")));
      await page.locator("#project-title").filter({ hasText: "冷链 " + revision }).waitFor();
    };
    await form.waitFor();
    assert.equal(await page.locator(".repo-link-pill").count(), 0);
    return { page, form, name, desc, privacy, publicConsent, submit, state, writes, show, refresh };
  }

  await t.test("collapsing does not accept a new version and public consent is scoped to the exact draft", async s => {
    const { page, form, name, desc, privacy, publicConsent, submit, writes, show, refresh } = await open(s);
    assert(await privacy.isChecked());
    for (const value of ["", " ", "路径", "../demo", "-repo", "demo/one"]) {
      await name.fill(value);
      assert(await submit.isDisabled());
    }
    await name.fill("team-a");
    await privacy.uncheck();
    assert(await submit.isDisabled());
    await publicConsent.check();
    assert(await submit.isEnabled());
    await name.fill("demo");
    assert(!await publicConsent.isChecked());
    await publicConsent.check();
    await desc.fill("处于编辑中");
    assert(await submit.isDisabled());
    await publicConsent.check();
    await refresh();
    assert(await submit.isDisabled());
    await button(page, "收起推送").click();
    await show();
    await form.getByText(/项目已更新/).waitFor();
    assert(await submit.isDisabled());
    assert.equal(await name.inputValue(), "demo");
    await button(form, "已核对最新项目").click();
    assert(await privacy.isChecked());
    assert(await submit.isEnabled());
    await privacy.uncheck();
    assert(await submit.isDisabled());
    await page.setViewportSize({ width: 320, height: 760 });
    await name.fill("a".repeat(100));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    if (evidence) await form.screenshot({ path: join(evidence, "publish-draft.png"), animations: "disabled" });
    await button(form, "取消").click();
    await show();
    assert(await privacy.isChecked());
    assert.notEqual(await name.inputValue(), "a".repeat(100));
    assert.notEqual(await desc.inputValue(), "处于编辑中");
    assert.deepEqual(writes, []);
  });

  await t.test("all mutation controls stay locked until the matching remote reply arrives", async s => {
    const { page, form, name, desc, privacy, submit, writes, state, publicConsent } = await open(s);
    const gate = Promise.withResolvers();
    s.after(() => gate.resolve());
    state.reply = async route => { await gate.promise; await route.fulfill({ json: { ...valid, private: false } }); };
    await name.fill("demo");
    await desc.fill("冷链演示");
    await privacy.uncheck();
    await publicConsent.check();
    await submit.click();
    await form.locator("button[type=submit]:disabled").waitFor();
    for (const field of [name, desc, privacy, publicConsent, button(form, "取消"), button(page, "收起推送")]) {
      assert(await field.isDisabled());
    }
    await form.evaluate(node => node.requestSubmit());
    gate.resolve();
    await page.getByText("已推送至 GitHub " + valid.repo_url, { exact: true }).waitFor();
    assert.deepEqual(writes, [{ resource: "/publish-github", method: "POST", updated: version(1),
      body: { repo_name: "demo", private: false, description: "冷链演示", expected_account: "team" } }]);
    assert.equal(await page.evaluate(() => sessionStorage.getItem("madp:publish:abcd12")), null);
  });

  await t.test("Compose without gh gives recovery instructions and switching accounts resets public consent", async s => {
    const { page, form, name, privacy, publicConsent, submit, writes, state } = await open(s);
    await name.fill("demo");
    await privacy.uncheck();
    await publicConsent.check();
    state.github = { cli_available: false, authenticated: false, account: null };
    await button(form, "重新检查账号").click();
    await form.getByText(/Compose 服务未安装 GitHub CLI/).waitFor();
    assert(await submit.isDisabled());
    state.github = { cli_available: true, authenticated: true, account: "different" };
    await button(form, "重新检查账号").click();
    await form.getByText(/登录账号已变化/).waitFor();
    assert(await submit.isDisabled());
    await button(form, "使用账号 different").click();
    assert(await privacy.isChecked());
    assert.equal(await name.inputValue(), "demo");
    await form.getByText("different/demo", { exact: true }).waitFor();
    assert(await submit.isEnabled());
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.deepEqual(writes, []);
  });

  await t.test("timeouts and mismatched replies require a read-only check, including after reload", async s => {
    const { page, form, name, submit, writes, state, show } = await open(s);
    const replies = [
      route => route.abort(),
      route => route.fulfill({ status: 503, json: {} }),
      route => route.fulfill({ status: 504, json: { detail: "timeout" } }),
      ...[{}, { ...valid, repo_name: "other" }, { ...valid, private: false }, { ...valid, repo_url: "" },
        { ...valid, repo_url: "https://github.com/different/demo" },
        { ...valid, repo_url: "https://github.com.example.invalid/team/demo" },
        { ...valid, repo_url: "https://github.com/team/other" }].map(json => route => route.fulfill({ json })),
    ];
    for (const [i, reply] of replies.entries()) {
      state.reply = reply;
      await name.fill("demo");
      await submit.click();
      const warning = form.getByRole("alert").filter({ hasText: "上次推送结果待核对" });
      await warning.waitFor();
      assert(await submit.isDisabled());
      assert.equal(await page.getByText(/已推送至 GitHub/).count(), 0);
      if (i === 0) {
        await page.reload();
        await show();
        await warning.waitFor();
        assert(await submit.isDisabled());
        assert.match(await warning.innerText(), /demo/);
      }
      await button(form, "我已核对 GitHub").click();
      assert.equal(writes.length, i + 1);
    }
    state.reply = route => route.fulfill({ status: 409, json: { detail: "项目版本未更新" } });
    await submit.click();
    await page.getByText("项目版本未更新", { exact: true }).waitFor();
    assert.equal(await form.getByText(/上次推送结果/).count(), 0);
    assert.equal(writes.length, replies.length + 1);
  });
});

import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";
import { workbenchOrigin } from "./workbench.mjs";
import { browserType } from "./browser.mjs";

test("project draft review", { timeout: 35000 }, async t => {
  const appOrigin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const url = appOrigin + "/#/projects/a";
  const stamp = n => "2026-05-01T00:00:00.00000" + n + "Z";
  const evidence = process.env.MADP_E2E_EVIDENCE_DIR;

  async function focused(target) {
    await target.and(target.page().locator(":focus")).waitFor();
    assert(await target.evaluate(el => {
      const box = el.getBoundingClientRect();
      return box.top >= document.querySelector(".topbar").getBoundingClientRect().bottom && box.bottom <= innerHeight;
    }), "focused element must be visible below the sticky navigation");
  }

  async function checkUnsaved(page, expected) {
    await page.waitForFunction(value =>
      !window.dispatchEvent(new Event("beforeunload", { cancelable: true })) === value, expected);
  }

  async function open(s) {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    s.after(() => page.close());
    page.setDefaultTimeout(5000);
    const errors = [], patches = [];
    const server = { id: "a", name: "订单管理", status: "planning", tasks: [],
      updated_at: stamp(1), requirement: "保留订单历史", config: { skill_ids: ["old"] } };
    page.on("pageerror", error => errors.push(error.message));
    s.after(() => assert.deepEqual(errors, []));
    await page.routeWebSocket(/\/ws\/projects\//, () => {});
    await page.route("**/api/**", route => {
      const request = route.request();
      const { pathname, searchParams } = new URL(request.url());
      const send = json => route.fulfill({ json });
      if (pathname === "/api/skills") return send(["old", "local", "remote"].map(name =>
        ({ name, title: name, description: "测试技能", roles: [] })));
      if (pathname === "/api/projects/a") {
        if (request.method() === "PATCH") {
          const revision = searchParams.get("expected_updated_at");
          const body = request.postDataJSON();
          patches.push({ revision, body });
          if (revision !== server.updated_at) {
            return route.fulfill({ status: 409, json: { detail: "项目信息已变化" } });
          }
          const { skill_ids, ...text } = body;
          Object.assign(server, text, { updated_at: stamp(9) });
          if (skill_ids) server.config.skill_ids = skill_ids;
        }
        return send(server);
      }
      if (pathname.endsWith("/metrics")) return send({ total_runs: 0 });
      if (pathname.endsWith("/artifacts")) return send({ files: [] });
      if (pathname.endsWith("/preview/status")) return send({ running: false });
      return route.fulfill({ status: 404, json: {} });
    });
    await page.goto(url);
    await page.getByRole("button", { name: "编辑项目" }).click();
    const form = page.getByRole("form", { name: "编辑项目信息" });
    await form.locator("#edit-skill-old").waitFor();
    const refresh = () => page.evaluate(() => window.dispatchEvent(new Event("online")));
    return { page, form, refresh, server, patches, name: form.locator("#edit-project-name"),
      req: form.locator("#edit-project-req"), save: form.getByRole("button", { name: "保存修改" }),
      merge: form.getByRole("button", { name: "合并到草稿" }) };
  }

  await t.test("invalid refreshes and mismatched save receipts never discard a project draft", async s => {
    const { page, name, form, refresh, server, save, patches } = await open(s);
    await name.fill("只存在于本地的修改");
    let response;
    await page.route("**/api/projects/a*", route => {
      if (new URL(route.request().url()).pathname !== "/api/projects/a") return route.fallback();
      return response ? route.fulfill({ json: response }) : route.fallback();
    });
    const warning = page.getByRole("alert").filter({ hasText: "项目状态刷新失败" });
    for (const bad of [{ ...server, id: "other", name: "不同项目" }, { ...server, tasks: [null] }]) {
      response = bad;
      await refresh();
      await warning.waitFor();
      assert.equal(await name.inputValue(), "只存在于本地的修改");
      assert.equal(await page.locator("h1").textContent(), server.name);
      response = undefined;
      await warning.getByRole("button", { name: "重新加载" }).click();
      await warning.waitFor({ state: "hidden" });
    }
    for (const bad of [{ ...server, id: "other" }, { ...server }]) {
      response = bad;
      const answered = page.waitForResponse(r => r.request().method() === "PATCH");
      await save.click();
      await answered;
      await form.getByText(/无法确认项目信息已保存/).waitFor();
      assert.equal(await name.inputValue(), "只存在于本地的修改");
    }
    response = undefined;
    await save.click();
    await page.getByRole("heading", { name: "只存在于本地的修改" }).waitFor();
    assert.equal(patches.length, 1);
  });

  await t.test("wrong project delete acknowledgement keeps the editor and draft open", async s => {
    const { page, name } = await open(s);
    await name.fill("未提交的名称");
    await page.route("**/api/projects/a?expected_updated_at=*", route =>
      route.fulfill({ json: { status: "deleted", project_id: "other" } }));
    await page.getByRole("button", { name: "删除项目", exact: true }).click();
    await page.getByRole("button", { name: "确认删除" }).click();
    await page.getByText(/无法确认项目是否已删除/).waitFor();
    assert.equal(await name.inputValue(), "未提交的名称");
    await checkUnsaved(page, true);
  });

  await t.test("overlapping edits require a fresh choice for each field and preserve independent skill changes", async s => {
    const { page, form, refresh, server, name, req, merge, save, patches } = await open(s);
    await name.fill("本地订单");
    await req.fill("允许分批退货");
    await form.locator("#edit-skill-old").uncheck();
    await form.locator("#edit-skill-local").check();
    await form.getByText("新增技能 · local").waitFor();
    await form.getByText("移除技能 · old").waitFor();
    Object.assign(server, { name: "另一窗口", requirement: "验证库存不足", updated_at: stamp(2),
      config: { skill_ids: ["old", "remote"] } });
    await save.click();
    await merge.waitFor();
    assert(await merge.isDisabled() && await save.isDisabled());
    const titleChoice = form.getByRole("group", { name: /项目名称/ }).getByRole("radio", { name: "保留我的草稿" });
    const reqChoice = form.getByRole("group", { name: /软件需求/ }).getByRole("radio", { name: "采用最新内容" });
    await titleChoice.press("Space");
    assert(await merge.isDisabled());
    await reqChoice.check();
    assert(await merge.isEnabled());
    assert.equal(await req.inputValue(), "允许分批退货");
    await req.fill("允许分批退货并回库");
    assert(!await reqChoice.isChecked() && await titleChoice.isChecked() && await merge.isDisabled());
    await reqChoice.check();
    const latest = "发货后整单退回\n" + "ORDER".repeat(60);
    Object.assign(server, { requirement: latest, updated_at: stamp(3) });
    await refresh();
    await form.getByText(/发货后整单退回/).waitFor();
    await form.getByRole("alert").filter({ hasText: "已清除先前的选择" }).waitFor();
    assert(!await reqChoice.isChecked() && !await titleChoice.isChecked() && await merge.isDisabled());
    await form.getByText("查看编辑前的软件需求").click();
    await form.getByText("保留订单历史", { exact: true }).waitFor();
    await titleChoice.check();
    await reqChoice.check();
    for (const width of [1280, 681, 680, 320]) {
      await page.emulateMedia({ colorScheme: width <= 680 ? "dark" : "light" });
      await page.setViewportSize({ width, height: 880 });
      assert(await form.evaluate(el => document.documentElement.scrollWidth <= innerWidth &&
        el.scrollWidth <= el.clientWidth && [...el.querySelectorAll("pre")].every(p => p.scrollWidth <= p.clientWidth)), String(width));
      if (evidence && (width === 1280 || width === 320)) {
        await mkdir(evidence, { recursive: true });
        await form.screenshot({ path: join(evidence, "project-review-" + width + ".png") });
      }
    }
    await merge.press("Enter");
    await merge.waitFor({ state: "hidden" });
    assert.equal(patches.length, 1);
    assert.equal(await req.inputValue(), latest);
    assert.equal(await name.inputValue(), "本地订单");
    await focused(form.getByRole("heading"));
    await save.click();
    await page.getByText("项目信息已更新").waitFor();
    assert.deepEqual(patches[1], { revision: stamp(3), body: { name: "本地订单", skill_ids: ["remote", "local"] } });
    await focused(page.getByRole("button", { name: "编辑项目" }));
    await checkUnsaved(page, false);
  });

  await t.test("failed save keeps a visible alert and dirty warning until the user explicitly discards", async s => {
    const { page, form, req, save, server } = await open(s);
    await focused(form.getByRole("heading"));
    await page.setViewportSize({ width: 375, height: 580 });
    const value = "订单记录\n".repeat(100) + "仍未保存的需求";
    await req.fill(value);
    await page.route(/\/api\/projects\/a\?expected_updated_at=/, route =>
      route.fulfill({ status: 503, json: { detail: "服务暂时不可用" } }), { times: 1 });
    await save.press("Enter");
    await focused(form.getByRole("alert").filter({ hasText: /保存失败.*服务暂时不可用/ }));
    await checkUnsaved(page, true);
    assert.equal(await req.inputValue(), value);
    assert.equal(server.requirement, "保留订单历史");
    await page.getByRole("button", { name: "收起编辑" }).press("Enter");
    await page.getByRole("button", { name: "继续编辑草稿" }).press("Enter");
    await focused(form.getByRole("heading"));
    assert.equal(await form.getByRole("heading").getAttribute("aria-describedby"), "project-draft-summary");
    await form.getByRole("status").filter({ hasText: "未保存的改动" }).waitFor();
    const cancel = form.getByRole("button", { name: "取消", exact: true });
    page.once("dialog", dialog => dialog.dismiss());
    await cancel.press("Enter");
    await focused(cancel);
    await checkUnsaved(page, true);
    assert.equal(await req.inputValue(), value);
    page.once("dialog", dialog => dialog.accept());
    await cancel.press("Enter");
    await focused(page.getByRole("button", { name: "编辑项目" }));
    await checkUnsaved(page, false);
  });

  await t.test("discarding after a remote start returns focus to the project heading", async s => {
    const { page, form, req, server, refresh, merge } = await open(s);
    await req.fill("准备补充业务场景");
    Object.assign(server, { status: "coding", updated_at: stamp(2) });
    await refresh();
    await merge.waitFor();
    page.once("dialog", dialog => dialog.accept());
    await form.getByRole("button", { name: "取消", exact: true }).press("Enter");
    await focused(page.locator("#project-title"));
    await checkUnsaved(page, false);
  });

  await t.test("both versions scroll to an offscreen difference and keep whole Unicode characters", async s => {
    const { form, refresh, server, req } = await open(s);
    const prefix = "保留订单历史及流水\n".repeat(80);
    const suffix = "\n核对退货记录".repeat(50);
    await req.fill(prefix + "🟢" + suffix);
    Object.assign(server, { requirement: prefix + "🟡" + suffix, updated_at: stamp(2) });
    await refresh();
    const group = form.getByRole("group", { name: /软件需求/ });
    await group.waitFor();
    assert.deepEqual(await group.locator("mark").allTextContents(), ["🟢", "🟡"]);
    assert(await group.locator("mark").evaluateAll(marks => marks.every(mark => {
      const hit = mark.getBoundingClientRect(), pane = mark.parentElement.getBoundingClientRect();
      return hit.top >= pane.top && hit.bottom <= pane.bottom;
    })));
  });

  await t.test("equivalent edits and whitespace never overwrite an independent change", async s => {
    const { refresh, server, name, req, merge, save, patches, form } = await open(s);
    await name.fill("订单管理 ");
    await req.fill("新版需求");
    Object.assign(server, { name: "新项目名称", requirement: "新版需求", updated_at: stamp(2) });
    await refresh();
    await merge.click();
    assert.equal(await name.inputValue(), "新项目名称");
    assert.equal(await req.inputValue(), "新版需求");
    await save.click();
    await form.waitFor({ state: "hidden" });
    assert.equal(patches.length, 0);
  });

  await t.test("a project starting while editing keeps the local requirement until a confirmed merge", async s => {
    const { page, refresh, server, name, req, merge, save, patches } = await open(s);
    await name.fill("本地改名");
    await req.fill("仍在编辑的需求");
    Object.assign(server, { status: "coding", updated_at: stamp(2) });
    await refresh();
    await merge.waitFor();
    assert(await save.isDisabled() && await merge.isDisabled());
    assert(await req.evaluate(el => el.readOnly));
    Object.assign(server, { status: "completed", updated_at: stamp(3) });
    await refresh();
    page.once("dialog", dialog => dialog.dismiss());
    await merge.click();
    assert.equal(await req.inputValue(), "仍在编辑的需求");
    assert(await save.isDisabled());
    page.once("dialog", dialog => dialog.accept());
    await merge.click();
    assert.equal(await req.inputValue(), server.requirement);
    await save.click();
    await page.getByText("项目信息已更新").waitFor();
    assert.deepEqual(patches, [{ revision: stamp(3), body: { name: "本地改名" } }]);
  });
});

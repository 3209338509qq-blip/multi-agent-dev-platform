import assert from "node:assert/strict";
import { test } from "node:test";
import { browserType } from "./browser.mjs";
import { workbenchOrigin } from "./workbench.mjs";

const path = "src/说明.txt";
const change = { path, status: "modified", binary: false, truncated: false, patch: "+工作区", workspace_revision: "v1" };
const button = (scope, name) => scope.getByRole("button", { name, exact: true });

test("a restore with a lost response reconciles the exact file without repeating the write", { timeout: 60000 }, async t => {
  const origin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());

  async function open(s) {
    const page = await browser.newPage({ viewport: { width: 320, height: 720 } });
    page.setDefaultTimeout(4500);
    const errors = [], writes = [];
    page.on("pageerror", err => errors.push(err.message));
    s.after(async () => {
      await page.close();
      assert.deepEqual(errors, []);
    });
    const state = {
      file: { path, content: "工作区", revision: "v1", size: 9 },
      diff: () => ({ files: [change] }),
      restore: route => route.fulfill({ status: 409, json: { detail: "对比后工作区文件已变化，请刷新差异后重新确认。" } }),
      reads: 0,
    };
    await page.routeWebSocket(/\/ws\/projects\//, socket => {
      const send = (type, seq, payload = {}) => socket.send(JSON.stringify({ type, seq, payload, ts: new Date().toISOString() }));
      send("project_started", 1);
      send("project_completed", 2, { delivery: { commit: "d".repeat(40) } });
    });
    await page.route("**/api/**", async route => {
      const req = route.request();
      const url = new URL(req.url());
      const resource = url.pathname.replace("/api/projects/demo", "");
      const json = data => route.fulfill({ json: data });
      if (req.method() !== "GET") writes.push([resource, req.postDataJSON()]);
      switch (resource) {
        case "": return json({ id: "demo", name: "文件核对", status: "completed", tasks: [], config: {} });
        case "/metrics": return json({ total_runs: 0 });
        case "/artifacts": return json({ files: [{ path, size: state.file.size }] });
        case "/artifacts/file": return json(state.file);
        case "/preview/status": return json({ running: false, available_modes: [] });
        case "/deliveries/2/diff":
        case "/deliveries/2/workspace-diff": return json(await state.diff(++state.reads));
        case "/deliveries/2/restore-file": return state.restore(route);
        default: return route.fulfill({ status: 404, json: {} });
      }
    });
    await page.goto(origin + "/#/projects/demo/files");
    const files = page.getByRole("region", { name: "成果文件" });
    await button(files, path).click();
    await button(files, "编辑文件").click();
    const editor = files.getByLabel("编辑文件内容");
    await editor.fill("未保存的修改");
    await button(page, "交付记录").click();
    const history = page.getByRole("region", { name: "交付记录" });
    const click = name => button(history, name).click();
    const confirm = async () => {
      await history.locator(".delivery-changes summary").filter({ hasText: path }).click();
      await click("恢复到工作区");
      await click("确认恢复");
    };
    return { page, files, editor, history, click, confirm, state, writes };
  }

  await t.test("reject incomplete, duplicate and unsafe entries without losing the editor", async s => {
    const { page, editor, history, click, state, writes } = await open(s);
    const invalid = [[null], [change, change], ...[
      { path: "" }, { path: "src/../file" }, { path: "/etc/file" }, { status: "toString" },
      { patch: {} }, { binary: 1 }, { truncated: "false" }, { workspace_revision: {} },
      { workspace_revision: "missing" }, { workspace_revision: "v 1" },
    ].map(values => [{ ...change, ...values }])];
    state.diff = index => ({ files: invalid[index - 1] ?? [change] });
    await click("对比版本");
    for (let i = 0; i < invalid.length; i++) {
      await history.getByRole("alert").filter({ hasText: "对比失败" }).waitFor();
      assert.equal(state.reads, i + 1);
      await click("重试对比");
    }
    await history.locator(".delivery-changes summary").click();
    await history.getByText("+工作区", { exact: true }).waitFor();
    await button(page, "成果文件").click();
    assert.equal(await editor.inputValue(), "未保存的修改");
    assert.deepEqual(writes, []);
  });

  await t.test("an aborted response refreshes the draft conflict and confirms only the target path", async s => {
    const { page, files, editor, history, click, confirm, state, writes } = await open(s);
    state.restore = route => {
      state.file = { ...state.file, revision: "v2", content: "交付版" };
      state.diff = () => ({ files: [{ ...change, path: "src/其他.txt" }] });
      return route.abort();
    };
    await click("对比工作区");
    await confirm();
    await history.getByText(/当前文件已与交付版本一致/).waitFor();
    assert.equal(state.reads, 2);
    assert.match(await history.innerText(), /其他.txt/);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await button(page, "成果文件").click();
    await files.getByText("工作区文件已变化，草稿仍保留。").waitFor();
    assert(await button(files, "保存文件").isDisabled());
    assert.equal(await editor.inputValue(), "未保存的修改");
    assert.deepEqual(writes, [["/deliveries/2/restore-file", { path, expected_revision: "v1" }]]);
  });

  await t.test("a mismatched receipt and bad read never imply success or resend the restore", async s => {
    const { history, click, confirm, state, writes } = await open(s);
    const conflict = state.restore;
    state.restore = route => {
      state.diff = () => ({ files: [null] });
      return route.fulfill({ json: { status: "restored", seq: 2, path: "other.txt", size: 1 } });
    };
    await click("对比工作区");
    await confirm();
    await history.getByRole("alert").filter({ hasText: /未能确认恢复/ }).waitFor();
    assert.equal(await button(history, "恢复到工作区").count(), 0);
    state.diff = () => ({ files: [{ ...change, workspace_revision: "v3" }] });
    await click("重试对比");
    await history.getByRole("alert").filter({ hasText: /当前文件仍有差异/ }).waitFor();
    assert.equal(await history.getByText(/已恢复到工作区|已与交付版本一致/).count(), 0);
    assert.equal(writes.length, 1);
    state.restore = conflict;
    await confirm();
    await history.getByRole("alert").filter({ hasText: /刷新差异后重新确认/ }).waitFor();
    assert.equal(state.reads, 3, "an explicit refusal does not trigger an automatic verification");
    assert.equal(writes.length, 2);
    assert.equal(writes[1][1].expected_revision, "v3");
  });

  await t.test("a pending restore survives a collapsed panel without a second write", async s => {
    const { page, files, editor, history, click, confirm, state, writes } = await open(s);
    const reply = Promise.withResolvers();
    s.after(() => reply.resolve());
    state.restore = async route => {
      await reply.promise;
      state.diff = () => ({ files: [] });
      return route.fulfill({ json: { status: "restored", seq: 2, path, size: 9 } });
    };
    await click("对比工作区");
    await confirm();
    await button(page, "成果文件").click();
    const zip = button(files, "下载 ZIP");
    await files.getByText(/正在恢复工作区文件/).waitFor();
    assert(await zip.isDisabled());
    assert.equal(await editor.inputValue(), "未保存的修改");
    await button(page, "交付记录").click();
    await click("收起工作区对比");
    await click("对比工作区");
    await history.locator(".delivery-changes summary").click();
    assert(await button(history, "恢复中…").isDisabled());
    reply.resolve();
    await history.getByText("已恢复到工作区 · " + path).waitFor();
    await history.getByText("两个版本的文件内容相同。").waitFor();
    await button(page, "成果文件").click();
    assert(await zip.isEnabled());
    assert.equal(writes.length, 1);
  });

  await t.test("a late read after a gateway error cannot replace a newer comparison", async s => {
    const { page, history, click, confirm, state, writes } = await open(s);
    const earlier = Promise.withResolvers();
    const pending = Promise.withResolvers();
    s.after(() => earlier.resolve({ files: [] }));
    state.restore = route => route.fulfill({ status: 502, json: {} });
    state.diff = index => {
      if (index === 2) {
        pending.resolve();
        return earlier.promise;
      }
      return { files: [{ ...change, patch: index === 1 ? "+原始" : "+更新后的文件" }] };
    };
    await click("对比工作区");
    await confirm();
    await history.getByText(/正在核对工作区/).waitFor();
    await pending.promise;
    await click("刷新差异");
    const warning = history.getByRole("alert").filter({ hasText: /当前文件仍有差异/ });
    await warning.waitFor();
    earlier.resolve({ files: [] });
    await history.locator(".delivery-changes summary").click();
    await history.getByText("+更新后的文件", { exact: true }).waitFor();
    assert(await warning.isVisible());
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.equal(state.reads, 3);
    assert.equal(writes.length, 1);
  });
});

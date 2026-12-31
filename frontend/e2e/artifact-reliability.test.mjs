import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { workbenchOrigin } from "./workbench.mjs";
import { browserType } from "./browser.mjs";

const path = "src/说明.txt";
const other = "src/其他.txt";
const file = (path, content, revision) => ({ path, content, revision, size: Buffer.byteLength(content) });

test("workspace drafts survive unreliable file responses", { timeout: 45000 }, async t => {
  const appOrigin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());

  async function open(s) {
    const page = await browser.newPage({ viewport: { width: 320, height: 760 } });
    const errors = [], puts = [];
    page.setDefaultTimeout(5000);
    page.on("pageerror", e => errors.push(e.message));
    s.after(async () => {
      await page.close();
      assert.deepEqual(errors, []);
    });
    const files = new Map([[path, file(path, "初稿\r\n", "v1")], [other, file(other, "其他内容", "v2")]]);
    const api = {
      list: () => ({ files: Array.from(files.values(), ({ path, size }) => ({ path, size })) }),
      read: name => files.get(name),
      save: route => route.fulfill({ status: 500 }),
    };
    await page.routeWebSocket(/\/ws\/projects\//, socket => socket.onMessage(() => {}));
    await page.route("**/api/**", async route => {
      const req = route.request(), url = new URL(req.url());
      const json = data => route.fulfill({ json: data });
      switch (url.pathname.replace("/api/projects/demo", "")) {
        case "": return json({ id: "demo", name: "草稿恢复", status: "completed", tasks: [], config: {} });
        case "/metrics": return json({ total_runs: 0 });
        case "/preview/status": return json({ running: false, available_modes: [] });
        case "/artifacts": return json(api.list());
        case "/artifacts/file":
          if (req.method() === "PUT") {
            const body = req.postDataJSON();
            puts.push(body);
            return api.save(route, body);
          }
          return json(await api.read(url.searchParams.get("path")));
        default: return route.fulfill({ status: 404, json: {} });
      }
    });
    await page.goto(appOrigin + "/#/projects/demo/files");
    const panel = page.getByRole("region", { name: "成果文件" });
    const button = name => panel.getByRole("button", { name, exact: true });
    const editor = panel.getByLabel("编辑文件内容");
    await button(path).click();
    await button("编辑文件").click();
    await editor.fill("我的草稿\n");
    return { api, page, panel, button, editor, puts, files };
  }

  await t.test("bad listings and wrong-file previews cannot erase a draft or redirect an edit", async s => {
    const { api, page, panel, button, editor, puts, files } = await open(s);
    const { list, read } = api;
    api.list = () => ({ files: null });
    await button("刷新文件").click();
    await page.waitForFunction(() => !document.querySelector(".artifact-browser") ||
      document.querySelector(".artifact-browser [role=alert]"));
    assert(await panel.isVisible(), "a bad list removed the workspace and all drafts");
    assert(await panel.getByText(/文件列表加载失败/).isVisible());
    assert.equal(await editor.inputValue(), "我的草稿\n");
    api.list = list;
    api.read = () => files.get(other);
    await button("刷新文件").click();
    await button("重新读取").waitFor();
    assert(await button("保存文件").isDisabled());
    assert.equal(await editor.inputValue(), "我的草稿\n");
    const download = page.waitForEvent("download");
    await button("下载草稿").click();
    assert.equal(await readFile(await (await download).path(), "utf8"), "我的草稿\r\n");
    api.read = read;
    await button("重新读取").click();
    await page.waitForFunction(() => document.querySelector(".file-preview .button.primary:enabled"));
    assert.equal(await editor.inputValue(), "我的草稿\n");
    assert.deepEqual(puts, []);
  });

  await t.test("a mismatched 200 receipt cannot mark a draft as saved", async s => {
    const { api, editor, panel, button, puts, page } = await open(s);
    api.save = (route, body) => route.fulfill({ json: file(other, body.content, "v2") });
    await button("保存文件").click();
    await panel.getByText(/已保存修改|回执/).first().waitFor();
    assert.equal(await panel.getByText("已保存修改").count(), 0, "the receipt for another path was accepted");
    await panel.getByRole("alert").filter({ hasText: /回执/ }).waitFor();
    assert.equal(await editor.inputValue(), "我的草稿\n");
    assert.equal(puts.length, 1);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  });

  await t.test("a lost acknowledgement is reconciled by reading, including newer edits while waiting", async s => {
    const { api, button, editor, files, panel, puts } = await open(s);
    const reading = Promise.withResolvers(), resume = Promise.withResolvers();
    s.after(() => resume.resolve());
    api.save = (route, body) => {
      files.set(path, file(path, body.content, "v" + (puts.length + 2)));
      return route.abort();
    };
    api.read = async name => {
      if (name === path) {
        reading.resolve();
        await resume.promise;
      }
      return files.get(name);
    };
    await button("保存文件").click();
    await reading.promise;
    await editor.fill("核对时又改了一行\n");
    resume.resolve();
    await panel.getByText(/工作区已包含上次提交|工作区文件已变化/).waitFor();
    assert.equal(await panel.getByText(/工作区文件已变化/).count(), 0, "the submitted text was mistaken for a conflict");
    assert.equal(await editor.inputValue(), "核对时又改了一行\n");
    assert.equal(puts.length, 1);
    await button("保存文件").click();
    await panel.getByLabel("文件源码").getByText("核对时又改了一行").waitFor();
    assert.equal(await panel.getByRole("alert").count(), 0);
    assert.deepEqual(puts, [
      { path, content: "我的草稿\r\n", expected_revision: "v1" },
      { path, content: "核对时又改了一行\r\n", expected_revision: "v3" },
    ]);
  });

  await t.test("switching files and retrying a failed confirmation never repeats the write or drops another draft", async s => {
    const { api, page, button, editor, files, panel, puts } = await open(s);
    const pending = Promise.withResolvers();
    s.after(() => pending.resolve());
    let confirmationReads = 0;
    api.save = async (route, body) => {
      await pending.promise;
      files.set(path, file(path, body.content, "v3"));
      return route.abort();
    };
    api.read = name => {
      if (name === path && ++confirmationReads === 1) return null;
      return files.get(name);
    };
    await button("保存文件").click();
    await button("保存中…").waitFor();
    await button(other).click();
    await button("编辑文件").click();
    await editor.fill("独立的第二份草稿");
    await button(path).click();
    await button("保存中…").waitFor();
    assert(await editor.isDisabled());
    assert.equal(confirmationReads, 0);
    pending.resolve();
    await button("重新读取").waitFor();
    assert.equal(await editor.inputValue(), "我的草稿\n");
    assert(await button("保存文件").isDisabled());
    await button("重新读取").click();
    await panel.getByLabel("文件源码").getByText("我的草稿").waitFor();
    assert.equal(puts.length, 1);
    assert.equal(confirmationReads, 2);
    await panel.getByRole("group", { name: "编辑中的文件" }).getByRole("button").click();
    assert.equal(await editor.inputValue(), "独立的第二份草稿");
    const url = page.url();
    const leave = page.waitForEvent("dialog");
    const back = page.getByRole("button", { name: /返回列表/ }).click();
    const warning = await leave;
    await warning.dismiss();
    await back;
    await page.waitForURL(url);
    assert.match(warning.message(), /未保存的文件草稿/);
    assert.equal(await editor.inputValue(), "独立的第二份草稿");
  });
});

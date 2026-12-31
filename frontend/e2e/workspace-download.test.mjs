import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { browserType } from "./browser.mjs";
import { workbenchOrigin } from "./workbench.mjs";

const path = "app.txt";
const commit = "a".repeat(40);
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const hash = data => createHash("sha256").update(data).digest();
const file = content => ({ path, content, size: Buffer.byteLength(content), revision: hash(content).toString("hex") });
const archive = (route, content) => route.fulfill({
  contentType: "application/zip", body: content,
  headers: { "Content-Digest": "sha-256=:" + hash(content).toString("base64") + ":", "X-Delivery-Commit": commit },
});

test("workspace ZIPs reflect only saved files and expire across workspace changes", { timeout: 45000 }, async t => {
  const origin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());

  async function open(s) {
    const page = await browser.newPage({ viewport: { width: 320, height: 820 } });
    page.setDefaultTimeout(5000);
    const errors = [], downloads = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("download", download => downloads.push(download.suggestedFilename()));
    s.after(async () => {
      await page.close();
      assert.deepEqual(errors, []);
    });
    const state = { saved: "初稿", saving: null, version: 1 };
    await page.routeWebSocket(/\/ws\/projects\//, socket => {
      const send = (type, seq, payload) => socket.send(JSON.stringify({ type, seq, payload, ts: new Date().toISOString() }));
      send("project_started", 1, {});
      send("project_completed", 2, { delivery: { commit } });
    });
    await page.route("**/api/**", async route => {
      const req = route.request();
      const url = new URL(req.url());
      const json = data => route.fulfill({ json: data });
      switch (url.pathname.replace("/api/projects/demo", "")) {
        case "": return json({ id: "demo", name: "工作区下载 v" + state.version, status: "completed", tasks: [], config: {},
          updated_at: "2026-12-30T00:00:0" + state.version + "Z" });
        case "/metrics": return json({ total_runs: 0 });
        case "/preview/status": return json({ running: false, available_modes: [] });
        case "/artifacts": return json({ files: [{ path, size: file(state.saved).size }, { path: "other.txt", size: 1 }] });
        case "/artifacts/file":
          if (url.searchParams.get("path") === "other.txt") return json({ ...file("x"), path: "other.txt" });
          if (req.method() === "PUT") {
            await state.saving;
            state.saved = req.postDataJSON().content;
          }
          return json(file(state.saved));
        case "/artifacts/download": return archive(route, "PK-" + state.saved);
        case "/deliveries/2/download": return archive(route, "PK-交付");
        case "/deliveries/2/workspace-diff": return json({ files: state.saved === "交付" ? [] : [
          { path, status: "modified", patch: "+初稿", workspace_revision: file(state.saved).revision },
        ] });
        case "/deliveries/2/restore-file":
          state.saved = "交付";
          return json({ status: "restored", seq: 2, path, size: file(state.saved).size });
        default: return route.fulfill({ status: 404, json: {} });
      }
    });
    await page.goto(origin + "/#/projects/demo/files");
    const files = page.getByRole("region", { name: "成果文件" });
    const click = name => button(files, name).click();
    const editor = files.getByLabel("编辑文件内容");
    const zip = button(files, "下载 ZIP");
    const check = files.locator(".zip-result code");
    async function download(scope = files) {
      const fixed = scope !== files;
      const content = fixed ? "PK-交付" : "PK-" + state.saved;
      const [result] = await Promise.all([
        page.waitForEvent("download"), button(scope, fixed ? "下载此版本 ZIP" : "下载 ZIP").click(),
      ]);
      assert.equal(await readFile(await result.path(), "utf8"), content);
      await scope.getByText(hash(content).toString("hex"), { exact: true }).waitFor();
    }
    await click(path);
    return { page, files, editor, click, zip, check, download, state, downloads };
  }

  await t.test("draft notices follow other files, and a write invalidates the old checksum immediately", async s => {
    const { page, files, editor, click, zip, check, download, state } = await open(s);
    const notice = files.getByText(/ZIP.*不含未保存的草稿/);
    await click("编辑文件");
    assert.equal(await notice.count(), 0);
    await editor.fill("保存后的内容");
    await click("other.txt");
    await notice.waitFor();
    assert.equal(await zip.getAttribute("aria-describedby"), await notice.getAttribute("id"));
    await download();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await click(path);
    assert.equal(await editor.inputValue(), "保存后的内容");
    const ack = Promise.withResolvers();
    state.saving = ack.promise;
    s.after(() => ack.resolve());
    await click("保存文件");
    await files.getByText(/正在保存.*ZIP/).waitFor();
    assert(await zip.isDisabled());
    assert.equal(await check.count(), 0);
    assert.equal(await button(files, "复制 SHA-256").count(), 0);
    ack.resolve();
    await button(files, "编辑文件").waitFor();
    assert.equal(await notice.count(), 0);
    await download();
    await click("刷新文件");
    await button(files, "编辑文件").waitFor();
    assert.equal(await check.count(), 0);
  });

  await t.test("a late checksum cannot start a stale download or replace a newer result", async s => {
    const { page, files, editor, click, check, download, downloads } = await open(s);
    // Simulate a slow checksum after the entire body has arrived. Aborting fetch alone is insufficient.
    await page.evaluate(() => {
      const original = crypto.subtle.digest.bind(crypto.subtle);
      crypto.subtle.digest = async (...args) => {
        crypto.subtle.digest = original;
        const result = await original(...args);
        await new Promise(resolve => { window.releaseDigest = resolve; });
        return result;
      };
    });
    await click("下载 ZIP");
    await page.waitForFunction(() => !!window.releaseDigest);
    await click("编辑文件");
    await editor.fill("第二版");
    await click("保存文件");
    await button(files, "编辑文件").waitFor();
    await download();
    await page.evaluate(() => new Promise(resolve => {
      window.releaseDigest();
      requestAnimationFrame(() => requestAnimationFrame(resolve));
    }));
    assert.equal(await check.textContent(), hash("PK-第二版").toString("hex"));
    assert.deepEqual(downloads, ["project-demo.zip"]);
    assert.equal(await files.getByRole("alert").count(), 0);
  });

  await t.test("a project update from another tab expires the checksum without discarding local edits", async s => {
    const { page, editor, click, check, download, state } = await open(s);
    await download();
    await click("编辑文件");
    await editor.fill("本地草稿");
    state.saved = "另存";
    state.version++;
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await page.locator("#project-title").filter({ hasText: "工作区下载 v2" }).waitFor();
    assert.equal(await check.count(), 0);
    assert.equal(await editor.inputValue(), "本地草稿");
    await download();
    assert.equal(await check.textContent(), hash("PK-另存").toString("hex"));
  });

  await t.test("restoring invalidates workspace verification without affecting the fixed version", async s => {
    const { page, files, check, download, downloads } = await open(s);
    await download();
    await button(page, "交付记录").click();
    const history = page.getByRole("region", { name: "交付记录" });
    await download(history);
    await button(history, "对比工作区").click();
    await history.locator(".delivery-changes summary").click();
    await button(history, "恢复到工作区").click();
    await button(history, "确认恢复").click();
    await history.getByText("已恢复到工作区 · " + path).waitFor();
    assert.equal(await history.locator(".zip-result code").textContent(), hash("PK-交付").toString("hex"));
    await button(page, "成果文件").click();
    await files.locator("pre code").getByText("交付").waitFor();
    assert.equal(await check.count(), 0);
    await download();
    assert.deepEqual(downloads, ["project-demo.zip", "project-demo-run-1-aaaaaaaaaa.zip", "project-demo.zip"]);
  });
});

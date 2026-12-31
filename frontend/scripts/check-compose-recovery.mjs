// Mutates only the short-lived project created by scripts/check_compose.py.
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { chromium } from "playwright";

const [origin, id, name] = process.argv.slice(2);
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
assert.match(id, /^[a-f0-9]{32}$/);
const project = origin + "/api/projects/" + id;
const endpoint = project + "/artifacts/file";
const path = "src/backend/calc.py";
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const evidence = process.env.MADP_E2E_EVIDENCE_DIR;
const browser = await chromium.launch();
try {
  const stale = await browser.newPage();
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  const errors = [];
  for (const tab of [page, stale]) {
    tab.setDefaultTimeout(12000);
    tab.on("pageerror", error => errors.push(error.message));
    await tab.goto(origin + "/#/projects/" + id + "/files");
    await tab.getByRole("heading", { name, exact: true }).waitFor();
  }
  const read = async () => {
    const res = await page.request.get(endpoint, { params: { path } });
    assert.equal(res.status(), 200);
    return res.json();
  };
  const before = await read();
  assert.match(before.content, /def double\(n\)/);
  await button(stale, "删除项目").click();
  const files = page.getByRole("region", { name: "成果文件" });
  await button(files, path).click();
  await button(files, "编辑文件").click();
  const changed = before.content + "\n# 模拟保存回执丢失\n";
  await files.getByLabel("编辑文件内容").fill(changed);
  const writes = [];
  await page.route(endpoint, async route => {
    if (route.request().method() !== "PUT") return route.continue();
    const response = await route.fetch();
    writes.push(response.status());
    await route.abort("failed");
  });
  await button(files, "保存文件").click();
  await files.getByText(/工作区已包含上次提交的内容/).waitFor();
  assert.deepEqual(writes, [200]);
  assert.equal((await read()).content, changed);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  if (evidence) {
    await mkdir(evidence, { recursive: true });
    await files.screenshot({ path: join(evidence, "compose-save-recovery.png"), animations: "disabled" });
  }

  const rejected = stale.waitForResponse(r => r.request().method() === "DELETE");
  await button(stale, "确认删除").click();
  assert.equal((await rejected).status(), 409);
  await stale.getByRole("alert").filter({ hasText: "项目信息已变化" }).waitFor();
  assert.equal((await read()).content, changed);
  await button(page, "交付记录").click();
  const history = page.getByRole("region", { name: "交付记录" });
  await button(history, "对比工作区").click();
  await history.locator(".delivery-changes summary").filter({ hasText: path }).click();
  await button(history, "恢复到工作区").click();
  await button(history, "确认恢复").click();
  await history.getByText("两个版本的文件内容相同。").waitFor();
  assert.deepEqual(await read(), before);
  assert.deepEqual(writes, [200]);
  console.log("Verified lost PUT acknowledgement, stale deletion and byte-exact delivery restore");

  for (const tab of [stale, page]) {
    await tab.getByRole("button", { name: /模型就绪/ }).click();
    await tab.locator("#cfg-model").waitFor();
    assert.equal(await tab.locator("#cfg-api-key").inputValue(), "");
  }
  const input = stale.locator("#cfg-model");
  await input.fill("unsaved-test-only");
  await button(page, "保存并热生效").click();
  await page.getByText(/已保存到 Compose 数据卷/).waitFor();
  await button(stale, "保存并热生效").click();
  await stale.getByText(/当前输入已保留/).waitFor();
  assert.equal(await input.inputValue(), "unsaved-test-only");
  assert(await button(stale, "测试连通性").isDisabled());
  if (evidence) await stale.getByRole("dialog").screenshot({
    path: join(evidence, "compose-settings-conflict.png"), animations: "disabled",
  });
  stale.once("dialog", dialog => dialog.accept());
  await button(stale, "重新读取设置").click();
  await stale.getByText(/当前输入已保留/).waitFor({ state: "hidden" });
  assert.equal(await input.inputValue(), await page.locator("#cfg-model").inputValue());
  assert.deepEqual(errors, []);
  console.log("Verified settings revision conflict and explicit reload in independent browsers");
} finally {
  await browser.close();
}

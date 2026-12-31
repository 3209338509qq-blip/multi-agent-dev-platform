import assert from "node:assert/strict";
import test from "node:test";
import { browserType } from "./browser.mjs";
import { workbenchOrigin } from "./workbench.mjs";

async function openDraft(t) {
  const origin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  page.setDefaultTimeout(5000);
  const submissions = [];
  const server = { skills: ["review", "other"], dropReceipt: true };
  await page.routeWebSocket(/\/ws\/projects\//, socket => socket.onMessage(() => {}));
  await page.route("**/api/**", route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/system/status") return route.fulfill({ json: { llm: { configured: true } } });
    if (path === "/api/skills") return route.fulfill({
      json: server.skills.map(name => ({ name, title: name, description: "技能", roles: [] })),
    });
    if (path === "/api/projects/search") return route.fulfill({
      json: { page: 1, items: [], total: 0, matched: 0, active: 0, completed: 0, failed: 0 },
    });
    const project = { id: "created", name: "另一窗口已改名", status: "planning", tasks: [] };
    if (path === "/api/projects" && request.method() === "POST") {
      submissions.push({ key: request.headers()["idempotency-key"], body: request.postDataJSON() });
      if (server.dropReceipt) return route.abort();
      // The real API resolves a repeated creation key to the project's current state.
      return route.fulfill({ status: 201, json: project });
    }
    if (path === "/api/projects/created") return route.fulfill({ json: project });
    return route.fulfill({ status: 404, json: {} });
  });
  const button = name => page.getByRole("button", { name, exact: true });
  const name = page.locator("#project-name");
  const text = page.locator("#project-requirement");
  const stored = () => page.evaluate(() => JSON.parse(sessionStorage.getItem("madp:project-draft:v1")));
  async function loseReceipt() {
    const posted = page.waitForRequest("**/api/projects");
    await button("创建项目").click();
    await posted;
    await page.getByRole("form").getByRole("alert").waitFor();
    await button("改为新提交").waitFor();
    const submitted = submissions.at(-1);
    assert.match(submitted.key, /^[a-f0-9]{32}$/);
    return submitted;
  }
  await page.goto(origin);
  await button("新建项目").click();
  await name.fill("原始标题");
  await text.fill("第一段\n原始需求");
  await page.locator("#skill-other").uncheck();
  return { page, button, name, text, stored, loseReceipt, submissions, server };
}

test("undoing template, import and text edits preserves the last uncertain creation", async t => {
  const { page, button, name, text, stored, loseReceipt, submissions, server } = await openDraft(t);
  const original = await loseReceipt();
  assert.deepEqual(original.body.config.skill_ids, ["review"]);
  page.once("dialog", dialog => dialog.accept());
  await button("库存台账").click();
  assert.equal((await stored()).submission, undefined);
  assert(!JSON.stringify(await stored()).includes("原始需求"));
  await button("撤销套用").click();
  assert.deepEqual(await loseReceipt(), original);

  await page.locator("input[type=file]").setInputFiles({
    name: "临时文档.md", mimeType: "text/markdown", buffer: Buffer.from("临时内容"),
  });
  await button("替换当前需求").click();
  assert.equal((await stored()).submission, undefined);
  await button("撤销导入").click();
  assert.deepEqual(await loseReceipt(), original);

  await text.fill("password=example-only");
  await page.getByText(/疑似包含凭据/).waitFor();
  assert.equal(await stored(), null);
  await name.fill("临时标题");
  await text.fill(original.body.requirement);
  assert.equal((await stored()).submission, undefined);
  await name.fill(original.body.name);
  await button("改为新提交").waitFor();
  assert.equal((await stored()).submission.key, original.key);
  server.skills = ["other", "new"];
  server.dropReceipt = false;
  await page.reload();
  await page.locator("#skill-new").waitFor();
  await button("创建项目").click();
  await page.waitForURL(url => url.hash === "#/projects/created");
  assert.deepEqual(submissions, [original, original, original, original]);
  assert.equal(await stored(), null);
});

test("a different submission, explicit skill change or discarded draft retires the old key", async t => {
  const { page, button, name, text, stored, loseReceipt } = await openDraft(t);
  const original = await loseReceipt();
  await name.fill("临时标题");
  await page.locator("#skill-other").check();
  await name.fill(original.body.name);
  const changed = await loseReceipt();
  assert.deepEqual(changed.body.config.skill_ids, ["review", "other"]);
  assert.notEqual(changed.key, original.key);
  await text.fill("另一份需求");
  const next = await loseReceipt();
  assert.notEqual(next.key, changed.key);
  await text.fill(changed.body.requirement);
  assert.equal((await stored()).submission, undefined);
  const restored = await loseReceipt();
  assert.deepEqual(restored.body, changed.body);
  assert.notEqual(restored.key, changed.key);
  page.once("dialog", dialog => dialog.accept());
  await button("清除草稿").click();
  await name.fill(restored.body.name);
  await text.fill(restored.body.requirement);
  const fresh = await loseReceipt();
  assert.deepEqual(fresh.body, restored.body);
  assert.notEqual(fresh.key, restored.key);
});

// Drive the production workbench. The Python runner checks the empty workspace
// and attempt history between these two actions, before any model calls.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { chromium } from "playwright";

const [origin, root, action, template] = process.argv.slice(2);
const spec = JSON.parse(readFileSync(0, "utf8"));
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
assert.ok(["create", "run"].includes(action));
const browser = await chromium.launch();
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  page.setDefaultTimeout(15000);
  const errors = [], writes = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("request", request => {
    const path = new URL(request.url()).pathname;
    if (request.method() === "POST" && path !== "/api/projects/search") writes.push(path);
  });
  async function submit(label, path) {
    const ready = page.waitForResponse(res =>
      res.request().method() === "POST" && new URL(res.url()).pathname === path);
    await page.getByRole("button", { name: label, exact: true }).click();
    const response = await ready;
    assert.ok(response.ok(), label + " HTTP " + response.status());
    return response.json();
  }

  let result, path;
  if (action === "create") {
    await page.goto(origin);
    await page.getByRole("button", { name: "新建项目", exact: true }).click();
    const name = page.locator("#project-name");
    const requirement = page.locator("#project-requirement");
    if (template) {
      await page.getByRole("button", { name: "预览模板", exact: true }).click();
      await page.getByRole("button", { name: template, exact: true }).click();
      await page.getByRole("button", { name: "使用此模板", exact: true }).click();
      assert.equal(await name.inputValue(), spec.name);
      assert.equal(await requirement.inputValue(), spec.requirement);
      await page.screenshot({ path: join(root, "workbench-template.png"), fullPage: true });
    } else {
      await name.fill(spec.name);
      await requirement.fill(spec.requirement);
    }
    await page.locator(".create-form button[type=submit]:enabled").waitFor();
    for (const box of await page.locator(".skill-picker input[type=checkbox]").all()) {
      await box.uncheck();
    }
    path = "/api/projects";
    result = await submit("创建项目", path);
    await page.waitForURL(origin + "/#/projects/" + result.id);
    await page.getByRole("heading", { name: spec.name, exact: true }).waitFor();
    await page.getByRole("button", { name: "运行 Agent", exact: true }).waitFor();
  } else {
    assert.match(spec.id, /^[a-f0-9]{32}$/);
    await page.goto(origin + "/#/projects/" + spec.id);
    await page.getByRole("heading", { name: spec.name, exact: true }).waitFor();
    path = "/api/projects/" + spec.id + "/run";
    result = await submit("运行 Agent", path);
    await page.getByRole("button", { name: "取消运行", exact: true }).waitFor();
  }
  await page.screenshot({ path: join(root, "workbench-" + action + ".png") });
  assert.deepEqual(errors, []);
  assert.deepEqual(writes, [path]);
  console.log(JSON.stringify(result));
} finally {
  await browser.close();
}

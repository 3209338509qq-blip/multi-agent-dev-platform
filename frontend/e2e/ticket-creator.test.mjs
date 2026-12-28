import assert from "node:assert/strict";
import { mkdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { browserType } from "./browser.mjs";

const template = JSON.parse(await readFile(new URL("../src/templates/ticket.json", import.meta.url), "utf8"));
const brief = template.requirement.join("\n");
const endpoints = [
  "POST /api/shows", "POST /api/orders", "POST /api/orders/{ref}/pay",
  "POST /api/orders/{ref}/cancel", "POST /api/actions", "GET /api/desk",
];

test("the ticket brief survives a keyboard round trip from first-project gallery to saved project and back",
  { timeout: 30000 }, async t => {
    const vite = await createServer({
      root: fileURLToPath(new URL("../", import.meta.url)), envFile: false,
      server: { host: "127.0.0.1", port: 0, watch: null, hmr: false },
    });
    t.after(() => vite.close());
    await vite.listen();
    const base = "http://127.0.0.1:" + vite.httpServer.address().port + "/";
    const browser = await browserType.launch();
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(5000);
    const errors = [], submissions = [];
    let project;
    page.on("pageerror", error => errors.push(error.message));
    await page.routeWebSocket(/\/ws\/projects\//, () => {});
    await page.route("**/*", route => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      const send = json => route.fulfill({ json });
      if (request.url().startsWith(base)) {
        if (!path.startsWith("/api/")) return route.continue();
        if (path === "/api/projects/search") return send({
          page: 1, active: 0, failed: 0, completed: 0, total: project ? 1 : 0, matched: project ? 1 : 0,
          items: project ? [{ ...project, requirement: project.requirement.slice(0, 160) }] : [],
        });
        if (path === "/api/projects" && request.method() === "POST") {
          submissions.push(request.postDataJSON());
          project = { ...request.postDataJSON(), id: "ticket", status: "planning", tasks: [],
            workspace_path: "/workspace/ticket", updated_at: "2026-12-27T06:00:00Z", task_count: 0, completed_tasks: 0 };
          return send(project);
        }
        if (request.method() === "GET") {
          if (path === "/api/system/status") return send({ llm: { configured: true, model: "fixture" } });
          if (path === "/api/skills") return send([{ name: "review", title: "代码审查", description: "核对票价" }]);
          if (path === "/api/projects/ticket") return send(project);
          if (path === "/api/projects/ticket/metrics") return send({ total_runs: 0 });
          if (path === "/api/projects/ticket/artifacts") return send({ files: [] });
          if (path === "/api/projects/ticket/preview/status") return send({ running: false });
          if (path === "/api/projects/ticket/runs") return send({ total: 0, items: [] });
        }
      }
      // In particular the endpoint index must never call the ticket APIs.
      errors.push(request.method() + " " + path);
      return route.abort();
    });
    const button = name => page.getByRole("button", { name, exact: typeof name === "string" });
    const name = page.locator("#project-name"), text = page.locator("#project-requirement");
    const index = page.getByRole("group", { name: "需求中的接口" });
    async function checkIndex(expected) {
      if (!await index.isVisible()) await page.locator(".guide-index summary").click();
      assert.equal(await index.getByRole("button").count(), endpoints.length);
      for (const endpoint of endpoints) {
        await button("定位 " + endpoint).press("Enter");
        const selected = await text.evaluate(node => ({
          focus: document.activeElement === node, start: node.selectionStart,
          value: node.value.slice(node.selectionStart, node.selectionEnd),
        }));
        assert.deepEqual(selected, { focus: true, start: expected.indexOf(endpoint), value: endpoint });
      }
      assert.equal(await text.inputValue(), expected);
    }
    async function layout(label) {
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
        [...document.querySelectorAll(".create-form, .template-grid, .endpoint-list, .template-body")].every(
          el => el.scrollWidth <= el.clientWidth + 1)), label);
      const dir = process.env.MADP_E2E_EVIDENCE_DIR;
      if (!dir) return;
      await mkdir(dir, { recursive: true });
      await page.screenshot({ path: join(dir, "ticket-" + label + ".png"), fullPage: true, animations: "disabled" });
    }

    await page.goto(base);
    const entry = button(/演出票务/);
    await entry.waitFor();
    await layout("gallery-1440");
    await entry.press("Enter");
    assert.equal(await name.inputValue(), template.name);
    await checkIndex(brief);

    await page.setViewportSize({ width: 320, height: 690 });
    await page.getByLabel("外观").selectOption("dark");
    const custom = "🎟 夜场增加核销记录。\n" + brief;
    await text.fill(custom);
    await page.locator("#skill-review").uncheck();
    await button("预览模板").press("Enter");
    await button(template.label).press("Space");
    const preview = page.getByRole("region", { name: "需求全文" });
    assert.deepEqual(await preview.locator("p").allTextContents(), template.requirement);
    await layout("preview-320");
    page.once("dialog", dialog => dialog.dismiss());
    await button("使用此模板").press("Enter");
    assert(await preview.isVisible());
    await preview.press("Escape");
    assert.equal(await text.inputValue(), custom);
    await page.reload();
    await page.locator("#skill-review").waitFor();
    assert(!await page.locator("#skill-review").isChecked());
    await checkIndex(custom);
    assert.deepEqual(submissions, []);

    await button("创建项目").press("Enter");
    await button("复用需求").waitFor();
    assert.deepEqual(submissions, [{ name: template.name, requirement: custom }]);
    await page.setViewportSize({ width: 390, height: 844 });
    await button("复用需求").press("Enter");
    const imported = page.getByRole("region", { name: "需求导入预览" });
    assert.equal(await imported.locator("pre").textContent(), custom);
    await button("填入需求").press("Enter");
    assert.equal(await name.inputValue(), template.name + " · 副本");
    await checkIndex(custom);
    await layout("reused-390");
    assert.equal(page.url(), base + "#/");
    assert.equal(submissions.length, 1);
    assert.deepEqual(errors, []);
  });

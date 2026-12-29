import assert from "node:assert/strict";
import { mkdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { browserType } from "./browser.mjs";

const rail = JSON.parse(await readFile(new URL("../src/templates/rail.json", import.meta.url), "utf8"));
const original = rail.requirement.join("\n");
const seats = "GET /api/trains/{code}/seats";
const routes = ["POST /api/trains", seats, "POST /api/orders", "POST /api/orders/{ref}/pay",
  "POST /api/orders/{ref}/cancel", "POST /api/actions", "GET /api/desk"];

test("rail walkthrough, editable route index and saved project reuse preserve the complete itinerary",
  { timeout: 30000 }, async t => {
    const vite = await createServer({
      root: fileURLToPath(new URL("../", import.meta.url)), envFile: false,
      server: { host: "127.0.0.1", port: 0, watch: null, hmr: false },
    });
    t.after(() => vite.close());
    await vite.listen();
    const base = "http://127.0.0.1:" + vite.httpServer.address().port;
    const browser = await browserType.launch();
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 320, height: 750 }, colorScheme: "dark" });
    page.setDefaultTimeout(5000);
    const errors = [], submissions = [];
    let project;
    page.on("pageerror", error => errors.push(error.message));
    await page.routeWebSocket(/\/ws\/projects\//, () => {});
    await page.route("**/*", route => {
      const request = route.request(), { origin, pathname } = new URL(request.url());
      const send = json => route.fulfill({ json });
      if (origin === base) {
        if (!pathname.startsWith("/api/")) return route.continue();
        if (pathname === "/api/projects/search") return send({
          page: 1, active: 0, failed: 0, completed: 0, matched: project ? 1 : 0, total: project ? 1 : 0,
          items: project ? [{ ...project, requirement: project.requirement.slice(0, 160) }] : [],
        });
        if (request.method() === "POST" && pathname === "/api/projects") {
          const body = request.postDataJSON();
          submissions.push(body);
          project = { ...body, id: "rail", status: "planning", tasks: [], workspace_path: "/workspace/rail",
            task_count: 0, completed_tasks: 0, updated_at: "2026-12-28T12:00:00Z" };
          return send(project);
        }
        if (request.method() === "GET") {
          if (pathname === "/api/system/status") return send({ llm: { configured: true } });
          if (pathname === "/api/skills") return send([
            { name: "review", title: "代码审查", description: "核对差价" },
            { name: "design", title: "界面设计", description: "设计车票" },
          ]);
          if (pathname === "/api/projects/rail") return send(project);
          if (pathname === "/api/projects/rail/metrics") return send({ total_runs: 0 });
          if (pathname === "/api/projects/rail/artifacts") return send({ files: [] });
          if (pathname === "/api/projects/rail/preview/status") return send({ running: false });
          if (pathname === "/api/projects/rail/runs") return send({ total: 0, items: [] });
        }
      }
      errors.push(request.method() + " " + pathname);
      return route.abort();
    });

    const button = name => page.getByRole("button", { name, exact: true });
    const name = page.locator("#project-name"), text = page.locator("#project-requirement");
    const demo = page.getByRole("region", { name: "流程演练" });
    const step = name => demo.getByRole("button", { name, exact: true });
    const index = page.getByRole("group", { name: "需求中的接口" });
    async function layout(label) {
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
        [...document.querySelectorAll(".create-form, .template-body, .scenario-preview, .scenario-preview button, .scenario-preview dl, .endpoint-list")]
          .every(el => el.scrollWidth <= el.clientWidth + 1)), label);
      const dir = process.env.MADP_E2E_EVIDENCE_DIR;
      if (!dir) return;
      await mkdir(dir, { recursive: true });
      await page.screenshot({ path: join(dir, "rail-" + label + ".png"), fullPage: true, animations: "disabled" });
    }
    async function checkIndex(expected) {
      assert.equal(await text.inputValue(), expected);
      if (!await index.isVisible()) await page.locator(".guide-index summary").click();
      assert.equal(await index.getByRole("button").count(), routes.length);
      const selection = () => text.evaluate(el => ({
        focus: document.activeElement === el, start: el.selectionStart, value: el.value.slice(el.selectionStart, el.selectionEnd),
      }));
      for (const route of routes) {
        await button("定位 " + route).press("Enter");
        assert.deepEqual(await selection(), { focus: true, start: expected.indexOf(route), value: route });
      }
      if (expected.lastIndexOf(seats) !== expected.indexOf(seats)) {
        await index.getByRole("combobox", { name: "按行定位 " + seats }).selectOption("1");
        assert.deepEqual(await selection(), { focus: true, start: expected.lastIndexOf(seats), value: seats });
      }
      assert.equal(await text.inputValue(), expected);
    }

    await page.goto(base);
    await page.getByLabel("外观").selectOption("dark");
    await button("新建项目").press("Enter");
    await button("预览模板").press("Enter");
    await button(rail.label).press("Space");
    const preview = page.getByRole("region", { name: "需求全文" });
    assert.deepEqual(await preview.locator("p").allTextContents(), rail.requirement);
    assert.deepEqual(await demo.locator("dt").allTextContents(), ["累计收款", "累计退款", "净收"]);
    assert.equal(await demo.getByRole("button").count(), 6);
    for (const [label, ...amounts] of [
      ["联程", 0, 0, 0], ["收款", 3100, 0, 3100], ["退差价", 3100, 600, 2500],
      ["补差价", 3700, 600, 3100], ["验票", 3700, 600, 3100], ["退程", 3700, 2100, 1600],
    ]) {
      await step(label).press("Space");
      assert.equal(await demo.getByRole("button", { pressed: true }).count(), 1);
      assert.equal(await step(label).getAttribute("aria-pressed"), "true");
      assert.deepEqual(await demo.locator("dd").allTextContents(), amounts.map(String), label);
      assert.equal(await text.inputValue(), "");
    }
    await layout("refund-dark-320");
    // Moving from the last rail step to a shorter walkthrough must reset the selected step.
    await button("设备租赁").press("Enter");
    assert.equal(await step("预订").getAttribute("aria-pressed"), "true");
    await button(rail.label).press("Enter");
    assert.equal(await step("联程").getAttribute("aria-pressed"), "true");
    assert.deepEqual(await demo.locator("dd").allTextContents(), ["0", "0", "0"]);
    assert.equal(await name.inputValue(), "");
    await button("使用此模板").press("Enter");
    assert.equal(await name.inputValue(), rail.name);
    await checkIndex(original);

    const title = "经纬 · 春运联程";
    const custom = "🚆 增加换乘提醒。\n" + original + "\n换乘前再次调用 " + seats + " 查座。";
    await name.fill(title);
    await text.fill(custom);
    await page.locator("#skill-design").uncheck();
    await page.reload();
    await page.locator("#skill-review").waitFor();
    assert.equal(await name.inputValue(), title);
    assert(await page.locator("#skill-review").isChecked());
    assert(!await page.locator("#skill-design").isChecked());
    await checkIndex(custom);
    await layout("draft-dark-320");
    assert.deepEqual(submissions, []);

    await button("创建项目").press("Enter");
    await button("复用需求").waitFor();
    assert.deepEqual(submissions, [{ name: title, requirement: custom, config: { skill_ids: ["review"] } }]);
    await page.setViewportSize({ width: 1440, height: 900 });
    await button("复用需求").press("Enter");
    const imported = page.getByRole("region", { name: "需求导入预览" });
    assert.equal(await imported.locator("pre").textContent(), custom);
    await button("填入需求").press("Enter");
    assert.equal(await name.inputValue(), title + " · 副本");
    await checkIndex(custom);
    await layout("reused-1440");
    assert.equal(submissions.length, 1);
    assert.deepEqual(errors, []);
  });

import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { browserType } from "./browser.mjs";

test("project detail motion follows the active view and live task state", { timeout: 30000 }, async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    server: { host: "127.0.0.1", port: 0, hmr: false },
  });
  t.after(() => vite.close());
  await vite.listen();
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const url = "http://127.0.0.1:" + vite.httpServer.address().port + "/#/projects/a";

  for (const reducedMotion of ["no-preference", "reduce"]) await t.test(reducedMotion, async s => {
    const page = await browser.newPage({ reducedMotion, viewport: { width: 1200, height: 800 } });
    s.after(() => page.close());
    page.setDefaultTimeout(5000);
    const tasks = [
      { id: "a", title: "实现接口", agent_role: "backend", status: "running", dependency_ids: [] },
      { id: "b", title: "接口测试", agent_role: "test", status: "pending", dependency_ids: ["a"] },
    ];
    let socket;
    await page.routeWebSocket(/\/ws\/projects\//, ws => { socket = ws; });
    await page.route("**/api/**", route => {
      const send = json => route.fulfill({ json });
      switch (new URL(route.request().url()).pathname.replace("/api/projects/a", "")) {
        case "": return send({ id: "a", name: "研发工作台", status: "coding", config: {}, tasks });
        case "/artifacts": return send({ files: [] });
        case "/preview/status": return send({ running: false });
        case "/metrics": return send({ total_runs: 0 });
        case "/events": return send([]);
        case "/runs": return send({ total: 0, items: [] });
        default: return route.fulfill({ status: 404, json: {} });
      }
    });
    await page.goto(url);
    await page.getByText(/实时同步/).waitFor();
    const bar = page.getByRole("progressbar", { name: "任务完成度" });
    assert.equal(await bar.getAttribute("aria-valuenow"), "0");
    const percent = page.locator('.task-progress .task-percent[aria-hidden="true"]');
    const suffixX = () => percent.evaluate(el => {
      const range = document.createRange();
      range.selectNodeContents(el.lastChild);
      return range.getBoundingClientRect().x;
    });
    const startX = await suffixX();
    tasks[0].status = "success";
    socket.send(JSON.stringify({ type: "task_completed", task_id: "a", seq: 1, ts: new Date().toISOString() }));
    await page.locator('.task-progress [aria-valuenow="50"]').waitFor();
    const fill = bar.locator(".progress-fill");
    if (reducedMotion === "reduce") assert.equal(await fill.evaluate(el => el.getAnimations().length), 0);
    await page.waitForFunction(() => {
      const el = document.querySelector(".task-progress .progress-fill");
      return Math.abs(el.getBoundingClientRect().width - el.parentElement.clientWidth / 2) < 1;
    });
    if (reducedMotion === "no-preference") await percent.locator("number-flow-react").waitFor();
    assert.match(await percent.textContent(), /%/);
    assert(Math.abs(await suffixX() - startX) < 1);
    assert.equal(await bar.getAttribute("aria-valuenow"), "50");
    tasks[1].status = "success";
    socket.send(JSON.stringify({ type: "task_completed", task_id: "b", seq: 2, ts: new Date().toISOString() }));
    await page.locator('.task-progress [aria-valuenow="100"]').waitFor();
    assert(Math.abs(await suffixX() - startX) < 1);

    const nav = page.getByRole("navigation", { name: "项目视图" });
    for (const width of [1200, 320]) {
      await page.setViewportSize({ width, height: 800 });
      for (const name of ["成果文件", "任务协作", "测试与审查"]) {
        await nav.getByRole("button", { name, exact: true }).click();
      }
      const current = nav.locator('[aria-current="page"]');
      assert.equal(await current.getAttribute("aria-label"), "测试与审查");
      assert(await current.evaluate(el => el === document.activeElement));
      if (reducedMotion === "reduce") {
        assert.equal(await nav.locator(".view-indicator").evaluate(el => el.getAnimations().length), 0);
      }
      // Interrupt any prior spring, then observe its destination without assuming a duration.
      await page.waitForFunction(() => {
        const nav = document.querySelector(".work-views");
        const indicators = nav.querySelectorAll(".view-indicator");
        if (indicators.length !== 1) return false;
        const a = indicators[0].getBoundingClientRect();
        const b = nav.querySelector('[aria-current="page"]').getBoundingClientRect();
        return a.width > 0 && a.height > 0 &&
          Math.abs(a.x - b.x) < 1 && Math.abs(a.y - b.y) < 1 &&
          Math.abs(a.width - b.width) < 1 && Math.abs(a.height - b.height) < 1;
      });
      assert(await nav.evaluate(el => el.scrollWidth <= el.clientWidth));
    }
  });
});

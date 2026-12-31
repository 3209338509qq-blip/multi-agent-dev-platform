import assert from "node:assert/strict";
import { test } from "node:test";
import { workbenchOrigin } from "./workbench.mjs";
import { browserType } from "./browser.mjs";

const event = (seq, type) => ({ seq, type, ts: "2026-12-22T01:00:00Z" });

test("a half-open socket falls back to REST and reconnects at the next unconsumed event", { timeout: 30000 }, async t => {
  const appOrigin = await workbenchOrigin(t);
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  const errors = [], cursors = [], polls = [], writes = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.clock.install();
  await page.route("**/api/**", route => {
    const req = route.request();
    const { pathname, searchParams } = new URL(req.url());
    const respond = json => route.fulfill({ json });
    if (req.method() !== "GET" && !pathname.endsWith("/search")) writes.push(pathname);
    if (pathname === "/api/projects/a") return respond({
      id: "a", name: "断线恢复", status: polls.length ? "completed" : "coding", tasks: [], config: {},
    });
    if (pathname.endsWith("/events")) {
      polls.push(searchParams.get("after_seq"));
      return respond([event(22, "project_completed")]);
    }
    if (pathname.endsWith("/metrics")) return respond({ total_runs: 0 });
    if (pathname.endsWith("/artifacts")) return respond({ files: [] });
    if (pathname.endsWith("/search")) return respond({
      page: 1, items: [], matched: 0, total: 0, active: 0, failed: 0, completed: 0,
    });
    return route.fulfill({ status: 404, json: {} });
  });
  const ping = Promise.withResolvers();
  await page.routeWebSocket(/\/ws\/projects\/a/, ws => {
    cursors.push(new URL(ws.url()).searchParams.get("after_seq"));
    if (cursors.length === 1) {
      ws.onMessage(data => ping.resolve(JSON.parse(data)));
      ws.send(JSON.stringify(event(7, "project_started")));
      // Keep the TCP connection open but stop delivering all frames.
    } else {
      ws.onMessage(() => ws.send(JSON.stringify({ type: "pong" })));
      ws.send(JSON.stringify(event(22, "project_completed")));
      ws.send(JSON.stringify(event(30, "fixture_ready")));
    }
  });
  await page.goto(appOrigin + "/#/projects/a");
  await page.locator('[data-event-seq="7"]').waitFor();
  await page.getByRole("button", { name: "取消运行" }).waitFor();
  await page.clock.fastForward(21000);
  assert.equal((await ping.promise).type, "ping");
  assert.deepEqual(polls, []);
  await page.clock.fastForward(11000);
  await page.locator('[data-event-seq="22"]').waitFor();
  await page.getByRole("button", { name: "继续迭代" }).waitFor();
  await page.locator('[data-event-seq="30"]').waitFor();
  const displayed = await page.locator("[data-event-seq]").evaluateAll(rows => rows.map(row => +row.dataset.eventSeq));
  assert.deepEqual(displayed, [7, 22, 30]);
  assert.deepEqual(polls, ["8"]);
  assert.deepEqual(cursors, ["0", "23"]);
  await page.clock.fastForward(21000);
  await page.getByText(/实时同步 · 3 条/).waitFor();
  await page.getByRole("button", { name: /返回列表/ }).click();
  await page.getByRole("heading", { name: "项目列表" }).waitFor();
  await page.clock.fastForward(60000);
  assert.deepEqual(cursors, ["0", "23"]);
  assert.deepEqual(polls, ["8"]);
  assert.deepEqual(writes, []);
  assert.deepEqual(errors, []);
});

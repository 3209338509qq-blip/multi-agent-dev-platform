import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer as createBackend } from "node:http";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { browserType } from "./browser.mjs";
import { createServer } from "vite";

test("proxy preserves health status and rejects HTML in API reads and downloads", { timeout: 30000 }, async t => {
  const backend = createBackend((req, res) => {
    if (req.url.startsWith("/health")) {
      res.writeHead(req.url === "/health" ? 200 : 503, { "Content-Type": "application/json" });
      return res.end(JSON.stringify({ path: req.url }));
    }
    if (req.url === "/api/projects") return res.writeHead(200, { "Content-Type": "application/json" }).end("[]");
    if (req.url === "/api/projects/ok/report?format=markdown") {
      return res.writeHead(200, { "Content-Type": "text/markdown; charset=utf-8" }).end("# 报告");
    }
    res.writeHead(req.url === "/api/projects/down?include_inputs=false" ? 502 : 200, { "Content-Type": "text/html" });
    res.end("<!doctype html><title>Fallback</title>");
  });
  backend.listen(0, "127.0.0.1");
  await once(backend, "listening");
  t.after(() => backend.close());
  const previousPort = process.env.BACKEND_PORT;
  t.after(() => {
    if (previousPort === undefined) delete process.env.BACKEND_PORT;
    else process.env.BACKEND_PORT = previousPort;
  });
  process.env.BACKEND_PORT = String(backend.address().port);
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    server: { host: "127.0.0.1", port: 0 },
  });
  t.after(() => vite.close());
  await vite.listen();
  const base = "http://127.0.0.1:" + vite.httpServer.address().port;
  for (const [path, status] of [["/health", 200], ["/health/ready?probe=1", 503]]) {
    const response = await fetch(base + path, { headers: { Accept: "text/html" } });
    assert.equal(response.status, status);
    assert.deepEqual(await response.json(), { path });
  }

  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage();
  await page.goto(base);
  const result = await page.evaluate(async () => {
    const { getProject, fetchProjectReport, downloadArtifacts } = await import("/src/api.ts");
    const invalid = await Promise.allSettled([
      getProject("bad"), fetchProjectReport("bad"), downloadArtifacts("bad"),
      downloadArtifacts("bad", undefined, "src/index.html"), getProject("down"),
    ]);
    return {
      errors: invalid.map(item => item.status === "rejected" ? item.reason.message : ""),
      report: await fetchProjectReport("ok"),
    };
  });
  assert.equal(result.report, "# 报告");
  for (const error of result.errors.slice(0, 4)) assert.match(error, /反向代理/);
  assert.match(result.errors[4], /HTTP 502/);
});

import assert from "node:assert/strict";
import { test } from "node:test";
import { workbenchOrigin } from "./workbench.mjs";

test("the shared browser fixture serves built assets only and has no API proxy", async t => {
  const origin = await workbenchOrigin(t);
  assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
  const get = path => fetch(origin + path, { redirect: "error" });
  const root = await get("/");
  assert.equal(root.status, 200);
  const html = await root.text();
  assert.doesNotMatch(html, /@vite|\/src\/main\.tsx/);
  const files = Array.from(html.matchAll(/(?:href|src)="(\/assets\/[^"]+)"/g), m => m[1]);
  assert(files.some(file => file.endsWith(".js")) && files.some(file => file.endsWith(".css")));
  for (const file of files) {
    const asset = await get(file + "?version=1");
    assert.equal(asset.status, 200);
    assert.match(asset.headers.get("content-type"), file.endsWith(".js") ? /javascript/ : /css/);
    assert((await asset.arrayBuffer()).byteLength > 0);
  }
  for (const path of ["/api/projects", "/health", "/src/main.tsx", "/assets/unknown.js"]) {
    assert.equal((await get(path)).status, 404);
  }
  assert.equal((await fetch(origin, { method: "POST" })).status, 404);
});

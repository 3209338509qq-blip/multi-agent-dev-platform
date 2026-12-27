// Exercise the same checked-in app in the regular browser suite without Docker or a model.
import assert from "node:assert/strict";
import { execFile, spawn } from "node:child_process";
import { once } from "node:events";
import { mkdir, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { browserType } from "./browser.mjs";

const root = fileURLToPath(new URL("../../", import.meta.url));
const python = resolve(process.env.MADP_E2E_PYTHON || join(root, "backend/.venv/bin/python"));

// Keep the socket open between allocation and Uvicorn startup. A separate
// interpreter prevents the example's app module from shadowing the platform.
const server = `
import socket, uvicorn
from fastapi.staticfiles import StaticFiles
from app import app

app.mount("/", StaticFiles(directory="../frontend", html=True))
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    print(listener.getsockname()[1], flush=True)
    uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[listener])
`;

export function testExample(scenario, title) {
  test(title + " on a new SQLite ledger in " + browserType.name(), { timeout: 100000 }, async t => {
    const state = await mkdtemp(join(tmpdir(), "madp-" + scenario + "-"));
    const proof = join(process.env.MADP_E2E_EVIDENCE_DIR || state, scenario);
    const service = spawn(python, ["-B", "-c", server], {
      cwd: join(root, "examples", scenario, "src/backend"),
      env: { ...process.env, DB_PATH: join(state, "test.db") },
      stdio: ["ignore", "pipe", "inherit"],
    });
    const stopped = once(service, "exit");
    t.after(async () => {
      if (service.kill("SIGTERM")) await stopped;
      await rm(state, { recursive: true, force: true });
    });
    const [data] = await Promise.race([once(service.stdout, "data"), stopped]);
    assert.ok(Buffer.isBuffer(data), "Example exited before binding an HTTP socket");
    const port = data.toString().trim();
    assert.match(port, /^[0-9]{1,5}$/, "Failed to start the example");
    await mkdir(proof, { recursive: true });
    for (const name of ["check-" + scenario + ".mjs", "check-" + scenario + "-ux.mjs"]) {
      const { stdout } = await promisify(execFile)(process.execPath, [
        join(root, "frontend/scripts", name), proof, "http://127.0.0.1:" + port,
      ], { timeout: 40000, signal: t.signal });
      t.diagnostic(stdout.trim());
    }
  });
}

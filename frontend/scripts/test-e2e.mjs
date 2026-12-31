import { spawn } from "node:child_process";
import { once } from "node:events";
import { readdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { startWorkbench } from "../e2e/workbench.mjs";

const root = fileURLToPath(new URL("../", import.meta.url));
const files = (await readdir(new URL("../e2e/", import.meta.url)))
  .filter(name => name.endsWith(".test.mjs")).sort().map(name => "e2e/" + name);
if (!files.length) throw new Error("No browser tests found");
// Vite may set NODE_ENV during build. Keep the original environment for
// workers that intentionally run the development server and real API proxy.
const env = { ...process.env };
const site = await startWorkbench();
try {
  const child = spawn(process.execPath, ["--test", "--test-concurrency=1", ...process.argv.slice(2), ...files], {
    cwd: root, stdio: "inherit", env: { ...env, MADP_E2E_WORKBENCH_PORT: String(site.port) },
  });
  const [code] = await once(child, "exit");
  process.exitCode = code ?? 1;
} finally {
  await site.close();
}

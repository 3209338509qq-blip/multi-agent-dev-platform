// Tests with mocked APIs need the app only. Build it before starting the
// browser's navigation clock, without reading a stale dist/ or running a proxy.
import { once } from "node:events";
import { createServer } from "node:http";
import { extname } from "node:path";
import { fileURLToPath } from "node:url";

const host = "127.0.0.1";
const types = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".woff2": "font/woff2",
};

async function compile() {
  const { build } = await import("vite");
  const { output } = await build({
    root: fileURLToPath(new URL("../", import.meta.url)), envFile: false, logLevel: "warn",
    build: { write: false, sourcemap: false },
  });
  const files = new Map();
  for (const file of output) {
    if (file.fileName !== "index.html" && !file.fileName.startsWith("assets/")) continue;
    files.set("/" + file.fileName, file.type === "chunk" ? file.code : file.source);
  }
  if (!files.has("/index.html")) throw new Error("Missing workbench entry");
  return files;
}

let bundle;

export async function startWorkbench() {
  const files = await (bundle ??= compile());
  const server = createServer((request, response) => {
    const path = request.url.split("?", 1)[0];
    const file = path === "/" ? "/index.html" : path;
    if (!files.has(file) || !["GET", "HEAD"].includes(request.method)) {
      response.writeHead(404).end();
      return;
    }
    response.writeHead(200, {
      "Content-Type": types[extname(file)] ?? "application/octet-stream", "Cache-Control": "no-store",
      "X-MADP-Fixture": "workbench",
    });
    response.end(files.get(file));
  });
  server.listen(0, host);
  await once(server, "listening");
  const port = server.address().port;
  return {
    port, origin: "http://" + host + ":" + port,
    close() {
      const closed = once(server, "close");
      server.close();
      server.closeAllConnections();
      return closed;
    },
  };
}

export async function workbenchOrigin(t) {
  // The suite keeps one immutable site alive across isolated test workers.
  // Direct node --test invocations get a private site with the same assets.
  const shared = process.env.MADP_E2E_WORKBENCH_PORT;
  if (shared !== undefined) {
    if (!/^[1-9]\d{0,4}$/.test(shared) || Number(shared) > 65535) throw new Error("Invalid workbench port");
    const origin = "http://" + host + ":" + shared;
    const entry = await fetch(origin, { method: "HEAD", redirect: "error", signal: AbortSignal.timeout(5000) });
    if (!entry.ok || entry.headers.get("X-MADP-Fixture") !== "workbench") {
      throw new Error("Expected the isolated test site");
    }
    return origin;
  }
  const site = await startWorkbench();
  t.after(site.close);
  return site.origin;
}

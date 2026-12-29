import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const port = process.env.BACKEND_PORT || "8000";
const backend = `http://127.0.0.1:${port}`;
const testEngine = process.env.MADP_E2E_BROWSER === "webkit" ? "webkit" : "chromium";

export default defineConfig({
  // Parallel browser suites should not replace each other's optimized modules
  // or those of a running local development server.
  cacheDir: process.env.NODE_TEST_CONTEXT ? "node_modules/.vite-e2e-" + testEngine : undefined,
  plugins: [react(), tailwindcss()],
  // Pre-bundle the lazy detail page's dependencies to avoid a first-visit reload.
  optimizeDeps: { include: ["motion", "motion/mini", "@number-flow/react"] },
  server: {
    proxy: {
      "/api": { target: backend, changeOrigin: false },
      "/health": { target: backend, changeOrigin: false },
      "/ws": {
        target: `ws://127.0.0.1:${port}`,
        ws: true,
      },
    },
  },
});

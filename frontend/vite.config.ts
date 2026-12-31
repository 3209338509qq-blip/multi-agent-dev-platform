import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const port = process.env.BACKEND_PORT || "8000";
const backend = `http://127.0.0.1:${port}`;
const testEngine = process.env.MADP_E2E_BROWSER === "webkit" ? "webkit" : "chromium";
const workbenchHeaders = {
  "Content-Security-Policy": "frame-ancestors 'self'; base-uri 'self'; object-src 'none'",
  "X-Frame-Options": "SAMEORIGIN",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "same-origin",
};

export default defineConfig({
  // Parallel browser suites should not replace each other's optimized modules
  // or those of a running local development server.
  cacheDir: process.env.NODE_TEST_CONTEXT ? "node_modules/.vite-e2e-" + testEngine : undefined,
  plugins: [react(), tailwindcss()],
  preview: { headers: workbenchHeaders },
  server: {
    headers: workbenchHeaders,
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

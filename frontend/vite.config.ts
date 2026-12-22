import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const port = process.env.BACKEND_PORT || "8000";
const backend = `http://127.0.0.1:${port}`;

export default defineConfig({
  plugins: [react(), tailwindcss()],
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

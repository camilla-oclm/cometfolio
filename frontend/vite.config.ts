/// <reference types="vitest/config" />
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        // Vendor chunks: echarts (+ its zrender engine) is the heavyweight
        // and changes only when the dependency does — split out, a redeploy
        // of app code doesn't re-download it, and pages without charts never
        // parse it. Everything else from node_modules shares one chunk.
        manualChunks(id: string) {
          if (id.includes("node_modules")) {
            if (id.includes("echarts") || id.includes("zrender")) return "echarts";
            return "vendor";
          }
        },
      },
    },
  },
  server: {
    // The address run.sh and the README give. Left to itself Vite listens on
    // whatever "localhost" resolves to first, which on this laptop (Node 17+
    // keeps the system's order) is ::1 only, so http://127.0.0.1:5173 was
    // refused. On 127.0.0.1 both that address and http://localhost:5173 open
    // the app (browsers fall back from ::1 to 127.0.0.1).
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": "http://127.0.0.1:8000",
    },
  },
  // Unit tests run in Node (pure helpers + server-rendered component output —
  // no DOM needed yet). Run with `npm test`.
  test: {
    environment: "node",
    include: ["src/**/*.test.{ts,tsx}"],
  },
});

/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev server on 5182 proxies to the api on 8022 (the nginx image does the same in compose).
const API = process.env.P2V2_API_URL ?? "http://127.0.0.1:8022";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5182,
    strictPort: true,
    proxy: {
      "/api": { target: API },
      "/ws": { target: API.replace(/^http/, "ws"), ws: true },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test-setup.ts"],
    restoreMocks: true,
  },
});

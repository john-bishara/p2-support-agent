import { defineConfig, devices } from "@playwright/test";

// Not part of the test suite: `npm run e2e:screenshots` rewrites docs/v2/screenshots/*.png from synthetic data.
export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.shots.ts",
  outputDir: "node_modules/.e2e/shots-output",
  workers: 1,
  timeout: 120_000,
  expect: { timeout: 15_000 },
  reporter: [["list"]],
  use: { baseURL: process.env.E2E_BASE_URL ?? "http://127.0.0.1:5182", viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } }],
});

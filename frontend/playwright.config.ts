import { defineConfig, devices } from "@playwright/test";

// End-to-end tests of the inspector against a RUNNING stack (docker compose, or the CI job in
// .github/workflows/e2e-v2.yml). The stack is not started here: see e2e/README.md.
//   E2E_BASE_URL     the frontend            (default http://127.0.0.1:5182)
//   E2E_API_URL      the api's own port      (default http://127.0.0.1:8022; the admin routes live only there)
//   E2E_ADMIN_TOKEN  the api's P2V2_ADMIN_TOKEN (needed by the approval tests)
const baseURL = process.env.E2E_BASE_URL ?? "http://127.0.0.1:5182";
const ci = Boolean(process.env.CI);

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.e2e.ts", // not *.spec.ts / *.test.ts: Vitest would pick those up
  // Under node_modules so the existing .gitignore already covers the output.
  outputDir: "node_modules/.e2e/test-results",
  // The tests share one database (refund orders are used up), so they run one at a time.
  fullyParallel: false,
  workers: 1,
  retries: ci ? 1 : 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: ci ? [["list"], ["html", { outputFolder: "node_modules/.e2e/report", open: "never" }]] : [["list"]],
  use: {
    baseURL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});

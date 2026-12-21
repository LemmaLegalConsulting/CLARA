import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  // The screen smoke check runs on its own stubbed config; it needs no backend
  // and must not drag Django and LegalServer credentials in behind it.
  testIgnore: /(screens-render|routes-acceptance|research-threads)\.spec\.js/,
  timeout: 120_000,
  expect: { timeout: 20_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [["list"], ["html", { outputFolder: "playwright-report", open: "never" }]],
  outputDir: "test-results",
  use: {
    baseURL: process.env.E2E_BASE_URL || "http://127.0.0.1:5173",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
    // For a deployment reached by hostname rather than through the dev servers
    // -- the production-shaped rig in e2e/README.md, or a staging host behind a
    // private CA. Both are opt-in: a public deployment needs neither.
    ignoreHTTPSErrors: process.env.E2E_IGNORE_HTTPS_ERRORS === "1",
    launchOptions: process.env.E2E_HOST_RESOLVER_RULES
      ? { args: [`--host-resolver-rules=${process.env.E2E_HOST_RESOLVER_RULES}`] }
      : undefined,
  },
  webServer: process.env.E2E_BASE_URL ? undefined : [
    {
      command: ".venv/bin/python backend/manage.py runserver 127.0.0.1:8000",
      cwd: "..",
      url: "http://127.0.0.1:8000/api/bootstrap/",
      reuseExistingServer: true,
      timeout: 120_000,
      env: {
        LEGALSERVER_ALLOW_WRITES: process.env.E2E_ALLOW_LEGALSERVER_WRITES === "1" ? "true" : "false",
        AI_DRAFTING_ENABLED: "false",
      },
    },
    {
      command: "npm run dev -- --host 127.0.0.1 --port 5173",
      url: "http://127.0.0.1:5173/",
      reuseExistingServer: true,
      timeout: 120_000,
    },
  ],
});

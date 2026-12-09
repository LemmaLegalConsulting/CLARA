import { defineConfig } from '@playwright/test';

// Synthetic API only: never starts Django or requires service credentials.
export default defineConfig({
  testDir: './e2e', testMatch: 'research-threads.spec.js', workers: 1,
  timeout: 30000, expect: { timeout: 5000 },
  reporter: 'list', outputDir: 'test-results/research',
  use: {
    baseURL: process.env.RESEARCH_BASE_URL || 'http://127.0.0.1:4186',
    launchOptions: process.env.RESEARCH_CHROMIUM_PATH
      ? { executablePath: process.env.RESEARCH_CHROMIUM_PATH } : undefined,
    trace: 'retain-on-failure', screenshot: 'only-on-failure',
  },
  webServer: process.env.RESEARCH_BASE_URL ? undefined : {
    command: 'npm run build && npm run preview -- --host 127.0.0.1 --port 4186 --strictPort',
    url: 'http://127.0.0.1:4186', reuseExistingServer: false,
  },
});

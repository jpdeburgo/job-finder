/**
 * End-to-end tests: a real browser against the real dashboard and search API,
 * both in mock mode (no network, no Gmail, no Firebase).
 *
 *   npx playwright install chromium     once
 *   npm run test:e2e
 *
 * Both servers are started for the run and stopped after it (see e2e/servers.ts).
 * The API runs with `pipenv run`, so set up the backend first (../setup.sh).
 */

import { defineConfig, devices } from "@playwright/test";
import { API_PORT, API_URL, STATE_DIR, WEB_PORT, WEB_URL } from "./e2e/servers";

const mockEnv = { IG_MOCK_MODE: "1", IG_MOCK_STATE_DIR: STATE_DIR };

export default defineConfig({
  testDir: "./e2e",
  // The tests share one search API, which runs one search at a time.
  workers: 1,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  // A mock search re-scores every saved job, which takes a while.
  timeout: 3 * 60_000,
  expect: { timeout: 15_000 },
  reporter: process.env.CI ? "github" : "list",
  use: {
    baseURL: WEB_URL,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      name: "search API",
      command: `pipenv run uvicorn api:app --host 127.0.0.1 --port ${API_PORT}`,
      cwd: "../backend",
      url: `${API_URL}/health`,
      env: mockEnv,
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      name: "dashboard",
      command: `node scripts/next.mjs dev --mock --port ${WEB_PORT}`,
      url: WEB_URL,
      env: { ...mockEnv, IG_API_URL: API_URL },
      reuseExistingServer: false,
      timeout: 2 * 60_000,
    },
  ],
});

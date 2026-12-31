import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  timeout: 30000,
  expect: { timeout: 8000 },
  fullyParallel: false,
  retries: 0,
  reporter: 'list',
  use: {
    baseURL: process.env.FLOWOPS_E2E_BASE_URL || 'http://127.0.0.1:4173',
    headless: true,
    viewport: { width: 1366, height: 820 },
    trace: 'retain-on-failure',
  },
  webServer: process.env.FLOWOPS_E2E_BASE_URL ? undefined : {
    command: 'npm run preview -- --host 127.0.0.1 --port 4173 --strictPort',
    url: 'http://127.0.0.1:4173',
    reuseExistingServer: !process.env.CI,
    timeout: 60000,
  },
})

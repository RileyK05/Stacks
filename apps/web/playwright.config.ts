import { defineConfig, devices } from '@playwright/test';

// Browser tests of the built app's routing: deep links, links and palette
// hits to another place in the open page, and Back/Forward. The API is
// mocked in the browser (e2e/api.ts), so no backend or database is needed;
// `npm run build` must run first.
const port = 4181;

export default defineConfig({
  testDir: 'e2e',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? 'github' : 'list',
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    trace: 'off'
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: `npx vite preview --host 127.0.0.1 --port ${port} --strictPort`,
    url: `http://127.0.0.1:${port}/login`,
    reuseExistingServer: !process.env.CI,
    timeout: 60_000
  }
});

import { defineConfig, devices } from '@playwright/test';

// The specs drive the production build against a mocked API (see e2e/fixtures.ts), so
// they need neither Qdrant, the models, nor an LLM — and every response is
// deterministic. Checking the live stack end to end stays with the verify skills.
// E2E_PORT: another checkout on this machine may be running its own at the same moment, and a
// server found on the port is reused, whichever build it serves.
const PORT = Number(process.env.E2E_PORT ?? 4173);
const BASE_URL = `http://127.0.0.1:${PORT}`;
// Where the build under test goes. `make check-fast` names a folder of its own: the
// backend tests it runs beside these serve frontend/dist.
const OUT_DIR = process.env.E2E_OUT_DIR ?? 'dist';

export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  // One retry in CI only to *detect* flakes: a pass on retry still fails the run
  // (failOnFlakyTests), with the flaky test named in the report.
  retries: process.env.CI ? 1 : 0,
  failOnFlakyTests: !!process.env.CI,
  // Locally four browsers, not one per two cores: 3.5 GB instead of 5.8, a few seconds more.
  workers: process.env.CI ? 2 : 4,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  timeout: 30_000,
  expect: { timeout: 5_000 },
  use: {
    baseURL: BASE_URL,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    // Every test was filmed and the film thrown away: a third of the CPU. The trace and the
    // screenshot show a local failure; CI, where nobody can run it again, keeps the video.
    video: process.env.CI ? 'retain-on-failure' : 'off',
  },
  webServer: {
    command:
      `npm run build -- --outDir "${OUT_DIR}" --emptyOutDir && ` +
      `npx vite preview --outDir "${OUT_DIR}" --host 127.0.0.1 --port ${PORT} --strictPort`,
    url: BASE_URL,
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
  projects: [
    { name: 'desktop', use: { ...devices['Desktop Chrome'] } },
    // Chromium-based so no second browser engine is needed; smoke only.
    { name: 'mobile', use: { ...devices['Pixel 7'] }, grep: /@smoke/ },
  ],
});

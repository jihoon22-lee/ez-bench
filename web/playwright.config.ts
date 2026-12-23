import { defineConfig } from "@playwright/test";
const port = Number(process.env.EZ_BENCH_TEST_PORT || 19875);
const baseURL = "http://127.0.0.1:" + port;
export default defineConfig({
  testDir: "tests",
  workers: 1,
  timeout: 45000,
  reporter: process.env.PLAYWRIGHT_JUNIT_OUTPUT_FILE
    ? [["list"], ["junit"]]
    : [["list"]],
  use: {
    baseURL,
    browserName: "chromium",
    locale: "ko-KR",
    timezoneId: "Asia/Seoul",
    reducedMotion: "reduce",
  },
  projects: [
    { name: "desktop", use: { viewport: { width: 1440, height: 900 } } },
    {
      name: "mobile",
      use: {
        viewport: { width: 390, height: 844 },
        isMobile: true,
        hasTouch: true,
      },
    },
  ],
  webServer: {
    cwd: "..",
    command: ".venv/bin/python tests/ui_fixture.py " + port,
    url: baseURL + "/api/health",
    reuseExistingServer: false,
    timeout: 60000,
    gracefulShutdown: { signal: "SIGTERM", timeout: 7000 },
  },
});

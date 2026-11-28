import { defineConfig } from "@playwright/test";

const PORT = 4317;

export default defineConfig({
  testDir: "test/e2e",
  timeout: 30_000,
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  reporter: [["list"]],
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    browserName: "chromium",
    headless: true,
    trace: "off",
    locale: "en-IN",
  },
  webServer: {
    command: "node test/server.mjs",
    url: `http://127.0.0.1:${PORT}/test/pages/react.html`,
    reuseExistingServer: false,
    env: { PORT: String(PORT) },
  },
});

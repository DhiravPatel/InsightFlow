import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "test/e2e",
  timeout: 60_000,
  fullyParallel: true,
  reporter: [["list"]],
  globalSetup: "./test/global-setup.ts",
  use: { baseURL: "http://127.0.0.1:4319", browserName: "chromium", headless: true },
  webServer: { command: "node test/server.mjs", url: "http://127.0.0.1:4319/test/pages/index.html", reuseExistingServer: false, env: { PORT: "4319" } },
});

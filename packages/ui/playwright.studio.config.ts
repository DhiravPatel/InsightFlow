import { defineConfig } from "@playwright/test";

// Studio UI tests (IF-SYS-118-V02): Studio is served by the Python package on loopback.
export const TOKEN = "studio-ui-test-token-0123456789abcdef";

export default defineConfig({
  testDir: "test/studio",
  timeout: 90_000,
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  use: { baseURL: "http://127.0.0.1:4318", browserName: "chromium", headless: true },
  webServer: {
    command: "../../.venv/bin/python ../../scripts/studio_demo.py --port 4318",
    url: "http://127.0.0.1:4318/login?token=" + TOKEN,
    timeout: 120_000,
    reuseExistingServer: false,
    env: { STUDIO_DEMO_TOKEN: TOKEN },
  },
});

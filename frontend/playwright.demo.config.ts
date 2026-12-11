// Records the 5-MINUTE DEMO video (docs/DEMO_SCRIPT.md), not a test suite. Run from frontend/:
//   npx playwright test -c playwright.demo.config.ts
// video/demo.demo.ts starts its OWN backend (port 8001, throwaway database) so it can stop and restart it on camera.
// Chapter 5 switches on the model named in backend/.env (LLM_PROVIDER), so a few real model calls are made.
import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "video",
  testMatch: "**/*.demo.ts",
  outputDir: "../video-out/demo-raw", // its own folder: Playwright empties it on every run
  timeout: 300_000,
  workers: 1,
  reporter: [["list"]],
  use: {
    baseURL: "http://localhost:5174",
    viewport: { width: 1920, height: 1080 },
    deviceScaleFactor: 1,
    video: { mode: "on", size: { width: 1920, height: 1080 } },
    colorScheme: "dark",
  },
  webServer: { command: "npm run dev:test", url: "http://localhost:5174", reuseExistingServer: false, timeout: 60_000 },
});

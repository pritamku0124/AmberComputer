// Records the clips for the showcase video (not a test suite). Run from frontend/:
//   npx playwright test -c playwright.video.config.ts
// Same safety as the browser tests: its OWN backend (port 8001) on a throwaway database, no AI key.
import { defineConfig } from "@playwright/test";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const data = mkdtempSync(join(tmpdir(), "amber-video-"));
const python = process.platform === "win32" ? "..\\backend\\.venv\\Scripts\\python.exe" : "../backend/.venv/bin/python";

export default defineConfig({
  testDir: "video",
  testMatch: "**/*.rec.ts",
  outputDir: "../video-out/raw", // outside frontend/: Vite watches frontend/ and trips over a video being written
  timeout: 300_000,
  workers: 1, // clips share one backend and run in order (scene 4 shows the job scene 3 created)
  reporter: [["list"]],
  use: {
    baseURL: "http://localhost:5174",
    viewport: { width: 1920, height: 1080 },
    deviceScaleFactor: 1,
    video: { mode: "on", size: { width: 1920, height: 1080 } },
    colorScheme: "dark",
  },
  webServer: [
    {
      command: `"${python}" -m uvicorn app.main:app --port 8001`,
      cwd: "../backend",
      url: "http://127.0.0.1:8001/api/health",
      reuseExistingServer: false,
      timeout: 60_000,
      env: {
        ...process.env,
        AMBER_DATA_DIR: data,
        DATABASE_URL: `sqlite:///${join(data, "video.db").replace(/\\/g, "/")}`,
        DEMO_MODE: "true", LLM_PROVIDER: "demo", STEP_DELAY_SECONDS: "1.2", SCHEDULER_TICK_SECONDS: "0",
        GEMINI_API_KEY: "", OPENAI_API_KEY: "", ANTHROPIC_API_KEY: "",
      } as Record<string, string>,
    },
    { command: "npm run dev:test", url: "http://localhost:5174", reuseExistingServer: false, timeout: 60_000 },
  ],
});

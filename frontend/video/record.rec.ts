// Records the showcase clips. Scenes 3-4 drive the REAL app (real buttons, real data); scenes 1, 2, 5, 6 are
// the motion graphics in scenes.html. Every clip writes "marks" (seconds since the clip began) to
// out/marks/<clip>.json so build_video.py knows where to cut. A visible cursor and click highlights are
// drawn on top of the page (headless browsers do not draw the mouse); nothing in the app is changed.
import { test, type Page } from "@playwright/test";
import { approveAll, caption, click, cursor, moveTo, OVERLAY, settle, waitFor } from "./helpers";
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const OUT = join(__dirname, "..", "..", "video-out", "marks");
mkdirSync(OUT, { recursive: true });
const SCENES = pathToFileURL(join(__dirname, "scenes.html")).href;
const INSTRUCTION = "Find all submittals that are more than seven days overdue, identify the responsible vendors, " +
  "and prepare follow-up emails.";

function marker(clip: string) {
  const t0 = Date.now();
  const marks: Record<string, number> = {};
  return {
    mark: (name: string) => { marks[name] = (Date.now() - t0) / 1000; },
    save: () => writeFileSync(join(OUT, `${clip}.json`), JSON.stringify(marks, null, 2)),
  };
}

async function scene(page: Page, n: number, seconds: number) {
  const m = marker(`s${n}`);
  await page.goto(`${SCENES}?s=${n}`);
  m.mark("start"); // the CSS timeline starts at page load
  await page.waitForTimeout(seconds * 1000);
  m.save();
}

test.describe.configure({ mode: "serial" });

test("s1 problem", async ({ page }) => scene(page, 1, 13));
test("s2 intro", async ({ page }) => scene(page, 2, 13.5));

let jobId = "";
test("s3 workflow (real app)", async ({ page }) => {
  await page.addInitScript(OVERLAY);
  const m = marker("s3");
  await page.goto("/dashboard");
  await settle(page);
  await page.mouse.move(cursor.x, cursor.y);
  m.mark("dashboard");
  await page.waitForTimeout(1200);
  await click(page, page.getByRole("link", { name: "New Job" }).first());
  await page.waitForURL(/new-job/);
  const box = page.getByPlaceholder("What would you like Amber to take care of today?");
  await click(page, box);
  m.mark("typing");
  await box.pressSequentially(INSTRUCTION, { delay: 22 });
  await page.waitForTimeout(400);
  await click(page, page.getByRole("button", { name: "Start Job" }));
  await page.waitForURL(/\/jobs\/job_/);
  jobId = page.url().split("/jobs/")[1];
  m.mark("plan");
  await moveTo(page, 1500, 420, 900);
  await waitFor(page, jobId, ["waiting_approval", "waiting_input"]);
  await page.waitForTimeout(1200);
  m.mark("plan_done");
  // one approval on camera: what will be sent, to whom, and the "cannot be undone" check
  await click(page, page.getByRole("link", { name: /Approvals/ }).first());
  await settle(page);
  m.mark("approvals");
  await page.waitForTimeout(900);
  await click(page, page.getByRole("button", { name: "Approve", exact: true }).first());
  const ok = page.getByRole("checkbox", { name: /I have checked the details/ });
  await click(page, ok, 500);
  await page.waitForTimeout(300);
  await click(page, page.getByRole("button", { name: "Confirm & approve" }), 500);
  await page.waitForTimeout(900);
  m.mark("approved_one");
  await approveAll(page); // the rest, off camera
  await waitFor(page, jobId, ["waiting_response", "waiting_external", "completed", "waiting_approval"]);
  await page.goto(`/job-journey?job=${jobId}`);
  await settle(page);
  m.mark("journey");
  await page.waitForTimeout(800);
  const pass = page.getByRole("button", { name: /3 days pass/ });
  await click(page, pass);
  await page.waitForTimeout(2200);
  m.mark("replies");
  await page.mouse.wheel(0, 500);
  await page.waitForTimeout(2200);
  m.mark("replies_end");
  await pass.click(); // the silent vendor times out (off camera)
  await page.waitForTimeout(1500);
  await approveAll(page);
  await waitFor(page, jobId, ["completed"], 90_000);
  await page.goto(`/jobs/${jobId}`);
  await settle(page);
  m.mark("report");
  const report = page.getByRole("heading", { name: "Final Report" });
  await report.scrollIntoViewIfNeeded();
  await page.mouse.wheel(0, -200);
  await page.waitForTimeout(3000);
  m.mark("end");
  m.save();
});

test("s4 capabilities (real app)", async ({ page }) => {
  await page.addInitScript(OVERLAY);
  const m = marker("s4");
  const shots: [string, string][] = [
    ["/specialists", "AI-powered task execution"],
    ["/jobs", "Long-running job management"],
    [`/jobs/${jobId}`, "Automated task breakdown"],
    ["/activity", "Execution progress tracking"],
    ["/dashboard", "Centralized project visibility"],
  ];
  for (const [i, [url, text]] of shots.entries()) {
    await page.goto(url);
    await settle(page);
    await page.mouse.move(cursor.x, cursor.y);
    await caption(page, text);
    m.mark(`c${i}`);
    await moveTo(page, 700 + i * 160, 380 + (i % 2) * 160, 1400);
    await page.waitForTimeout(1700);
  }
  m.mark("end");
  m.save();
});

test("s5 vision", async ({ page }) => scene(page, 5, 13));
test("s6 close", async ({ page }) => scene(page, 6, 8.5));

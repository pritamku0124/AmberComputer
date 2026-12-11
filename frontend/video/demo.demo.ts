// Records the 5-MINUTE DEMO (docs/DEMO_SCRIPT.md) in the real app. Run from frontend/:
//   npx playwright test -c playwright.demo.config.ts
// Unlike the promo, the robot paces itself to the narration: it knows how long each spoken line is
// (video-out/demo-vo/<id>.wav) and waits for a line to end before the next one. Waiting nobody needs to watch
// (a server starting, a model thinking) is marked as a "cut". build_demo.py cuts and places the voice by these marks.
// This file starts the backend itself (not Playwright's webServer) so chapter 4 can stop and restart it on camera.
import { test, type Locator, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { approveAll, caption, click, cursor, moveTo, OVERLAY, settle, waitFor } from "./helpers";

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = join(__dirname, "..", "..");
const OUT = join(ROOT, "video-out", "demo-marks");
const VO = join(ROOT, "video-out", "demo-vo");
mkdirSync(OUT, { recursive: true });
const SCENES = pathToFileURL(join(__dirname, "scenes.html")).href;
const API = "http://127.0.0.1:8001";

// ------------------------------------------------------------------ narration timing
function wavSeconds(file: string): number {
  const b = readFileSync(file);
  const byteRate = b.readUInt32LE(28);
  for (let p = 12; p < b.length - 8;) { // walk the RIFF chunks to "data"
    const id = b.toString("ascii", p, p + 4), size = b.readUInt32LE(p + 4);
    if (id === "data") return size / byteRate;
    p += 8 + size + (size % 2);
  }
  throw new Error(`no audio in ${file}`);
}
const LINES = Object.keys(JSON.parse(readFileSync(join(__dirname, "demo_voiceover.json"), "utf-8")).lines);
const DUR: Record<string, number> = Object.fromEntries(LINES.map((id) => [id, wavSeconds(join(VO, `${id}.wav`))]));

/** Per clip: when each line starts, and which stretches to cut. Times = seconds since the clip's video began. */
function recorder(clip: string, page: Page) {
  const t0 = Date.now();
  const now = () => (Date.now() - t0) / 1000;
  const data = { vo: [] as { id: string; at: number }[], cuts: [] as [number, number][], marks: {} as Record<string, number> };
  let busyUntil = 0, cutFrom: number | null = null;
  const r = {
    mark: (name: string) => { data.marks[name] = now(); },
    /** Wait until the current line (plus a breath) has finished. */
    done: async (gap = 0.45) => { const w = busyUntil + gap - now(); if (w > 0) await page.waitForTimeout(w * 1000); },
    /** Start a line (after the previous one ends). Actions may continue while it plays. */
    say: async (id: string) => {
      if (!(id in DUR)) throw new Error(`no narration line '${id}'`);
      await r.done();
      data.vo.push({ id, at: now() });
      busyUntil = now() + DUR[id];
    },
    /** Everything until resume() is cut from the video (never while a line is playing). */
    cut: async () => { await r.done(0.3); cutFrom = now(); },
    resume: async () => { data.cuts.push([cutFrom!, now()]); cutFrom = null; await page.waitForTimeout(250); },
    save: async () => { await r.done(0.9); r.mark("end"); writeFileSync(join(OUT, `${clip}.json`), JSON.stringify(data, null, 2)); },
  };
  return r;
}

// ------------------------------------------------------------------ our own backend (so we can crash it)
const data = mkdtempSync(join(tmpdir(), "amber-demo-"));
const python = join(ROOT, "backend", ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
let backend: ChildProcess | null = null;
async function healthy(): Promise<boolean> {
  try { return (await fetch(`${API}/api/health`)).ok; } catch { return false; }
}
async function startBackend() {
  backend = spawn(python, ["-m", "uvicorn", "app.main:app", "--port", "8001"], {
    cwd: join(ROOT, "backend"), stdio: "ignore",
    env: { ...process.env, AMBER_DATA_DIR: data,
      DATABASE_URL: `sqlite:///${join(data, "demo.db").replace(/\\/g, "/")}`,
      // demo rules until chapter 5 switches the real model on in Settings; keys come from backend/.env (never read here)
      DEMO_MODE: "true", LLM_PROVIDER: "demo", LLM_MODEL: "", STEP_DELAY_SECONDS: "1.2", SCHEDULER_TICK_SECONDS: "0" },
  });
  for (let i = 0; i < 120; i++) { if (await healthy()) return; await new Promise((r) => setTimeout(r, 500)); }
  throw new Error("backend did not start");
}
async function stopBackend() { // a hard stop: like pulling the plug, no clean shutdown
  backend?.kill();
  backend = null;
  for (let i = 0; i < 40 && await healthy(); i++) await new Promise((r) => setTimeout(r, 250));
}
async function api(method: string, path: string, body?: unknown) {
  const res = await fetch(`${API}${path}`, { method, headers: { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body) });
  if (!res.ok) throw new Error(`${method} ${path} -> ${res.status}`);
  return res.json();
}
/** The model chosen in backend/.env (provider + model name only). */
function envModel(): { provider: string; model: string } {
  const env = readFileSync(join(ROOT, "backend", ".env"), "utf-8");
  const get = (k: string) => env.match(new RegExp(`^${k}=(.*)$`, "m"))?.[1]?.trim() ?? "";
  return { provider: get("LLM_PROVIDER"), model: get("LLM_MODEL") };
}

// ------------------------------------------------------------------ camera moves
/** Smoothly scroll an element to the middle of the screen and point at it. */
async function show(page: Page, target: Locator, point = true) {
  await target.waitFor({ state: "visible", timeout: 20_000 });
  await target.evaluate((el) => el.scrollIntoView({ behavior: "smooth", block: "center" }));
  await page.waitForTimeout(900);
  if (point) {
    const b = await target.boundingBox();
    if (b) await moveTo(page, Math.min(b.x + 40, 1800), b.y + b.height / 2, 800);
  }
}
async function maybeShow(page: Page, target: Locator) {
  if (await target.count()) await show(page, target);
}
async function hideCaption(page: Page) {
  await page.evaluate(() => document.getElementById("__cap")?.remove());
}
async function typeJob(page: Page, text: string) {
  await click(page, page.getByRole("link", { name: "New Job" }).first());
  await page.waitForURL(/new-job/);
  const box = page.getByPlaceholder("What would you like Amber to take care of today?");
  await click(page, box);
  await box.pressSequentially(text, { delay: 28 });
  await page.waitForTimeout(400);
  await click(page, page.getByRole("button", { name: "Start Job" }));
  await page.waitForURL(/\/jobs\/job_/);
  return page.url().split("/jobs/")[1];
}

const JOB1 = "Find all submittals that are more than seven days overdue, identify the responsible vendors, " +
  "and prepare follow-up emails.";
const JOB2 = "Check the delayed equipment deliveries, identify the responsible suppliers, and prepare follow-up emails.";
const JOB3 = "Which delayed deliveries have slipped by more than 10 days?";
let job1 = "", job2 = "", switchgear = "";

test.describe.configure({ mode: "serial" });
test.beforeAll(async () => { test.setTimeout(120_000); await startBackend(); });
test.afterAll(async () => { await stopBackend(); });
test.beforeEach(async ({ page }) => { await page.addInitScript(OVERLAY); });

// 0:00-0:30 · the problem
test("c1 problem", async ({ page }) => {
  const r = recorder("c1", page);
  await page.goto(`${SCENES}?s=1`);
  await page.waitForTimeout(600);
  await r.say("p1");
  await page.waitForTimeout(11_800); // the scene's headline lands at ~9 s
  await r.done();
  await page.goto("/dashboard");
  await settle(page);
  await page.mouse.move(cursor.x, cursor.y);
  await r.say("p2");
  await moveTo(page, 560, 430, 1600);
  await page.waitForTimeout(1500);
  await moveTo(page, 1250, 520, 1600);
  await r.save();
});

// 0:30-1:30 · a job in plain English -> a plan -> approval
test("c2 plan and approval", async ({ page }) => {
  const r = recorder("c2", page);
  await page.goto("/dashboard");
  await settle(page);
  await page.mouse.move(cursor.x, cursor.y);
  await r.say("n1");
  job1 = await typeJob(page, JOB1);
  await r.say("n2");
  await moveTo(page, 1100, 420, 900);
  await waitFor(page, job1, ["waiting_approval", "waiting_input"]);
  await page.waitForTimeout(800);
  await r.done();
  // open step 1: "Why Amber is N% sure"
  await click(page, page.getByText(/^1\. Find overdue submittals/).first());
  await r.say("n3");
  await show(page, page.getByText(/Why Amber is \d+% sure/).first());
  await r.done();
  await click(page, page.getByRole("link", { name: /Approvals/ }).first());
  await settle(page);
  await r.say("n4");
  await moveTo(page, 900, 420, 1400);
  await page.waitForTimeout(1200);
  await moveTo(page, 900, 620, 1400);
  await r.done();
  await click(page, page.getByRole("button", { name: "Approve", exact: true }).first());
  const ok = page.getByRole("checkbox", { name: /I have checked the details/ });
  await r.say("n5");
  await show(page, ok);
  await page.waitForTimeout(1500);
  await click(page, ok, 500);
  await page.waitForTimeout(400);
  await click(page, page.getByRole("button", { name: "Confirm & approve" }), 500);
  await page.waitForTimeout(900);
  await r.cut();
  await approveAll(page); // the other emails: same clicks, cut
  await waitFor(page, job1, ["waiting_response", "waiting_external", "completed", "waiting_approval"]);
  await r.resume();
  await r.save();
});

// 1:30-2:30 · days pass, replies arrive in plain text
test("c3 days pass", async ({ page }) => {
  const r = recorder("c3", page);
  await page.goto(`/job-journey?job=${job1}`);
  await settle(page);
  await page.mouse.move(cursor.x, cursor.y);
  const pass = page.getByRole("button", { name: /3 days pass/ });
  await r.say("d1");
  await show(page, pass);
  await click(page, pass);
  await page.waitForTimeout(2500);
  await r.done();
  await r.say("d2");
  await maybeShow(page, page.getByText(/subject to the mill/i).first());
  await r.done();
  await show(page, pass);
  await r.say("d3");
  await click(page, pass);
  await page.waitForTimeout(2500);
  await maybeShow(page, page.getByText(/timed out|no reply|did not reply|never replied/i).first());
  await r.done();
  await r.say("d4");
  await maybeShow(page, page.getByText("Added by Amber").first());
  await page.waitForTimeout(1200);
  await click(page, page.getByRole("link", { name: /Approvals/ }).first());
  await settle(page);
  const approve = page.getByRole("button", { name: "Approve", exact: true }).first();
  if (await approve.count()) {
    await click(page, approve);
    const ok = page.getByRole("checkbox", { name: /I have checked the details/ });
    if (await ok.isVisible()) { await click(page, ok, 500); await click(page, page.getByRole("button", { name: "Confirm & approve" }), 500); }
  }
  await page.waitForTimeout(800);
  await r.cut();
  await approveAll(page);
  await waitFor(page, job1, ["completed"], 90_000);
  await page.goto(`/jobs/${job1}`);
  await settle(page);
  await page.mouse.move(cursor.x, cursor.y);
  await r.resume();
  await maybeShow(page, page.getByText(/^6\. Update project records/).first());
  await page.waitForTimeout(1800);
  await show(page, page.getByRole("heading", { name: "Final Report" }));
  await r.save();
});

// 2:30-3:15 · restart, no duplicate
test("c4 restart and retry", async ({ page }) => {
  const r = recorder("c4", page);
  await api("PUT", "/api/settings/execution", { step_delay_seconds: 2.5 }); // slow enough to stop it mid-plan
  await page.goto("/dashboard");
  await settle(page);
  await page.mouse.move(cursor.x, cursor.y);
  await r.say("r1");
  job2 = await typeJob(page, JOB2);
  await r.done(0.2);
  await r.say("r2");
  await page.waitForTimeout(1200);
  const status = await (await fetch(`${API}/api/jobs/${job2}`)).json();
  if (!["planning", "in_progress"].includes(status.status)) throw new Error(`job not running at the stop: ${status.status}`);
  await stopBackend();
  await caption(page, "Server stopped");
  await page.waitForTimeout(2600);
  await r.cut();
  await startBackend();
  await api("PUT", "/api/settings/execution", { step_delay_seconds: 1.2 });
  await page.goto(`/jobs/${job2}`);
  await settle(page);
  await page.mouse.move(cursor.x, cursor.y);
  await caption(page, "Server started again");
  await r.resume();
  await r.say("r3");
  await show(page, page.getByText(/^1\. Check equipment deliveries/).first()); // finished before the stop, not redone
  await page.waitForTimeout(1500);
  await moveTo(page, 1100, 640, 1200);
  await r.done();
  await hideCaption(page);
  await r.cut();
  await waitFor(page, job2, ["waiting_approval"], 60_000);
  await page.goto(`/job-journey?job=${job2}`);
  await settle(page);
  await page.mouse.move(cursor.x, cursor.y);
  await r.resume();
  const fault = page.getByRole("button", { name: /Make 2nd email fail once/ });
  await r.say("r4");
  await show(page, fault);
  await click(page, fault);
  await page.waitForTimeout(1500);
  await r.done();
  await r.cut();
  await approveAll(page);
  await waitFor(page, job2, ["waiting_response", "waiting_external", "completed"], 60_000);
  await page.goto("/activity");
  await settle(page);
  await page.mouse.move(cursor.x, cursor.y);
  await r.resume();
  await r.say("r5");
  await show(page, page.getByText(/Skipped 'send_email'/).first());
  await page.waitForTimeout(2500);
  await maybeShow(page, page.getByText(/Resumed job after application restart/).first());
  await r.done();
  await caption(page, "50 seeded crash runs: 0 duplicate actions, 0 stuck jobs");
  await r.say("r6");
  await r.save();
});

// 3:15-4:15 · a job it was never built for, and a report you can check
test("c5 unseen job and citations", async ({ page }) => {
  test.setTimeout(600_000);
  const r = recorder("c5", page);
  await r.cut(); // everything until the dashboard shows is preparation, cut from the video
  // off camera: the switchgear review (one of the 3 demo jobs) runs on Amber's rules first...
  const { job_ids } = await api("POST", "/api/simulation/demo-jobs");
  switchgear = job_ids[1];
  for (let i = 0; i < 60; i++) {
    const s = (await api("GET", `/api/jobs/${switchgear}`)).status;
    if (s === "completed") break;
    if (["waiting_approval", "waiting_input"].includes(s)) await approveAll(page);
    await page.waitForTimeout(1500);
  }
  // ...then the real model from backend/.env is switched on (Settings -> AI) for the unfamiliar job
  const m = envModel();
  if (!m.provider || m.provider === "demo") throw new Error("set LLM_PROVIDER (and its key) in backend/.env for chapter 5");
  await api("PUT", "/api/settings/ai", { provider: m.provider, model: m.model });
  await page.goto("/dashboard");
  await settle(page);
  await page.mouse.move(cursor.x, cursor.y);
  await r.resume();
  await r.say("u1");
  const job3 = await typeJob(page, JOB3);
  await r.done();
  await r.cut();
  await page.getByText("Analyst Agent").first().waitFor({ timeout: 120_000 });
  await r.resume();
  await r.say("u2");
  await show(page, page.getByText("Analyst Agent").first());
  await r.done();
  await r.cut();
  await waitFor(page, job3, ["completed", "waiting_input", "waiting_approval", "failed"], 240_000);
  await page.reload();
  await settle(page);
  await page.mouse.move(cursor.x, cursor.y);
  await r.resume();
  await r.say("u3");
  await show(page, page.getByRole("heading", { name: "Final Report" }));
  await page.mouse.wheel(0, 250);
  await r.done();
  await page.goto(`/jobs/${switchgear}`);
  await settle(page);
  await page.mouse.move(cursor.x, cursor.y);
  await r.say("u4");
  await show(page, page.getByText(/Main busbar 4000 A minimum/).last());
  await r.save();
  await api("PUT", "/api/settings/ai", { provider: "demo", model: "" });
});

// 4:15-5:00 · proof, not claims, and close
test("c6 proof and close", async ({ page }) => {
  const r = recorder("c6", page);
  await page.goto(`${SCENES}?s=7`);
  await page.waitForTimeout(1200);
  await r.say("f1");
  await page.waitForTimeout(4600);
  await r.done();
  await r.say("f2");
  await page.waitForTimeout(6000);
  await r.done(1.2);
  r.mark("close");
  await page.goto(`${SCENES}?s=6`);
  await page.waitForTimeout(600);
  await r.say("close");
  await page.waitForTimeout(7000);
  await r.save();
});

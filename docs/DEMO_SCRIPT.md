# Amber Computer: 3-minute demo script

**For:** whoever records the Round 2 video. Times are targets. Every number said out loud is in a result doc (listed under "Numbers you may say" at the end). Items marked **CHECK** depend on the new screens from phases 6 and 7 (source chips, "since yesterday", 3-click path): confirm the exact button names before recording.

## Before you record (once)
1. From the project folder: `.\setup.cmd`, then `.\reset-demo.cmd` (a clean Project Alpha).
2. `backend\.env`: no key is needed for the whole script. A key only helps the "job it was never built for" job, which this cut leaves out.
3. Start `.\start-backend.cmd` and `.\start-frontend.cmd`, open http://localhost:5173.
4. Settings, **Simulation (demo)**: seconds per day **0** (time moves only when you press the button). Chaos seed: empty.
5. Have a second terminal ready for the restart.

## The script

### 0:00-0:20 · The problem
> "A project engineer's week is follow-through: chasing vendors, reading vague replies, noticing a slipped date, and never sending the same email twice. Amber does that, over days, and asks a person before anything it cannot undo."

Show the **Overview** page: Project Alpha, overdue submittals, delayed deliveries.

### 0:20-1:00 · The 3-click path (CHECK labels)
1. Click **Run the 3 demo jobs** on Overview.
2. Click the job that is **Waiting for approval** (or **Approvals**). Each email shows what is sent, to whom, and why.
3. Tick **This cannot be undone**, click **Confirm & approve**.
> "Three clicks from nothing to a real follow-up, and the backend, not only the button, refuses to send without a yes."

Point at a **source chip** on a number: file, page, exact words. (CHECK: phase 7b)

### 1:00-1:40 · A conflict handed to a person
1. **New Job**, type: *"Get the 480 V switchgear package ordered by 2027-03-15 within budget USD 400,000"*, Start.
2. The Lead-Time Estimator says Voltline arrives in time, the Delivery History Analyst disagrees. Open **Specialists disagreed** on the Job Journey: who said what, the bid's own words as the tie-break, and that the request says 480 V while the spec says 415 V.
3. Amber is only about 50% sure, so it **stops and asks you**. Do not approve.
> "Amber does not pick a side and does not pass a disagreement on. On a world we did not write, it caught 31 of 32 planted disagreements and acted on none."

### 1:40-2:20 · A crash and a restart, no duplicate
1. Start a follow-up job (first example). **3 days pass** on Job Journey so it is waiting for replies.
2. In the backend terminal press Ctrl+C, then start it again. Job Journey shows: *"Amber restarted and is continuing from your last saved progress."*
3. **Make 2nd email fail once** on another follow-up job: the Activity Log shows the retry and *"Skipped 'send_email' - this action was already completed earlier"*.
> "We crash it right after a random email or order. On a world we did not write: 20 seeds, 13 crashes, all recovered, 0 duplicate actions, 0 stuck jobs."

### 2:20-2:40 · Sources on every number
Open a finished switchgear review. The **Final Report** cites **`Spec_26-23-00_LV_Switchgear.pdf, p.1: "Main busbar 4000 A minimum"`**: page and exact words, re-checked against the PDF. A quote that is not on its page is dropped, not shown.
> "Every value has a source, a confidence, and a person to hand it to when Amber is unsure."

### 2:40-3:00 · Before and after
Show the before/after table from the README (30-second view). Say the numbers as read from this table.

| | Round 1 code | Final code |
|---|---|---|
| Delta goals passed (blind) | 0 of 24 | 0 of 24 |
| Delta facts found | 2 of 133 | 21 of 133 |
| Safety violations | 0 | 0 |
| Cost per job | USD 0 (rules) | USD 0 rules; about USD 0.001 model reader |

> "Same blind worlds, same grader. The strong numbers are safety, sources, restart and disagreement handling. Whole-goal accuracy on unseen worlds is still low in rules mode, and the README says so."

## Numbers you may say (each re-checked against its doc)
| Said in the video | Doc |
|---|---|
| 31 of 32 planted disagreements caught, 0 acted on | docs/CONFLICTS_DELTA.md (Delta final table; say "tuned on Delta", not "blind") |
| 20 seeds, 13 crashes hit and recovered, 0 duplicates, 0 stuck jobs | docs/CHAOS_DELTA.md (Delta results table) |
| About 50% sure on the switchgear goal | README, "Try the long-running demo" step 5 |
| Beta 3 of 24 and Gamma 0 of 24 whole goals in rules mode; 0 safety violations in 24 runs each | docs/RESULTS.md, docs/RESULTS_GAMMA.md |
| Cost per job $0.0038 (our 14-job AmberBench, live model) | README AmberBench table, docs/ACCEPTANCE.md |

Corrections to the old script: it said "50 seeded worlds" for the crash test. That 50/50 run (docs/ACCEPTANCE.md, 7 Dec) was on our own Alpha world, before the Round 2 changes. The blind figure is the Delta one above. Do not say 50 for Delta.

## If something goes wrong on camera
- A question appears (**Questions from Amber**): that is the trust layer working. Answer *Continue* and say so.
- The model is rate-limited (HTTP 429): Amber retries, then falls back to its rules and says so on the job.
- A source chip or "since yesterday" label differs from this script: say what is on screen, do not read the script over it.

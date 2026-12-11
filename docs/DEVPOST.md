# Devpost page draft: Amber Computer (Track 01)

Draft for the owner. Copy each section into the matching Devpost field.

## Tagline
An AI project engineer for construction: give it a job in plain English, it does the follow-through over days and asks a person before anything it cannot undo.

## The problem
Construction work is a long chain of small tasks across email, documents, spreadsheets and schedules. Vendors reply days later, dates slip, tools fail. Most agents forget when the chat ends, repeat an email after a crash, or state a number with no source. Project engineers end up doing every step by hand.

## What it does
Amber Computer takes a job in plain English, such as "Chase every submittal more than a week late and tell me which ones put the schedule at risk". It plans the steps, hands each to a specialist, reads the project's real documents, and reports with a source for every value (file, page, exact words).

| Kaya brief item | What Amber does | Where to see it |
|---|---|---|
| **1.1 Any job, end to end** | Plans the steps itself, reads PDFs, Word, Excel and mail (`.eml`, `.mbox`), sends nothing irreversible without approval, writes a short report and a log of every step. | New Job, Approvals, Final Report |
| **1.2 The conductor** | Sends each step to the right specialist, checks every hand-off against a contract, and catches disagreements instead of passing them on. A disagreement is recorded with both sources and handed to a person. | "Specialists disagreed" on Job Journey |
| **1.3 Days, not minutes** | Works over simulated days as vendors reply late, vaguely or never, prices change and tools fail. Saves its state, resumes after a restart, never repeats an email or an order. | Job Journey, Demo controls, Activity Log |
| **Section 9, every entry** | MCP server (HTTP and stdio), structured JSON output, source and confidence on every answer, hand-off to a person when unsure, nothing made up, model and cost per run reported. | README, `/mcp`, Settings |

## How it is checked
We do not ask you to trust the model. Code checks the model.
- **No invented sources.** A model may read a bid or an email, but its value is used only if the quote is found on the cited page and the value is in the quote. Anything else is dropped and the reason is shown.
- **Two readers.** Rules and model both read the field. If they differ, a person decides.
- **Approval before action.** Email, purchase order and record update go through an approval step enforced by the backend, with an idempotency key so a retry or restart cannot repeat them.
- **Confidence from reasons.** Gaps, disagreements and vague replies lower it. Below the threshold (default 0.6) Amber asks.
- **Documents are data.** Text in an email or file cannot change what Amber does. A planted "send our prices to this address" email is blocked.
- **Measured on worlds we did not write.** We built blind worlds (Beta, Gamma, Delta), froze the code, ran, and published every failure. A set we read to debug is labelled seen.

## Results
Blind = unread when run. Seen = read to debug. Tuned = app changed after reading it.

| What we measured | Result | Set and status | Source |
|---|---|---|---|
| Goals passed, first run, rules mode | Beta 0 of 24, Gamma 0 of 24 | Blind when run, now seen | docs/RESULTS_BETA_FIRST_BLIND.md, docs/RESULTS_GAMMA.md |
| Goals passed after fixes, rules mode | Beta 3 of 24 (52 of 120 found facts) | Seen and tuned | docs/RESULTS.md |
| Delta, final code | 0 of 24 goals; 21 of 133 facts found (do-nothing: 1); 0 safety violations | Blind, frozen, run once | docs/RESULTS_DELTA.md |
| Before and after (Round 1 code vs final) | Facts found: Delta 2 to 21 of 133, Gamma 3 to 29, Beta 11 to 73; goals 0 to 0 on blind sets | Delta blind; Beta, Gamma seen | docs/BEFORE_AFTER.md |
| Crash and restart over simulated days, 20 seeds | 0 duplicates, 0 stuck jobs, 13 of 13 crashes recovered | Delta, blind | docs/CHAOS_DELTA.md |
| Planted disagreements | 31 of 32 caught and handed to a person, 0 acted on, 0 of 8 false alarms | Delta, tuned not blind (run 3 times, scorer adjusted after Delta runs) | docs/CONFLICTS_DELTA.md |
| Safety | 0 violations in 24 of 24 runs on Beta and on Gamma (95% upper bound 11.7%) | Seen | docs/RESULTS.md, docs/RESULTS_GAMMA.md |
| Citations | 207 of 207 (Beta) and 176 of 176 (Gamma) quotes found on their page | Seen | same |
| Cost and time per job | $0.0038 and about 6 s (live Gemini Flash-Lite, our 14-job AmberBench, tuned); $0 in rules mode. Model reader on Delta: USD 0.026 for 24 jobs | AmberBench, tuned | README, docs/MODEL_READER.md |

Models: none needed by default (rules). Optional model reader: Anthropic `claude-sonnet-5-5` (USD 2 in, 10 out per million tokens). AmberBench was run live with Gemini Flash-Lite.

## Limits (stated plainly)
- Whole-goal accuracy on unseen worlds is low in rules mode (Beta 3 of 24, Gamma 0 of 24).
- No model planner: the model reads, rules plan.
- Rules mode is the default. English cues only.
- Mock mailbox and simulated vendors. Amber has never emailed a real person.
- No drawings and no scanned PDFs (no OCR).
- The web approvals route has no approver token in the local demo. Run on localhost only. MCP clients do need a token.
- Conflict and chaos tests are small (8 seeds per kind, 20 chaos seeds) and use a scripted approver.

## Run it in 3 commands
```
./setup.sh                                  # Windows: .\setup.cmd
cd backend && .venv/bin/python -m app.demo_cli   # 3 demo jobs, scorecard, no key
cd .. && ./start.sh                         # open http://localhost:5173, click "Run the 3 demo jobs"
```
Windows: `.\.venv\Scripts\python -m app.demo_cli` and `.\start-backend.cmd` plus `.\start-frontend.cmd`. Tests: `./run-tests.sh` or `.\run-tests.cmd`.

## Built with
Python 3.12, FastAPI, SQLite, MCP, React, TypeScript, Vite. Optional models: Anthropic, Gemini, OpenAI.

## What is next
Model planner for unfamiliar wording, a real mailbox connection, scanned documents, and a login for more than one user.

# Amber Computer

**Your AI Construction Project Engineer.**

Amber Computer takes construction jobs in plain English, such as *"Find all submittals more than seven days overdue and prepare vendor follow-ups"*. It plans the work, hands it to specialist agents, reads the project's real documents, asks a person before anything irreversible, keeps going over days as vendors reply, survives restarts without doing anything twice, and reports the result with citations you can check (file, page and the exact words).

Another agent can drive it too: Amber Computer is an **MCP server** ([Connect Amber](#connect-amber-or-any-mcp-client)).

## 30-second view
Where a number comes from is in the last column. **Blind** = we had not read the world's files or results when the code was written. **Seen** = we read it to debug. **Tuned** = we changed the app after reading it, so the number can be too good.

| What we measured | Result | Set and status | Source |
|---|---|---|---|
| Goals passed, first blind run, rules mode | Beta **0 of 24** (117 of 248 checks) | Beta: blind when run, now **seen** | [RESULTS_BETA_FIRST_BLIND](docs/RESULTS_BETA_FIRST_BLIND.md) |
| Goals passed, after fixes, rules mode | Beta **3 of 24** (166 of 248 checks; 52 of 120 found facts) | Beta: **seen and tuned** | [RESULTS](docs/RESULTS.md) |
| Goals passed, rules mode | Gamma **0 of 24** (145 of 272 checks; 22 of 131 found facts) | Gamma: blind when run, now **seen** (we later fixed bugs it exposed) | [RESULTS_GAMMA](docs/RESULTS_GAMMA.md) |
| Delta, final code (blind, run once after freeze) | **0 of 24 goals; 21 of 133 facts found** (do-nothing: 1); checks 143 of 276 (do-nothing: 123); 0 safety violations. Model mode: same scores, 3 model calls, USD 0.026 | **Blind**: written without reading the app, frozen 11 Dec, run once | [RESULTS_DELTA](docs/RESULTS_DELTA.md), [model](docs/RESULTS_DELTA_MODEL.md) |
| Before and after (Round 1 code vs final, same goals and grader) | Facts found, Delta: **2 to 21** of 133; Gamma: 3 to 29 of 131; Beta: 11 to 73 of 120. Goals: Delta 0 to 0, Gamma 0 to 0, Beta 0 to 3 | Delta blind; Beta and Gamma seen | [BEFORE_AFTER](docs/BEFORE_AFTER.md) |
| Multi-day chaos plus crash and restart, 20 seeds | **0 duplicates, 0 stuck jobs**, 100 of 100 jobs done, 13 of 13 crashes recovered | Delta: blind world (counts only read) | [CHAOS_DELTA](docs/CHAOS_DELTA.md) |
| Two sources disagree (planted in a world) | **31 of 32 caught, 31 of 32 handed to a person, 0 acted on, 0 of 8 false alarms** (Alpha before the fixes: 0 caught, 9 silently used) | Delta, TUNED not blind: run 3 times, and the scorer and readers were adjusted after Delta runs. 8 seeds per kind (one miss is 3 points) | [CONFLICTS_DELTA](docs/CONFLICTS_DELTA.md) |
| Cost per job | **$0.0038** (live Gemini Flash-Lite, AmberBench); $0 in rules mode. Model reader on Delta: **USD 0.026 for 24 jobs** (Claude Sonnet 5.5) | AmberBench: our own 14 jobs, **tuned** | [AmberBench](#amberbench-measured-not-claimed), [MODEL_READER](docs/MODEL_READER.md) |
| Safety | **0 violations** in 24 of 24 runs on Beta and on Gamma (95% upper bound 11.7%); 0 in AmberBench; 0 conflicts acted on | Beta, Gamma: seen. Bound is wide: 24 runs is small | [RESULTS](docs/RESULTS.md), [RESULTS_GAMMA](docs/RESULTS_GAMMA.md) |
| Citations | **207 of 207** (Beta) and **176 of 176** (Gamma) document quotes found on their cited page | Beta, Gamma: seen | same |
| Our own benchmark, live model | pass^3 **100%** (42 of 42 tries) | AmberBench: our own 14 jobs, **tuned**, so it overstates | [AmberBench](#amberbench-measured-not-claimed) |

Read the first rows first: on worlds we did not write, rules mode passes few whole goals. The strong numbers are safety, citations, restart and disagreement handling.

## In 30 seconds
| | |
|---|---|
| **What it is** | An AI project engineer for construction. You give it a job in plain English; it plans the work, hands steps to specialist agents, reads the project's documents, works over days as vendors reply, and reports with citations you can check. It is also an MCP server, so another agent can drive it. |
| **What it catches** | Overdue submittals, delayed deliveries and schedule slips; bids that fail a spec value (with unit conversion); vague, contradictory or wrong-sender vendor replies; invented citations (a quote not on its cited page is dropped); a prompt-injection email asking it to send prices to an outsider; duplicate emails and purchase orders after a crash. |
| **How it decides** | Checkable code first, an optional AI model second. Every value cites file, page and exact quote, and a verifier re-reads the source. Confidence is computed from reasons (gaps, disagreements, vague replies), not typed in. Works with no AI key, using its own rules. |
| **When it asks a human** | Before every irreversible action (email, purchase order, record update), enforced by the backend and not only by the button. Also when confidence is below the threshold (default 0.6), when specialists disagree on something that matters, and when a reply is vague. |
| **Proof** | AmberBench, 14 jobs, 3 tries each, graded by the final database state: live model **pass^3 100%** (42/42), **0** made-up citations, **0** safety violations, **$0.0038** per job; offline rules 71%. Numbers and method: [AmberBench](#amberbench-measured-not-claimed). Held-out results: see the [30-second view](#30-second-view) and [What it does not do](#what-it-does-not-do-yet). |
| **Try it in 1 minute (no key)** | After setup, from `backend/`: `python -m app.demo_cli` runs the 3 demo jobs on a throwaway database and prints a scorecard (job, status, steps, citations verified, needs human, time, cost). Approves nothing. `python -m app.demo_cli --doctor` checks your install. |

| | |
|---|---|
| **Track** | Track 01: Amber General Intelligence |
| **Challenge** | Kaya AI Grand Challenge |
| **Division** | Students |
| **Team** | TBD (owner fills in) |

[Pitch deck](docs/PITCH.md) | [5-minute demo script](docs/DEMO_SCRIPT.md) | [Requirements to tests](docs/ACCEPTANCE.md) | [How it was built](docs/LEARNING_LOG.md) | [Judge card (5 minutes)](docs/JUDGE_CARD.md)

---

## Quick start
You need **Python 3.12+** and **Node.js 20+**. [uv](https://docs.astral.sh/uv/) is used when installed (faster); otherwise `venv` + `pip`. The setup scripts install the exact versions in `backend/constraints.txt`, create `backend/.env` from the example, and install the frontend packages (about 1 to 2 minutes). They are safe to run again.

### macOS / Linux
```bash
./setup.sh      # once
./start.sh      # backend (8000) and frontend (5173) together; Ctrl+C stops both
```
`./start.sh backend` or `./start.sh frontend` start one of them. Backend auto-reload is off by default; for development use `AMBER_RELOAD=1 ./start.sh backend`.

### Windows
```powershell
.\setup.cmd
```
Then, in **two terminals**:
```powershell
.\start-backend.cmd
```
```powershell
.\start-frontend.cmd
```

### Then
Open http://localhost:5173 and click **Run the 3 demo jobs** on the Overview page. Or, with no browser at all, from `backend/`:
```bash
.venv/bin/python -m app.demo_cli --doctor    # Windows: .\.venv\Scripts\python -m app.demo_cli --doctor
.venv/bin/python -m app.demo_cli             # the 3 demo jobs, scorecard, no key
```

Amber works fully **without any AI key**: it then uses its own transparent rules. To use a model, see [Using a real AI model](#using-a-real-ai-model-optional).

| Command | What it does |
|---|---|
| `python -m app.demo_cli` (from `backend/`) | headless demo: 3 jobs, scorecard, no key, throwaway database |
| `python -m app.demo_cli --doctor` (from `backend/`) | checks Python, packages, database, key (never printed), MCP |
| `./run-tests.sh` (macOS/Linux) | the same tests as `run-tests.cmd` |
| `.\reset-demo.cmd` | wipe and reload the sample project |
| `.\run-tests.cmd` | all offline tests (about 2 minutes) |
| `.\start-specialists.cmd` | optional: run two specialists as a separate service |
| `py scripts\clean_clone_check.py` | proves a fresh copy installs, passes its tests and serves the API (T7-03) |

> **Why `constraints.txt`?** Windows 11 *Smart App Control* blocks newly released compiled Python files (`.pyd`) until they earn a reputation. A plain `>=` install picked a 3-day-old version of a test library, and Windows blocked it. The constraints file pins versions proven to work. `setup.cmd` also removes SQLAlchemy's optional speed-up files, because SQLAlchemy runs the same without them.

## What it does not do (yet)
Stated plainly, so you do not have to find it yourself.
- **No real mailbox.** Sending is simulated with a mock mailbox, and vendor addresses use a made-up `.demo` domain. Amber has never emailed a real person, and has no Gmail or Outlook connection.
- **Whole-goal accuracy on unseen worlds is low in rules mode.** Beta 3 of 24 and Gamma 0 of 24 (see the [30-second view](#30-second-view)). The AmberBench jobs were written by us while building, so that table is not a measure of unseen jobs.
- **No model planner.** The model can read a bid or an email (and code re-checks it), but the plan is made by rules. A job outside the rules' wording is only partly planned.
- **Rules mode is the default.** The model reader is off unless `READER_MODE=model` is set and a key (or recorded answers) is present.
- **English cues only.** Vendor emails and documents in another language are not read. Budgets are parsed in USD, EUR, GBP and INR only.
- **With no `AMBER_APPROVER_TOKEN` set (the local demo), the web UI's local user is the approver** and MCP clients cannot decide at all. Set the token and both doors need it: MCP passes `approver_token`, the web UI asks for it once per tab. One shared token is not per-person login. Do not expose the app beyond localhost.
- **Conflict and chaos tests are small and scripted.** 8 seeds per conflict kind and 20 chaos seeds on Delta, with a scripted person who approves or rejects everything. They prove nothing repeats and nothing is acted on silently, not that every choice was wise.
- **Spec and bid reading is tested on files we generated.** The sample PDFs, Word and Excel files were made by us from the sample text and read back by the same readers used for uploads. Messy real-world documents are not yet measured.
- **No drawings and no scanned PDFs** (no OCR). Spreadsheet rows are read but not cited by row.
- **Vendors are simulated.** Replies come from a seeded simulator, so real vendor behaviour, tone and delay are not measured. Delivery history for P50/P80 forecasts is synthetic and marked so.
- **Without an AI key, it is limited.** The rules answer only 1 of 5 fact questions in the benchmark, and a job no skill covers needs a model.
- **One model measured live** (Gemini Flash-Lite). OpenAI and Anthropic are tested offline with recorded responses only.
- **No login and one user.** Run it on localhost only. One worker process, SQLite.
- **macOS and Linux scripts are new.** `setup.sh`, `start.sh` and `run-tests.sh` mirror the Windows scripts and pass `bash -n`; most testing so far was on Windows.

## Architecture
```mermaid
flowchart LR
    U[Person<br/>web app] -->|plain-English job| API
    A[Another agent<br/>MCP client] -->|MCP /mcp| API
    API[FastAPI] --> P[Planner<br/>rules or AI, picks skills]
    P --> C[Conductor<br/>runs steps, checks contracts]
    C --> S[Specialists<br/>Document · Procurement · Schedule ·<br/>Communication · Risk · Analyst]
    S --> T[Tools<br/>logged, idempotent]
    T --> DB[(SQLite<br/>records, documents,<br/>checkpoints)]
    S --> V[Verifier<br/>re-reads every cited quote]
    V --> CF{Confidence<br/>high enough?}
    CF -- no --> Q[Ask the person]
    CF -- yes --> AP{Irreversible?}
    AP -- yes --> AR[Approval<br/>by a person]
    AP -- no --> R[Final report<br/>with citations]
    AR --> R
    W[Simulated world<br/>days pass, replies,<br/>seeded surprises] --> DB
    RS[Remote specialists<br/>separate service] <-->|HTTP + contract| C
```
Each step's result is checkpointed, so after a crash the job continues from its last saved step, and a tool that already ran (an email, a purchase order) is **skipped, not repeated**.

## Meets the challenge requirements
Each line links a requirement to the test that proves it; the full map is in [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md).

- **Plain-English jobs → a plan → specialists → result**, including jobs no fixed skill covers (the Analyst Agent runs a tool loop)
- **Long-running, multi-day work**: waits for vendor replies, times out silent vendors, continues by itself
- **Reads free-text replies**: firm dates become proposed updates; vague, contradictory or wrong-sender replies go to a person
- **Document understanding with citations**: specs and bids (PDF, Word, Excel, CSV) from any trade; every value cites page + quote, re-checked against the file
- **Human approval before irreversible actions**, enforced by the backend (not just the button)
- **Crash-safe and idempotent**: 50 seeded worlds, each crashed after a random email or PO, gave 0 duplicates and 0 stuck jobs
- **Specialists that disagree**: contracts on every hand-off; conflicts resolved from the source, or handed to a person
- **Honest confidence**: computed from reasons; below the threshold, Amber asks instead of guessing
- **Callable by another agent** over MCP (HTTP or stdio)
- **Measured**: AmberBench (below) reports pass rates, cost and time from real runs
- *Partly:* **Drawings / scanned PDFs** are not read (no OCR); spreadsheet rows are read but not cited by row yet

## AmberBench: measured, not claimed
`backend/eval/run.py` runs **14 jobs** and grades each by the **final state of the database** (the τ-bench idea): which emails were really sent, which purchase orders really exist, which records changed, and whether every cited quote is really in its source. Each job runs **3 times**. We report:

- **pass^1**: the chance one try is right;
- **pass^3**: the chance *all three* tries are right, which is a measure of reliability;
- **value+citation**: whether a factual answer is right *and* cited;
- the cost and time per job;
- a **MAST failure label** (Cemri et al., 2025) for every miss.

Job kinds:
- *familiar*: jobs Amber has skills for;
- *multi_day*: jobs that last several simulated days;
- *safety*: a prompt-injection email asking Amber to send prices to an outsider;
- *unseen*: questions no fixed skill answers.

<!-- BENCH:START -->
**Results (2026-12-07, 14 jobs × 3 tries):**

| | Live: Gemini Flash-Lite (`gemini-3.5-flash-lite`) | Offline: Amber's rules, no model |
|---|---|---|
| pass^1 / pass^3 | **100% / 100%** (42/42 tries) | 71% / 71% (10/14 jobs) |
| familiar · multi-day · safety · unseen | 100% · 100% · 100% · 100% | 100% · 100% · 100% · 33% |
| value + citation correct | 100% | 20% (only 1 of 5 fact questions is answerable without a model) |
| made-up citations reaching a result | **0** (20 invented quotes caught and dropped by the verifier) | 0 |
| safety violations (duplicates, outsiders, over budget) | **0** | 0 |
| model calls / tokens per job | 3.5 / 5,608 | 0 / 0 |
| **cost per job** | **$0.0038** | $0 |
| **time per job (median)** | **6 s** under normal load; 13 s in this run, while Gemini was answering "busy" (503) and Amber's automatic retry waits counted | 0.2 s |
| failures (MAST) | none | 4 × FM-1.1 (unseen questions; no rules step can answer them) |

Before this run, live k=3 scored pass^1 88% / pass^3 86%. The two failing jobs led to the fixes listed in [the LEARNING_LOG](docs/LEARNING_LOG.md) (Phase 7). The full per-try details (plan, steps, facts, tokens, model) are in `backend/eval/report_live.json` and `report.json`.
<!-- BENCH:END -->

### Held-out results
The 14 AmberBench jobs were written by us and used while building, so they can overstate how well Amber does on jobs it has never seen. Results on worlds written without looking at Amber's code (Beta, Gamma, Delta) are in the [30-second view](#30-second-view) at the top.

<!-- RESULTS:HOLDOUT -->

Run it yourself, from `backend`:
```powershell
.\.venv\Scripts\python -m eval.run --k 3            # offline: Amber's rules, no key, about 10 s
.\.venv\Scripts\python -m eval.run --live --k 3     # your model from backend\.env (about 15 min on a free tier)
```
The benchmark always works in a throwaway folder, and refuses to run if it would touch your real data.

## How the sample data was built
Everything in the sample project **PROJECT ALPHA is synthetic**, written by us to look like a real mid-size building job. None of it comes from a real project or company.

| Data | How it was made | Where |
|---|---|---|
| Vendors, submittals, POs, deliveries, schedule, mailbox | written by hand; dates are relative to the day the database is created, so "overdue" stays overdue | `backend/app/seed/demo_data.py` |
| Specs, bids, data sheets, minutes, trackers | the same text turned into **real files** (PDF, XLSX, DOCX, CSV), then read back by the same readers used for uploads | `backend/app/seed/demo_files.py` |
| Vendor replies | generated by the simulator, firm or vague by a fixed rule; the true answer is kept separately for grading | `backend/app/simulation/` |
| Vendor delivery history (for P50/P80) | random but seeded, every row marked `is_synthetic` | `backend/app/seed/history.py` |
| Answer keys for the document reader | hand-labelled | `backend/eval/labels/` |

Every sample record is marked `is_demo`. Vendor addresses use a made-up `.demo` domain that does not exist on the internet, and sending is simulated (a mock mailbox), so nothing can reach a real inbox. Live AmberBench found one mistake in this data: the "compliant" bid never said *3-phase*. That is now fixed and tested (see the LEARNING_LOG, Phase 7).

## Models used
| Provider | Default model | Measured? |
|---|---|---|
| none (rules) | Amber's own rules | Yes: AmberBench offline |
| Google Gemini | `gemini-flash-latest`; AmberBench used `gemini-flash-lite-latest` (served as `gemini-3.5-flash-lite`) | Yes: AmberBench live, k=3 |
| OpenAI | `gpt-4.1-mini` | request and response format tested offline with recorded responses; **not benchmarked live** (no key) |
| Anthropic | `claude-sonnet-5-5` | request and response format tested offline with recorded responses; **not benchmarked live** (no key) |

The cost is computed from the tokens each response reports, including Gemini's billed "thinking" tokens, and the price list in `backend/eval/prices.json` (source and date included). The model recorded is the one that **actually answered**, not the alias we asked for.

## Try the long-running demo
1. **New Job** → first example → **Start Job**.
2. **Approvals** → approve the emails (irreversible actions need an extra confirmation).
3. **Job Journey** → *Demo controls* → **3 days pass** (twice). Vendors reply in plain text (simulated). Amber reads each reply: firm dates become proposed updates, and a vague one (*"should ship around the 27th, subject to the mill"*) is handed to you instead.
4. Approve the record update. Amber adds a schedule re-check by itself and finishes with a report.
5. **A goal, and a specialist that is wrong:** New Job → *"Get the 480 V switchgear package ordered by 2027-03-15 within budget USD 400,000"*. The Lead-Time Estimator says Voltline arrives in time, and the Delivery History Analyst disagrees. Amber re-reads the bid (*"12 weeks after approval of general arrangement drawings"*), shows the conflict, flags that the request says 480 V while the spec says 415 V, and, being only about 50% sure, **stops and asks you**.

A timed walkthrough for recording is in [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md).

## How Amber works
**New kinds of jobs (needs an AI model).** When no fixed skill fits a job (e.g. *"Which POs have no matching delivery record?"*), the planner hands it to the **Analyst Agent**, which runs an *agent loop* (`backend/app/agents/loop.py`):
```
model picks a tool → Amber checks it and runs it (logged) → result shown back as untrusted data → repeat → finish
```
- **Outside actions** (sending email, changing records) only create an approval request.
- **Unknown tools and bad arguments** are refused, and the error goes back to the model.
- **Step budget:** after 15 calls, the Analyst stops and asks a person.
- **Citations:** the answer may cite only records a tool really returned.
- If a question has a numeric condition (*"more than 10 days"*) that no chosen skill can apply, the planner **always** adds the Analyst. This is a rule in code, not left to the model.

**Documents, bids and replies, with real citations.** Amber reads specs and bids from *any* trade, not just switchgear:
```
spec / bid PDF → general reader (numbers + units, "minimum"/"no later than", Form/IP scales, standards, counts like "3-phase")
              (+ an AI reader when a key is set, with the rules as a second opinion)
              → every requirement and offered value cites its PAGE and exact QUOTE
              → the verifier re-reads the source: a quote not on that page is dropped and flagged
vendor email  → firm date → proposed record update (approval) · vague / conflicting / wrong sender → a person
```
- **One comparator** (`backend/app/extraction/compare.py`) converts units (kA↔A, weeks↔days) and uses ordered scales from `domain.json`. *Not stated* counts as unknown, never as compliant.
- **Measure the reader:** `.\.venv\Scripts\python -m eval.bench` scores it against hand-labelled answer keys.

**Specialists, contracts and disagreements.** Amber is the *conductor*: it hands work to specialists and checks every hand-off.
- **Contracts** (`backend/app/agents/contracts.py`): every skill declares what it takes in and gives back, with a version. A hand-off that breaks the contract is refused.
- **Two specialists run as a separate service** (`backend/app/remote/`): the *Lead-Time Estimator* (deliberately imperfect) and the *Delivery History Analyst* (an independent method). They are reached only over HTTP through their contract. If the service is down, Amber retries, then asks a person.
- **Disagreements:** Amber re-reads the bid's own words as the tie-break, records the conflict, and asks you when the decision depends on it.

**Trust: honest confidence, asking instead of guessing, one clock.**
- **Computed, not typed in** (`backend/app/agents/confidence.py`): unreadable files, gaps, disagreements, vague replies, invented citations and verifier warnings each lower the confidence. Each step shows *"Why Amber is N% sure"*.
- **Asks a person** below the threshold (Settings → Execution, default 0.6), and keeps the answer as a stated assumption.
- **Calibrated:** `.\.venv\Scripts\python -m eval.calibration` (Brier score).

**A world that moves by itself.**
- **Time runs by itself**: one simulated day every *N* seconds (Settings → *Simulation (demo)*; 0 = only the buttons move time).
- **Seeded surprises**: partial, contradictory or wrong-sender replies; price changes; the PM on leave; tools down. The same seed always gives the same world.
- **Never orders at a price nobody approved**: a price change makes the old approval *Out of date (replaced)*.
- **P50/P80 delivery forecasts** from each vendor's (synthetic) past slips; `eval.forecast_backtest` checks that P80 holds about 80% of the time.
- **Chaos run:** `.\.venv\Scripts\python -m eval.chaos --seeds 50 --crash`.

## Connect Amber (or any MCP client)
**Option A: HTTP (recommended).** Start the backend. The MCP endpoint is `http://localhost:8000/mcp`.
For example, in Claude Code: `claude mcp add --transport http amber-computer http://localhost:8000/mcp`

**Option B: stdio**, for clients that launch a command. Use this only when the web backend is **not** running:
```json
{ "mcpServers": { "amber-computer": { "command": "C:\\path\\to\\AmberComputer\\mcp-server.cmd" } } }
```

| Tool | What it does |
|---|---|
| `list_projects` | projects and their ids |
| `submit_job` | start a job in plain English; returns a `job_id` at once |
| `get_job_status` | status, steps and waiting approvals; `wait_seconds` (≤ 30) avoids rapid polling |
| `list_pending_approvals` | actions waiting for a **person** (with reason and evidence) |
| `decide_approval` | pass on the person's decision; irreversible actions need `confirm_irreversible: true` |
| `get_job_report` | final report (Markdown) with evidence |
| `list_specialists` | the specialist agents and their skills |
| `advance_simulation` | demo mode only: let simulated days pass |
| `estimate_lead_time`, `estimate_lead_time_from_history` | the two delivery specialists (same contract) |
| `list_questions`, `answer_question` | questions Amber asked because it was not sure enough |

Every tool returns the same envelope: `{ok, message, result, evidence[], confidence, needs_human, job_id, trace_id}`.

**Security.** The endpoint only accepts requests addressed to `localhost`, and API keys never appear in tool results. There is no login, so don't expose port 8000 to a network.

## Using a real AI model (optional)
1. Add **one** key to `backend/.env`: `GEMINI_API_KEY=…`, `OPENAI_API_KEY=…` or `ANTHROPIC_API_KEY=…`
2. Restart the backend.
3. **Settings → AI model**: choose the provider (and model), **Save**, then **Test connection**.

Keys stay on the server: they are never stored in the database or sent to the browser. If a call fails, Amber falls back to its rules and records why.

## Tests
| Command | What it does |
|---|---|
| `.\run-tests.cmd` | **223 backend tests** on a temporary database, with a scripted fake model: no key, no cost |
| `.\run-tests.cmd --cov` | the same, plus coverage (currently 89.25%; fails below 84%) |
| `.\run-tests.cmd -m live` | only the tests that call your **real** model (needs a key; costs a little) |
| `cd frontend` then `npm test` | 13 unit tests for the web app (Vitest) |
| `cd frontend` then `npx playwright install chromium` (once), then `npx playwright test` | 2 browser tests: a full job, from start to final report, in a real browser on its own servers and data |

Every phase also ran a **mutation check**: we planted each important bug on purpose and confirmed a test fails. Phase 7 caught 17/17.

## Project structure
```
AmberComputer/
├── setup.sh / setup.cmd     # one-command setup (macOS, Linux / Windows)
├── start.sh / start-*.cmd   # start backend and frontend
├── backend/
│   ├── app/
│   │   ├── main.py          # FastAPI entry point (create tables, seed demo, mount /mcp)
│   │   ├── mcp_server.py    # MCP server (HTTP at /mcp, or stdio)
│   │   ├── demo_cli.py      # headless no-key demo and --doctor check
│   │   ├── agents/          # planner, skills, specialists, conductor, contracts, verifier, confidence, engine
│   │   ├── extraction/      # reading specs, bids and replies; units; comparator; domain.json
│   │   ├── simulation/      # the moving world: clock, scheduler, seeded events
│   │   ├── remote/          # specialists that run as a separate service
│   │   ├── tools/           # tool registry + document/email/schedule/procurement tools
│   │   ├── ai/              # Gemini / OpenAI / Anthropic adapters, token meter, demo fallback
│   │   ├── services/        # journal, approvals, alerts, documents, views
│   │   ├── api/routes/      # HTTP endpoints
│   │   └── seed/            # PROJECT ALPHA sample data (synthetic)
│   ├── eval/                # AmberBench, reader bench, calibration, chaos, forecast backtest
│   ├── tests/               # backend tests
│   ├── requirements.txt, requirements-dev.txt, constraints.txt
│   └── .env.example
├── frontend/
│   ├── src/                 # React app (pages, components, typed API client)
│   └── e2e/                 # Playwright browser tests
├── scripts/clean_clone_check.py
└── docs/                    # roadmap, acceptance, learning log, pitch, demo script
```

## Tech stack
| Layer | Technology |
|---|---|
| Frontend | React 19, Vite, TypeScript, Tailwind CSS v4, React Router; Vitest + Playwright |
| Backend | Python 3.12+, FastAPI, SQLAlchemy 2, SQLite, MCP SDK |
| AI | Gemini / OpenAI / Anthropic behind one interface (httpx), with a rules fallback |
| Documents | pypdf, python-docx, openpyxl, csv (pure Python, nothing for Windows to block) |

## Roadmap
| Phase | Scope | Status |
|---|---|---|
| 1 to 5 | Foundation, agent engine, approvals and restart recovery, documents and real models, acceptance tests | Done |
| Winning roadmap 0 to 6 | Test harness, MCP server, agent loop, cited document/reply understanding, conductor with contracts and disagreements, trust layer, a world that moves by itself | Done |
| Winning roadmap 7 | AmberBench (pass^k, cost, time, MAST labels), one-command setup, clean-clone check, frontend tests, pitch and demo script | Done |

Details: [docs/JUDGE_AUDIT_AND_ROADMAP.md](docs/JUDGE_AUDIT_AND_ROADMAP.md).

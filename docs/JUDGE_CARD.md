# Judge card: check Amber Computer in 5 minutes

Setup once: `./setup.sh` (macOS/Linux) or `.\setup.cmd` (Windows). No AI key is needed for any step below.

1. **Install health (30 s):** from `backend/`, `python -m app.demo_cli --doctor` prints Python, packages, database, key present or not (never the key) and MCP.
2. **Accuracy, run it (1 min):** `python -m app.demo_cli` runs the 3 demo jobs on a throwaway database and prints job, status, steps, citations verified, needs human, time and cost.
3. **Accuracy, the numbers (1 min):** README "AmberBench" table: 14 jobs x 3 tries, graded by final database state, pass^1 and pass^3, cost and time per job. Re-run offline with `python -m eval.run --k 3` (about 10 s). Held-out results are marked pending.
4. **Accuracy, citations (30 s):** open any job report in the app; each value shows file, page and exact quote. The verifier drops a quote that is not on its page (README table: made-up citations reaching a result = 0).
5. **Customer value (1 min):** `./start.sh`, open http://localhost:5173, click **Run the 3 demo jobs**: overdue submittals with vendor follow-ups, a switchgear bid review, a schedule recovery plan. Plain English in, a checked report out.
6. **Customer value, long-running (30 s):** Job Journey, Demo controls, "3 days pass": vendors reply in free text, firm dates become proposed updates, a vague reply goes to a person.
7. **Trust, approvals (30 s):** nothing irreversible runs without a person. `demo_cli` prints what waits; the backend refuses an unapproved action even if called directly (`test_07_irreversible_actions_require_approval` in `backend/tests/test_acceptance.py`).
8. **Trust, honesty (30 s):** the README section "What it does not do (yet)" lists the limits (simulated mailbox, held-out results pending, generated test files, no OCR).
9. **Build quality (30 s):** `./run-tests.sh` or `.\run-tests.cmd` runs the offline suite with a scripted fake model; requirement-to-test map in `docs/ACCEPTANCE.md`; a fresh-clone check in `scripts/clean_clone_check.py`.
10. **Integration (30 s):** Amber is an MCP server at `http://localhost:8000/mcp`; the tool table is in the README ("Connect Amber").

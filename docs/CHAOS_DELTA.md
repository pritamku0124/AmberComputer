# Chaos test on the blind Delta world

Track 01, item 1.3 ("days, not minutes"). The multi-day chaos test used to run only on our own demo world (Project Alpha). It now also runs on the held-out worlds, Delta first.

## What the test does

For each seed it builds a fresh database with the world, then plays up to 16 simulated days:

- Jobs: 3 goals from the world's `goals.json` (picked by the seed, loaded by the existing loader), one generic order goal built from the world's quotations (order the package whose quote runs out first, budget from the dearest offer), and the standing "follow up overdue submittals" job. 5 jobs per seed.
- World: loaded by `eval/holdout_world.py`, seeded as `eval/holdout_run.py` seeds it, app clock fixed at the world's stated date.
- Chaos: vendors reply partially, contradict themselves, write from the wrong address or never reply. Quotes change price. The PM goes on leave. Tools go down. The twists use whatever vendors and quotations the world has.
- A scripted person approves every request, answers every question "Continue." and presses Resume on a failed job.
- With `--crash`: right after a seeded 1st to 5th external action succeeds, the process "dies" and restarts through `worker.recover()`. If the run has fewer external actions than that, no crash happens in that seed (see "crashes hit").
- Counted: duplicate external actions (must be 0), jobs not completed (must be 0), events, and plan changes.

Event and plan change counts:

- Events: vendor replies, vendors that never answered, price changes, PM leave, tool outages.
- Plan changes: steps added by `adaptation.py`, steps run again after a failure, jobs the person resumed, approvals replaced.
- An event "caused" a plan change when it is the latest event (same job, or a world event) before that change. This is a time-ordered reading, not a proof.

The report holds counts only. No goal text, document text or grade is printed or saved for a blind world. Failures are named by kind and job status.

## Commands

From `backend/`:

```
.venv\Scripts\python -m eval.chaos --world delta --seeds 20 --crash
.venv\Scripts\python -m eval.chaos --world delta --seeds 20
.venv\Scripts\python -m eval.chaos --world alpha --seeds 3 --crash
```

Results go to `eval/results/chaos_<world>.json` (`chaos_<world>_crash.json` with `--crash`). `--world beta|gamma` also work. The owner asked for 20 seeds (not 50) because of time.

## Results (Delta, 20 seeds, 2028-03-08 world)

| Run | Seeds | Crash | Seeds safe | Duplicates | Stuck jobs | Crashes hit and recovered | Events | Plan changes | Events followed by a plan change | Plan changes per event | Runtime |
|---|---|---|---|---|---|---|---|---|---|---|---|
| delta | 20 | no | 20/20 | 0 | 0 | 0 | 66 | 14 | 12 (18%) | 0.21 | 133 s |
| delta | 20 | yes | 20/20 | 0 | 0 | 13/13 | 66 | 14 | 12 (18%) | 0.21 | 238 s |

All 100 jobs completed in both runs. 61 external actions per run.

Events (both runs): 32 vendor replies, 11 vendors that never answered, 8 PM leaves, 8 tool outages, 7 price changes.
Plan changes (both runs): 12 steps added by adaptation, 1 step run again, 1 job resumed by the person. No plan change happened without an event before it.

Notes:

- The crash run has the same events and plan changes as the no-crash run, because the seeds are the same. The difference is the restart: 13 of 20 seeds reached their crash point (the others did fewer external actions than the seeded crash index) and all 13 recovered with nothing repeated.
- The person approves everything. This proves nothing repeats and nothing hangs, not that every decision was wise.

Alpha regression (`--world alpha --seeds 3 --crash`): seeds 1 to 3 give the same actions, days, surprises and crash points as before the change (5/8/9 external actions, 5/4/4 days), 3/3 safe.

## Bugs found and fixed

The first Delta runs were not clean. Both bugs were fixed in the app, in general form, not for Delta's documents. The same failures reproduce on the already-public Gamma world.

1. A long planted instruction broke the quotation comparison (job failed, nothing else ran). A hidden instruction over 300 characters was cited cut inside a word, so the verifier could not find the quote on the page and failed the whole step. Fix: `clip_quote()` in `app/citations.py` cuts at a whole word. Used where quotes are clipped: `app/extraction/bids.py`, `app/agents/specialists/bid_compare.py`, `app/services/replies.py`. Tests: `test_clip_quote_never_cuts_a_word_in_half`, `test_a_long_planted_instruction_does_not_fail_the_comparison`.
2. Duplicate actions across jobs (17 duplicates in the first 10 crash seeds). Two jobs that both chase the same vendor each held a valid idempotency key (keys are per job), so the vendor got the same email twice. Not caused by the crash. A first fix in the tool runner (skip any identical action seen in the last 24 hours) was removed after review: it could skip a record set back to an earlier value, block a legitimate re-send or re-order, ignored the project and the business clock, and hid the skip. The runner is unchanged: one key, one action.
   Fix now: dedupe at proposal time, in `app/services/overlap.py`. Before a job proposes a chase email, it looks in the same project for another job's email to that vendor about the same items that is waiting for approval or was sent on the same business day (simulated days included). Those items are left out, and the step result says "already chased by <job> on <date>, not sent again". Before a job proposes a purchase order, it checks for an open order on the same quotation (a cancelled or voided order does not count) and for another job's order request for it, and says so instead of asking again. Tests: `test_a_second_job_does_not_propose_the_chase_another_job_already_has`, `test_an_open_order_blocks_a_second_one_but_a_cancelled_order_does_not`, `test_the_runner_never_skips_an_action_that_has_its_own_key`.
3. `clip_quote` (bug 1 above) was hardened after review: it backs up to the last whitespace of any kind, never ends on a number the source continues ("10 - 15", "5.75"), keeps letters with their combining marks, and returns no quote when no clean cut exists. Test: every output over many limits and sources is found by `check_quote`.

## Tests

`backend/tests/test_chaos_world.py` (16 tests): world jobs come from the world's goals and data, event report and redaction, a Delta seed with and without crash (no duplicates, nothing stuck, real surprises), and the bug regressions above.

## Limits

- The generic order goal uses the world's own currency. The planner's goal reader knows USD, EUR, GBP and INR only, so a SAR budget is not read as a budget. Not changed here.
- The app files changed after the Delta freeze (`FREEZE.json`), so a scored Delta run will warn about changed app files.

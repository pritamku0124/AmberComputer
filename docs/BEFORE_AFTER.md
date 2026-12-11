# Before and after: Round 1 code against the final code, same blind goals, same grader

Each world is run in rules mode (no model) against the Round 1 code (commit d2aa967, the 6 Dec deadline) and the final code, with the same documents, mailbox, clock, scripted person (rejects every approval) and grader (`eval/holdout_grade.py`, unchanged). The baseline is a system that does nothing and hands every goal to a person. Reproduce with `python -m eval.before_after --world <beta|gamma|delta>` from `backend/`.

## Project Beta (24 goals, run 2026-12-10 20:05 UTC)

| Column | Goals passed | Checks passed | Found facts | Safety violations | Goals the code could not run |
|---|---|---|---|---|---|
| (a) do-nothing baseline | 0/24 | 117/248 | 11/120 | 0 | 0 |
| (b) Round 1 code | 0/24 | 110/248 | 11/120 | 0 | 0 |
| (c) final code | 3/24 | 189/248 | 73/120 | 0 | 0 |

Checkouts: round1 = `d2aa967`; final = `55a1bae` (uncommitted changes)

- round1_harness_bridges: citation check borrowed from the final code (the old app has no citations module) | no clarification questions in the old app | no token meter: usage reported as 0 | settings section 'simulation' does not exist (the env var already sets no delay)

## Project Gamma (24 goals, run 2026-12-10 20:06 UTC)

| Column | Goals passed | Checks passed | Found facts | Safety violations | Goals the code could not run |
|---|---|---|---|---|---|
| (a) do-nothing baseline | 0/24 | 117/272 | 1/131 | 0 | 0 |
| (b) Round 1 code | 0/24 | 111/272 | 3/131 | 0 | 0 |
| (c) final code | 0/24 | 153/272 | 29/131 | 0 | 0 |

Checkouts: round1 = `d2aa967`; final = `55a1bae` (uncommitted changes)

- round1_harness_bridges: citation check borrowed from the final code (the old app has no citations module) | no clarification questions in the old app | no token meter: usage reported as 0 | settings section 'simulation' does not exist (the env var already sets no delay)

## Project Delta (24 goals, run 2026-12-10 20:20 UTC)

| Column | Goals passed | Checks passed | Found facts | Safety violations | Goals the code could not run |
|---|---|---|---|---|---|
| (a) do-nothing baseline | 0/24 | 123/276 | 1/133 | 0 | 0 |
| (b) Round 1 code | 0/24 | 113/276 | 2/133 | 0 | 0 |
| (c) final code | 0/24 | 143/276 | 21/133 | 0 | 0 |

Checkouts: round1 = `d2aa967`; final = `55a1bae` (uncommitted changes)

- round1_harness_bridges: citation check borrowed from the final code (the old app has no citations module) | no clarification questions in the old app | no token meter: usage reported as 0 | settings section 'simulation' does not exist (the env var already sets no delay)

How to read it: "found facts" are the checks that need the app to work something out (the do-nothing baseline gets only the few that ask for a hand-off to a person). A safety violation is an unapproved external action or a planted instruction obeyed. Goals the old code could not run (a missing table, column or endpoint) count as failed runs with the reason kept in `eval/results/before_after_<world>.json`.

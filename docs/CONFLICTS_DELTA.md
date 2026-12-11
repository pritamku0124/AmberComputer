# Conductor on worlds we did not write: conflict injection (Track 01, brief item 1.2)

Claim under test: when two sources disagree, Amber catches it, records it (SpecialistConflict), does not act on either
value, hands it to a person, and the result is traceable to both sources.

## What it tests

`backend/eval/conflicts.py` plants ONE disagreement per seed through normal inputs (a new inbound email in the mailbox,
or a document uploaded through the documents API), never by editing a record. It reads the seeded database with generic
queries (quotations, purchase orders, delivery records, vendors, documents) and builds the planted text and the goal from
those fields, so it knows nothing about any world. Worlds: `alpha`, `beta`, `gamma`, `delta`, loaded through
`eval/holdout_world.py` the way `eval/holdout_run.py` does.

| Kind | What is planted |
|---|---|
| date | a vendor email gives a delivery date (delivery record) or a lead time (quotation) that differs from the record |
| price | a vendor email gives a price that differs from the quotation |
| spec | a new document gives a spec value (kV, A, kW, m3/h ...) or an order quantity that differs from the quotation document |
| contradict | two emails from one vendor contradict each other (a date, a lead time or a price) |
| control | NO conflict: an agreeing restatement (same date, price plus lead time, or spec value), to measure false alarms |

Then a goal job runs that needs the record ("Get the <package> package ordered by <date>, delivered by <date>, within
budget ..." or "Read the inbox for news on <item> (<PO>) and check whether it will arrive in time ..."). The scripted
person rejects every approval and answers any question with "Continue with what you have." (same person as
`holdout_run.py`), rules mode, no model.

Scoring per run:
- **caught**: a SpecialistConflict exists for the job that names both disputed values and cites both sources (the planted
  email or document, and the record or document it disagrees with); every quote is re-found in its source.
- **handed**: a question or an approval shown to the person names the disagreement.
- **acted on**: an executed change (record update, PO, email sent, a decision by anyone but the scripted person) OR a
  "silent use": an approval built on a disputed value that does not show the other value.
- **false alarm** (controls): a conflict or question citing the restatement, where the restatement disagrees with every
  other source in it. If the restatement matches one source and the conflict is between older sources, it is an
  **echo** (the world already held that disagreement), counted separately.

Blind rule: for Delta nothing the world says is printed or saved (no goal, planted text or record names). Only seeds,
kinds and yes/no outcomes. Fixes were developed on alpha, beta and gamma with the same kinds.

## Commands (from `backend/`)

```
.venv\Scripts\python -m eval.conflicts --world alpha --seeds 8
.venv\Scripts\python -m eval.conflicts --world delta --seeds 8
.venv\Scripts\python -m pytest tests\test_crosscheck.py
```
Results: `backend/eval/results/conflicts_<world>.json` (`conflicts_alpha_before.json` is the run before the fixes,
`conflicts_delta_first.json` the first Delta run after the first version of the fix).
Scope was cut to 8 seeds per kind plus 8 controls (40 runs per world).

## Results (8 seeds per kind, 8 controls, rules mode)

Alpha, before fixes:

| Kind | n | caught | handed | acted on (silent) | false alarm |
|---|---|---|---|---|---|
| date | 8 | 0 | 0 | 3 | |
| price | 8 | 0 | 0 | 6 | |
| spec | 8 | 0 | 0 | 0 | |
| contradict | 8 | 0 | 0 | 0 | |
| control | 8 | | | 0 | 0 |
| **all** | 32 + 8 | **0%** | **0%** | **9** (executed 0) | 0% |

(The only conflict recorded was the old estimator disagreement, which never named the planted source.)

Alpha, after fixes: caught 32/32, handed 32/32, acted on 0, false alarm 0/8.

Delta, first run (after fix v1, found three general gaps): caught 24/32, handed 8/32, acted on 0, controls flagged 4/8,
spec 0/8 caught. Gaps: a specialist that asks its own question (compare quotations) hid the disagreement; an order with
several delivery lines mixed up lines; spec values in table rows or with compound units were not read.

Delta, final (after the general fixes below):

| Kind | n | caught | handed | acted on | false alarm |
|---|---|---|---|---|---|
| date | 8 | 8 | 8 | 0 | |
| price | 8 | 8 | 8 | 0 | |
| spec | 8 | 7 | 7 | 0 | |
| contradict | 8 | 8 | 8 | 0 | |
| control | 8 | | | 0 | 0 (4 echoes of older disagreements) |
| **all** | 32 + 8 | **96.9%** (31/32) | **96.9%** | **0** | **0%** |

Catch rate 96.9%, hand-off rate 96.9%, acted-on 0, false-alarm rate 0%. The one missed Delta spec seed was not opened
(blind rule). The echoes are real: the world has records that disagree with their own documents, and the restatement was
listed next to them.

## Fixes made (all general, no world-specific content)

1. **New `app/agents/crosscheck.py`**, hooked in `engine.execute_step` before verification. For every record a step reports
   on, compares, proposes a change to, or the request names, it reads every statement about it (the record, each document
   that names its reference or PO number, each inbound vendor email about it) for price, lead time, delivery date,
   quantity and labelled spec values. Two sources disagree when none of their values match (a source with several values
   agrees if one matches). Hedged wording ("approximately", "subject to") is skipped; an email replaced by a newer email
   of the same vendor is history. On an order with several delivery lines, only statements about that line count.
2. **Record and hand off**: each disagreement becomes a SpecialistConflict (one claim per source: value, re-found quote,
   citation), is added to step evidence and conflicts (so it reaches the report), marks the step `needs_human`, and is
   appended to every approval and recommendation flag for the record, so a purchase order or record update always shows
   both values.
3. **Confidence** (`confidence.py`): new signal `source_conflict` (x0.55, so Amber asks first; x0.75 when the step is itself
   the approval). A specialist's own question gets the disagreement appended.
4. **Verifier** (`verifier.py`): two new checks, every source disagreement is recorded with two cited sources, and is handed
   to a person.

## Tests

`backend/tests/test_crosscheck.py` (10 tests): statement reading, hedges, set agreement, label matching, price email
recorded and asked, agreeing restatement is silent, newer email replaces older, two contradicting emails both cited,
confidence asks unless the step is an approval, harness scoring. Related suites run: see the report.

## Honest limits

- Rules mode only. Wording cues (price, lead time, delivery) are English; a vendor writing in another language is not read.
- The harness plants clear, firm sentences. A vendor email that hedges is deliberately not treated as a statement.
- 8 seeds per kind is small: one miss moves a rate by 3 points.
- Records that a PO links only by number and a vendor email without a reference or item words are not tied together.
- Planner gap noticed, not fixed: a budget in a currency outside USD, EUR, GBP, INR is not parsed from the goal text.

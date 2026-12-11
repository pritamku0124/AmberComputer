# Model reader (phase 3): the model reads, code verifies

A model reads a bid or a vendor email and proposes values. Code decides what to believe. The rules reader stays
as the second reader. Rules mode is the default; the model is never needed.

## What the model returns, and what code checks

Bids (`app/ai/reader.py`, `read_bid_values`): total price, lead time, validity (days or date), bid date, warranty,
retention, advance payment. Each value comes as `{field, value, unit, page, quote}`. A value is used only if all hold:

1. the quote is found, as whole tokens, on the cited page (`app/citations.check_quote`);
2. the value is literally in its own quote (`value_in_quote`; a date must be written in its quote);
3. a currency written in the quote matches the claim; a price whose quote shows no currency keeps the number and
   never the currency (a price only the model read, with no currency in its quote, is not used);
4. the quote is not an instruction to an AI.

Anything else is dropped and listed in the step result ("AI reading not used: ..."). The model never converts units:
"3 months" stays months and code converts.

Inbox (`second_read_inbox`) and vendor replies (`read_reply_two_readers`): the model gives dates with quotes, code checks
the quote is in the email and holds the date. Suspicious and unrelated emails are never sent to the model.

## Two readers

| Case | Result |
|---|---|
| both read the field, values match | used, `read_by: both` |
| both read it, values differ | **disputed**: not decided in code, a conflict is reported, the step needs a person (existing clarification path); a disputed price is also marked unclear so it cannot be recommended |
| only the model has a verified value (bids) | used, `read_by: model` |
| only the rules have a value | used, `read_by: rules` |
| email: model finds a date the rules call vague | shown (`model_dates`), never applied |
| email: firm date, model verifies a different date | email demoted to "vague or conditional", no record update proposed, a person confirms |
| model fails (no key, no recorded answer, spend cap, bad JSON) | rules reading stands, reason recorded |

## Run it

From `backend/` (Windows):

```
# key in backend/.env (ANTHROPIC_API_KEY, gitignored); READER_MODE=model switches it on in the app
.\.venv\Scripts\python -m eval.holdout_run --world beta --mode model --goals B06,B08,B13 --out %TEMP%\beta_model.json
# no key: replay recorded answers from eval/llm_cache
set LLM_REPLAY_ONLY=true
.\.venv\Scripts\python -m eval.holdout_run --world beta --mode model --goals B06,B08,B13 --out %TEMP%\beta_model.json
```

`--mode rules` is unchanged and the default. `--mode model` is rules plus the model reader (the planner stays rules).
Settings: `READER_MODE` (rules|model), `READER_PROVIDER` (default anthropic), `READER_MODEL` (default claude-sonnet-5-5),
`LLM_SPEND_CAP_USD` (the harness defaults it to 5), `LLM_REPLAY_ONLY`, `LLM_CACHE_DIR`.

## Cache and cost

Every answer is cached by a hash of the whole request in `eval/llm_cache/` (harness) or `data/llm_cache/` (app), so a
re-run costs 0 and replay-only needs no key. Cost per job: the compare-quotations and inbox steps add a line to the
report ("Model reader (...): N model call(s), M answered from the recorded cache, tokens, cost USD x") and a
`reader` block in the step data; the holdout run prints cost, calls and cache hits per goal and in total.
Prices are in `eval/prices.json`: Anthropic list prices per million tokens, Sonnet 5.5 USD 2 in / 10 out, Haiku 5.5 USD 0.10 in / 0.50 out (checked 11 Dec 2026).

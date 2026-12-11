"""Accuracy package B, honesty of the confidence: unknowns and assumptions are reported as what they are.

  * every unknown requirement check of a bid is listed in missing_information (none is left out to keep the
    score up), and assumptions are listed one by one, not merged;
  * the confidence follows from them with the SAME formula and the SAME 0.6 threshold: when it falls under the
    threshold Amber asks a person, names what is missing for which bid, and keeps the comparison it has found;
  * the need date: the lead-time check and the comparison use the same date, from the specification, a schedule
    or your instruction; when sources differ both are shown and the earlier one is used.
"""
from datetime import date
from types import SimpleNamespace

import accb_docs as D
from conftest import answer_questions, job, start_job
from test_accB_bids import INSTRUCTION, _package, _row, _step
from app.agents.confidence import assess
from app.agents.conductor import _need_by, _need_dates
from app.agents.types import SpecialistResult

ORDER = date(2027, 3, 15)


# ---------------------------------------------------------------- unknowns and assumptions are not shaped
def test_every_unknown_check_is_listed_as_missing_information(client):
    _package(client)
    j = start_job(client, INSTRUCTION)
    cmp = _step(j, "compare_quotations")
    missing = cmp["result"]["missing_information"]
    rows = cmp["result"]["data"]["comparison"]
    total_unknown = 0
    for row in rows:
        who = f"{row['vendor']} ({row['reference']})"
        for c in row["checks"]:
            if c["result"] == "unknown":
                total_unknown += 1
                assert any(m.startswith(who) and (c["requirement"] in m or c["reason"] in m) for m in missing), \
                    (who, c["requirement"], missing)
    assert total_unknown >= 5 and len(missing) >= total_unknown
    # the delivery-terms unknown of an ex-works bid is no longer left out
    assert any("Hydrodyne" in m and "Delivery terms" in m and "EXW" in m for m in missing)


def test_assumptions_are_separate_and_not_merged(client):
    _package(client)
    j = start_job(client, INSTRUCTION)
    ass = _step(j, "compare_quotations")["result"]["assumptions"]
    topics = {"need": "Needed on site", "arrival": "Arrival is counted", "transport": "Transport of 28 days",
              "gpm": "'gpm'", "hp": "mechanical horsepower", "unstated": "not stated in a quotation",
              "read": "Offered values were read"}
    for key, needle in topics.items():
        hits = [a for a in ass if needle in a]
        assert len(hits) == 1, (key, ass)
    for a in ass:  # no single entry carries two of the topics
        assert sum(needle in a for needle in topics.values()) == 1, a
    assert len(ass) == len(set(ass))


def test_confidence_follows_from_the_reported_unknowns_with_the_unchanged_formula(client):
    _package(client)
    j = start_job(client, INSTRUCTION)
    step = _step(j, "compare_quotations")
    res = step["result"]
    again = assess(SpecialistResult(status=res["status"], summary=res["summary"], findings=res["findings"],
                                    evidence=res["evidence"], conflicts=res["conflicts"],
                                    assumptions=res["assumptions"], missing_information=res["missing_information"],
                                    data=res["data"]), res.get("verification"))
    assert abs(again["score"] - res["confidence"]) < 1e-9
    reasons = {r["signal"]: r for r in res["confidence_reasons"]}
    assert f"{len(res['missing_information'])} piece(s)" in reasons["missing"]["detail"]
    from app.services.settings import get_section
    from app.database import SessionLocal

    with SessionLocal() as db:
        assert get_section(db, "execution")["confidence_threshold"] == 0.6


# ---------------------------------------------------------------- low confidence: ask, specifically, keep the work
def test_a_comparison_full_of_unknowns_asks_a_person_names_the_gaps_and_keeps_its_work(client):
    _package(client)
    j = start_job(client, INSTRUCTION)
    assert j["status"] == "waiting_input"
    cmp = _step(j, "compare_quotations")
    assert cmp["status"] == "waiting_input" and cmp["result"]["confidence"] < 0.6
    # the comparison found so far is still there, every bid with its checks, and the ranked summary
    data = cmp["result"]["data"]
    assert {c["reference"] for c in data["comparison"]} == {"HD-5521", "NW-2027-118", "DF-0099", "Q-7001"}
    assert any(f["label"].startswith("Ranked for your decision") for f in cmp["result"]["findings"])
    assert _step(j, "purchase_recommendation")["status"] == "upcoming"
    qs = [q for q in client.get("/api/clarifications?status=pending").json() if q["job_id"] == j["id"]]
    assert len(qs) == 1
    q = qs[0]
    assert q["threshold"] == 0.6 and q["confidence"] < 0.6
    # the question says WHICH bid lacks WHAT
    assert "Hydrodyne Pumps LLC (HD-5521)" in q["question"] and "Delivery terms" in q["question"]
    assert "Nordwerk Pumpen GmbH (NW-2027-118)" in q["question"] and "Retention" in q["question"]
    assert "Orion Hydraulics Inc (Q-7001)" in q["question"] and "Warranty not stated" in q["question"]
    assert "kept and shown" in q["question"]
    # a person says go on: the same work continues to the recommendation, nothing is redone differently
    j2 = answer_questions(client, j["id"])
    assert j2["status"] == "completed"
    assert _step(j2, "purchase_recommendation")["status"] == "completed"
    assert _step(j2, "compare_quotations")["result"]["data"]["comparison"] == data["comparison"]


def test_a_clear_package_does_not_ask(client):
    _package(client, D.spec(dap=False, retention=False), bids="ABCD")
    j = start_job(client, INSTRUCTION)
    assert j["status"] == "completed"
    assert _step(j, "compare_quotations")["result"]["confidence"] >= 0.6


# ---------------------------------------------------------------- the need date
def _ctx(params=None, requirements=None, need_dates=None):
    review = {"need_dates": need_dates} if need_dates is not None else {}
    prior = {"compare_quotations": {"bid_review": review, "requirements": requirements or []}}
    return SimpleNamespace(params=params or {}, prior=prior), (requirements or [])


SPEC_DATE = {"date": "2027-08-15", "kind": "specification", "quote": "Equipment is required on site by 15.08.2027.",
             "page": 1}
SPEC_REQ = {"key": "commercial:need_date", "dimension": "commercial", "operator": "<=", "value": "2027-08-15",
            "quote": SPEC_DATE["quote"], "page": 1}
REL_REQ = {"key": "time:1", "dimension": "time", "operator": "<=", "base": 98 * 1.0, "quote": "Delivery within 14 weeks "
           "after purchase order", "page": 2}


def test_an_absolute_need_date_in_the_specification_is_used():
    ctx, reqs = _ctx(need_dates=[SPEC_DATE], requirements=[SPEC_REQ])
    need, source = _need_by(ctx, reqs, ORDER)
    assert need == date(2027, 8, 15) and "the specification (p.1" in source and "15.08.2027" in source


def test_an_older_comparison_result_without_need_dates_still_gives_the_spec_date():
    ctx, reqs = _ctx(requirements=[SPEC_REQ])
    assert _need_by(ctx, reqs, ORDER)[0] == date(2027, 8, 15)


def test_the_instruction_alone_and_relative_alone_still_work():
    ctx, reqs = _ctx(params={"need_by": "2027-07-01"})
    assert _need_by(ctx, reqs, ORDER) == (date(2027, 7, 1), "your instruction")
    ctx, reqs = _ctx(requirements=[REL_REQ])
    need, source = _need_by(ctx, reqs, ORDER)
    assert need == date(2027, 6, 21) and source.startswith("the specification (p.2")
    ctx, reqs = _ctx()
    assert _need_by(ctx, reqs, ORDER) == (None, "")


def test_different_need_dates_show_both_and_use_the_earlier():
    ctx, reqs = _ctx(params={"need_by": "2027-07-01"}, need_dates=[SPEC_DATE])
    need, source = _need_by(ctx, reqs, ORDER)
    assert need == date(2027, 7, 1)
    assert "2027-07-01 (your instruction)" in source and "2027-08-15 (the specification (p.1" in source
    ctx, reqs = _ctx(params={"need_by": "2027-09-30"}, need_dates=[SPEC_DATE])  # the instruction is the later one
    assert _need_by(ctx, reqs, ORDER)[0] == date(2027, 8, 15)
    assert len({c["date"] for c in _need_dates(ctx, reqs, ORDER)}) == 2


def test_the_same_date_from_two_sources_is_not_a_disagreement():
    ctx, reqs = _ctx(params={"need_by": "2027-08-15"}, need_dates=[SPEC_DATE])
    need, source = _need_by(ctx, reqs, ORDER)
    assert need == date(2027, 8, 15) and not source.startswith("the earlier of")


def test_the_lead_time_check_and_the_comparison_use_the_same_need_date(client):
    _package(client, D.spec(dap=False, retention=False), bids="AC")
    j = start_job(client, "Get the booster pump package ordered by 2027-03-15 within budget USD 150,000. "
                          "We would order on 15 March 2027.")
    cmp, lead = _step(j, "compare_quotations"), _step(j, "check_lead_times")
    assert cmp["result"]["data"]["bid_review"]["need_by"] == "2027-08-15"
    assert lead["result"]["data"]["need_by"] == "2027-08-15"  # before: no date, "No delivery need-by date"
    assert not any("No delivery need-by date" in m for m in lead["result"]["missing_information"])
    assert any("the specification (p.1" in a and "2027-08-15" in a for a in lead["result"]["assumptions"])
    assert lead["result"]["conflicts"] == [] or all("different need dates" not in c for c in lead["result"]["conflicts"])


def test_an_earlier_date_in_the_instruction_wins_and_both_are_shown_in_both_steps(client):
    _package(client, D.spec(dap=False, retention=False), bids="AC")
    j = start_job(client, "Get the booster pump package ordered by 2027-03-15 within budget USD 150,000, "
                          "delivered by 2027-07-01. We would order on 15 March 2027.")
    while j["status"] == "waiting_input":
        j = answer_questions(client, j["id"])
    for skill in ("compare_quotations", "check_lead_times"):
        r = _step(j, skill)["result"]
        clash = [c for c in r["conflicts"] if "different need dates" in c]
        assert len(clash) == 1 and "2027-07-01 from your instruction" in clash[0] and "2027-08-15 from the spec" in clash[0]
    assert _step(j, "compare_quotations")["result"]["data"]["bid_review"]["need_by"] == "2027-07-01"
    assert _step(j, "check_lead_times")["result"]["data"]["need_by"] == "2027-07-01"
    # the date check of the comparison used the earlier date too
    a = _row(j, "HD-5521")
    assert a["review"]["timing"]["need_by"] == "2027-07-01"

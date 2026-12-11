"""W3 - claim-level check: every date, id, amount and measured number in a report line must be in its evidence.

Part 1 tests the checker on its own (formats, units, typos, structured data). Part 2 runs the three demo jobs and
corrupts a finished job's recorded result to prove the REPORT drops the bad line, says why, and lowers confidence.
No model and no key is used.
"""
from types import SimpleNamespace

import pytest

from conftest import approve_all, job, start_job, start_job_answered

from app.agents import claims
from app.agents.claims import extract, filter_text, support_from, unsupported


def bad(line: str, *evidence) -> list[str]:
    return [i.reason for i in unsupported(line, support_from(*evidence))]


def ok(line: str, *evidence) -> bool:
    return not bad(line, *evidence)


# ---------------------------------------------------------------- dates
@pytest.mark.parametrize("written", ["2026-12-14", "14 Dec 2026", "14 December 2026", "14th December 2026",
                                     "Dec 14, 2026", "December 14 2026", "14/12/2026", "14.12.2026", "14-12-2026"])
def test_a_date_written_differently_is_the_same_date(written):
    assert ok("Planned delivery is 14 December 2026.", f"Planned {written} for the AHU units")
    assert ok("Delivery 2026-12-14.", f"required by {written}")


def test_a_different_date_is_not_supported():
    reasons = bad("Planned delivery is 15 December 2026.", "Planned 2026-12-14")
    assert len(reasons) == 1 and "15 December 2026" in reasons[0] and "2026-12-15" in reasons[0]
    assert bad("Delivery 2026-12-14.", "Planned 2026-12-04"), "one digit off"
    assert bad("Delivery 14 December 2027.", "Planned 14 December 2026"), "same day, other year"


def test_an_impossible_date_is_never_supported():
    assert bad("Due 2026-02-30.", "Due 2026-02-28")
    assert bad("Due 31/04/2026.", "Due 2026-04-30")


def test_numeric_dates_that_could_be_day_or_month_first_match_either_reading():
    assert ok("Due 2026-04-03.", "Due 03/04/2026")
    assert ok("Due 2026-03-04.", "Due 03/04/2026")
    assert bad("Due 2026-05-03.", "Due 03/04/2026")


def test_a_date_without_a_year_matches_the_same_day_and_month():
    assert ok("The vendor will submit by 12 December.", "Submittal due 2026-12-12")
    assert bad("The vendor will submit by 13 December.", "Submittal due 2026-12-12")
    assert ok("The vendor replied on 2026-12-12.", "will submit by 12 December")  # a year-less source
    assert ok("Expected in January 2027.", "revised 2027-01-20")
    assert bad("Expected in February 2027.", "revised 2027-01-20")


def test_the_word_may_is_not_a_date_but_May_5_is():
    assert extract("Vendors may 5 times delay.") == []
    assert [t.keys for t in extract("Due May 5, 2027.")] == [("2027-05-05",)]


# ---------------------------------------------------------------- ids
def test_ids_ignore_case_and_punctuation_but_not_a_typo():
    assert ok("Chase PO-1006 today.", "Purchase order po_1006 is open")
    assert ok("Chase PO-1006 today.", "PO1006 is open")
    assert ok("Quote VQ-2291 expires soon.", "Voltline_Quote_VQ-2291.pdf")
    reasons = bad("Chase PO-1060 today.", "Purchase order PO-1006 is open")
    assert len(reasons) == 1 and "PO-1060" in reasons[0]
    assert bad("Activity A1400 slips.", "A1040 AHU installation")
    assert ok("Activity A1040 slips.", {"activity_code": "A1040"})


def test_ids_inside_words_and_prose_are_not_ids():
    assert extract("The e-12 mark and a x-ray at IP54 or Form 4b.") == []


# ---------------------------------------------------------------- money
def test_money_matches_across_symbols_separators_and_multipliers():
    quote = "Price USD 398,500"
    for line in ("USD 398,500", "$398,500", "US$ 398500", "398,500 USD", "USD 398.5k", "$0.3985 million"):
        assert ok(f"The price is {line}.", quote), line


def test_money_with_another_currency_or_amount_is_not_supported():
    assert bad("The price is EUR 398,500.", "Price USD 398,500")[0].count("USD") == 1
    assert bad("The price is USD 398,050.", "Price USD 398,500")
    assert bad("The price is USD 39,850.", "Price USD 398,500")
    assert ok("Budget is Rs 3,98,500.", "Budget INR 398500")
    assert ok("Budget is 4 lakh INR.", "Budget INR 400000")


# ---------------------------------------------------------------- numbers with units
def test_same_number_with_a_different_unit_is_not_supported():
    quote = "Main busbar 4000 A minimum"
    assert ok("Busbar rated at least 4000 A.", quote)
    assert ok("Busbar rated at least 4000A.", quote), "no space"
    assert ok("Busbar rated at least 4 kA.", quote), "prefix: 4 kA is 4000 A"
    reasons = bad("Busbar rated at least 4000 V.", quote)
    assert len(reasons) == 1 and "different unit" in reasons[0]
    assert bad("Busbar rated at least 3200 A.", quote)


def test_durations_convert_between_weeks_and_days_but_not_between_days_and_months():
    assert ok("Lead time 84 days.", "Lead time 12 weeks")
    assert ok("Lead time 12-week.", "Lead time 12 weeks")
    assert ok("Lead time 12 wks.", "Lead time 12 weeks")
    assert bad("Lead time 12 days.", "Lead time 12 weeks")
    assert bad("Lead time 12 months.", "Lead time 12 weeks")
    assert bad("Lead time 14 weeks.", "Lead time 12 weeks")
    assert ok("Warranty 2 years.", "Warranty 24 months")


def test_length_percent_and_short_circuit_units():
    assert bad("Cable 20 m long.", "Cable 20 mm long")
    assert ok("Cable 20 mm long.", "Cable 20 mm long")
    assert ok("Withstand 65 kA.", "Short-circuit withstand 65 kA for 1 s")
    assert ok("Withstand 1 s.", "65 kA/1 s")
    assert bad("Withstand 50 kA.", "65 kA/1 s")
    assert ok("Delivered 20% late.", "20 % late")
    assert bad("Delivered 25% late.", "20 % late")


def test_a_range_checks_both_ends():
    assert ok("Expect 4-6 weeks.", "lead time 4 weeks to 6 weeks")
    assert bad("Expect 4-8 weeks.", "lead time 4 weeks to 6 weeks")


def test_plain_counts_and_template_words_are_not_claims():
    assert extract("Compared 2 quotations against 11 requirements; 6 activities move.") == []
    assert ok("Amber has not changed the schedule. Options are for the project team to decide.")
    assert ok("")


def test_an_id_a_date_and_an_amount_in_one_line_are_each_checked():
    ev = "PO-1006 Voltline USD 398,500 due 2026-12-14"
    assert ok("PO-1006 is USD 398,500, due 14 Dec 2026.", ev)
    reasons = bad("PO-1006 is USD 398,000, due 15 Dec 2026.", ev)
    assert len(reasons) == 2


# ---------------------------------------------------------------- structured data
def test_structured_fields_with_a_unit_in_their_name_are_held_to_it():
    data = {"delayed": [{"item": "AHU", "slip_days": 18, "revised_date": "2027-01-01", "lead_time_weeks": 12}]}
    assert ok("AHU slips by 18 days (+18 d), now 2027-01-01.", data)
    assert bad("AHU slips by 18 weeks.", data)
    assert ok("Lead time 12 weeks, or 84 days.", data)
    assert bad("Lead time 12 days.", data)


def test_a_bare_number_in_data_never_supports_a_measured_quantity():
    """{"quantity": 6} cannot tell 6 m from 6 kg, so it does not back "6 m". A unit beside the number does."""
    assert bad("Supply 6 m of cable.", {"quantity": 6})
    assert ok("Supply 6 m of cable.", {"quantity": 6, "unit": "m"})
    assert bad("Supply 6 kg of cable.", {"quantity": 6, "unit": "m"})
    assert ok("Supply 6 m of cable.", {"required": 6, "unit": "M"})
    assert bad("Supply 7 m of cable.", {"quantity": 6, "unit": "m"})
    assert ok("The price is USD 398,500.", {"amount": 398500.0, "currency": "USD"}), "an amount may sit in a record"


def test_structured_text_and_dates_in_rows_are_read():
    from datetime import date

    row = {"valid_until": date(2027, 1, 9), "reference": "VQ-2291", "total_price": 398500.0, "currency": "USD"}
    assert ok("Quotation VQ-2291 expires on 2027-01-09 and costs USD 398,500.", row)
    assert bad("Quotation VQ-2291 expires on 2027-01-19.", row)


# ---------------------------------------------------------------- removing lines
def test_an_unsupported_sentence_is_removed_and_the_rest_kept():
    sup = support_from("Planned 2026-12-14", "PO-1002")
    text = "PO-1002 is late. It was due 2026-12-14. Vendor says it ships 2027-03-30."
    kept, issues = filter_text(text, sup)
    assert kept == "PO-1002 is late. It was due 2026-12-14."
    assert len(issues) == 1 and "2027-03-30" in issues[0].reason


def test_fully_supported_text_is_returned_byte_for_byte():
    sup = support_from("Planned 2026-12-14")
    text = "Due 14 Dec 2026.  Two spaces  stay."
    assert filter_text(text, sup) == (text, [])


# ---------------------------------------------------------------- the reporter on real jobs
def _run(client, key: str) -> dict:
    j = start_job_answered(client, key)
    if key == "submittals":
        approve_all(client, j["id"])
        client.post("/api/simulation/advance", json={"days": 3})
        client.post("/api/simulation/advance", json={"days": 3})
        approve_all(client, j["id"])
    j = job(client, j["id"])
    assert j["status"] == "completed", j["status"]
    return j


def _final(j: dict) -> dict:
    return next(s for s in j["steps"] if s["skill"] == "final_report")["result"]


@pytest.mark.parametrize("key", ["submittals", "switchgear", "schedule"])
def test_w3_the_demo_jobs_lose_no_correct_line(client, key):
    """A removed correct line is a false positive. The three demo jobs read real records, so none may be removed."""
    j = _run(client, key)
    data = _final(j)["data"]
    assert data["unverified_claims"] == [], data["unverified_claims"]
    assert data["claims_checked"] >= 10, "the checker really looked at lines with dates, ids, amounts or units"
    assert "## Not shown" not in j["final_report"]
    assert data["needs_human"] is False
    assert not any(c["signal"] in ("verification", "needs_human") for c in _final(j)["confidence_reasons"])


def test_w3_a_fabricated_date_id_and_amount_are_removed_from_the_report(client):
    from app.agents.reporter import build_final_report
    from app.agents.verifier import verify
    from app.agents.confidence import assess
    from app.database import SessionLocal
    from app.models import Job

    j = _run(client, "switchgear")
    with SessionLocal() as db:
        jb = db.get(Job, j["id"])
        rec = next(s for s in jb.steps if s.skill == "purchase_recommendation")
        rd = dict(rec.result_data)
        rd["findings"] = [
            *rd["findings"],
            {"label": "Delivery", "detail": "Voltline will deliver on 2027-03-30."},  # a date nobody gave
            {"label": "Order", "detail": "Raise PO-9999 for Voltline."},  # an id that does not exist
            {"label": "Saving", "detail": "Meridian would save USD 99,999."},  # an amount nobody quoted
            {"label": "Rating", "detail": "Voltline's busbar is 4000 V."},  # right number, wrong unit
            {"label": "Price", "detail": "Voltline price is USD 398,500."},  # a true line, must stay
        ]
        rec.result_data = rd
        result = build_final_report(db, jb)
        report = result.data["report_markdown"]
        db.rollback()  # the test never saves its tampering

        gone = result.data["unverified_claims"]
        assert len(gone) == 4 and result.data["needs_human"] is True
        for fake in ("2027-03-30", "PO-9999", "99,999", "busbar is 4000 V"):
            assert fake not in report.split("## Not shown")[0], fake
        assert "Voltline price is USD 398,500." in report, "a supported line is kept"
        assert "## Not shown: could not verify" in report
        section = report.split("## Not shown: could not verify")[1].split("## Evidence")[0]
        assert section.count("\n- ") == 4 and "not in the evidence" in section and "different unit" in section
        assert "could not verify" in result.summary or "not shown" in result.summary

        # the verifier turns it into a warning and the confidence mechanism passes the reason on
        ctx = SimpleNamespace(db=db, project_id=jb.project_id, params={}, prior={})
        verification = verify(ctx, "final_report", result)
        check = next(c for c in verification["checks"] if c["check"] == "Report claims are backed by their evidence")
        assert not check["passed"] and verification["status"] == "warning"
        trust = assess(result, verification)
        signals = {r["signal"]: r for r in trust["reasons"]}
        assert "verification" in signals and "could not be verified" in signals["verification"]["detail"]
        assert "needs_human" in signals and trust["score"] < 0.95


def test_w3_removed_lines_are_not_silently_lost_a_clean_report_has_no_not_shown_section(client):
    j = _run(client, "schedule")
    assert "## Not shown" not in j["final_report"]
    assert "Recommendations" in j["final_report"]


def test_w3_pure_template_lines_pass_without_being_counted(client):
    j = _run(client, "schedule")
    assert "Amber has not changed the schedule" in j["final_report"]
    checked = _final(j)["data"]["claims_checked"]
    assert 0 < checked < len(j["final_report"].splitlines())

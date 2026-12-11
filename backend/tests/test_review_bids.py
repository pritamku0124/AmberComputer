"""Regression tests for four confirmed code-review findings (units, ranking across currencies, unknown currency,
float basis). Offline: no model, no key.
"""
from types import SimpleNamespace

import pytest

OK = {"result": "pass", "key": "k", "requirement": "r", "reason": ""}


# ---------------------------------------------------------------- 1. pump head: metres of water <-> kPa / bar / ft
def _head(value, unit):
    return {"label": "Total head", "words": ["total", "head"], "kind": "quantity", "operator": ">=", "value": value,
            "unit": unit}


def test_head_in_metres_is_converted_to_kpa_the_right_way_round():
    from app.extraction.unit_convert import head_pair

    r, o, note = head_pair(_head(300.0, "kPa"), {"value": 30.0, "unit": "m"})
    assert r == 300.0 and o == pytest.approx(294.2, abs=0.01)  # 30 m x 9.80665 kPa/m, not 0.294 kPa
    assert "294.2 kPa" in note and "9.80665" in note


def test_a_compliant_pump_offered_in_metres_passes_a_kpa_requirement_and_a_short_one_fails():
    from app.extraction.compare import check

    req = _head(300.0, "kPa")
    assert check(req, {"value": 31.0, "unit": "m"})["result"] == "pass"  # 304 kPa
    assert check(req, {"value": 30.0, "unit": "m"})["result"] == "fail"  # 294 kPa
    assert check(_head(3.0, "bar"), {"value": 31.0, "unit": "m"})["result"] == "pass"  # 3.04 bar
    assert check(_head(3.0, "bar"), {"value": 30.0, "unit": "m"})["result"] == "fail"  # 2.94 bar


def test_both_sides_are_in_the_required_unit_and_the_text_names_that_unit():
    from app.extraction.unit_convert import conversion, head_pair

    r, o, note = head_pair(_head(3.0, "bar"), {"value": 100.0, "unit": "ft"})  # 30.48 m = 2.989 bar
    assert r == 3.0 and o == pytest.approx(2.989, abs=1e-3) and "2.99 bar" in note
    r, o, note = head_pair(_head(100.0, "ft"), {"value": 300.0, "unit": "kPa"})  # 30.59 m = 100.37 ft
    assert r == 100.0 and o == pytest.approx(100.37, abs=0.01) and "ft of head" in note
    conv = conversion(_head(300.0, "kPa"), {"value": 30.0, "unit": "m"})
    assert conv["unit"] == "kPa" and conv["converted"] == pytest.approx(294.2, abs=0.01)
    assert conv["text"].startswith("30 m of head = 294.2 kPa")


def test_a_pressure_that_is_not_a_head_is_still_not_linked_to_metres():
    from app.extraction.unit_convert import head_pair

    assert head_pair({**_head(300.0, "kPa"), "label": "Design pressure", "words": ["pressure"]},
                     {"value": 30.0, "unit": "m"}) is None


# ---------------------------------------------------------------- 2. ranking never mixes currencies on price
def _row(i, total, cur, in_budget=None, checks=None):
    return {"id": i, "vendor": i, "reference": i, "checks": checks or [OK],
            "review": {"normalised": {"compliant_total": total, "compliant_currency": cur,
                                      "in_budget_currency": in_budget},
                       "timing": {"verdict": "meets"}, "additions": [], "flags": []}}


def test_a_cheaper_looking_bid_in_another_currency_is_not_ranked_first_without_a_rate():
    from app.extraction.bid_review import rank_bids

    # EUR 90,000 is a smaller number than USD 100,000 but no document says what a euro is worth
    out = rank_bids([_row("eur", 90_000, "EUR"), _row("usd", 100_000, "USD", in_budget=100_000)],
                    target_currency="USD")
    assert [r["id"] for r in out["ranked"]] == ["usd", "eur"]
    eur = out["ranked"][1]
    assert eur["comparable"] is False and "no exchange rate to USD is stated" in eur["price_note"]
    assert out["ranked"][0]["comparable"] is True
    assert out["mixed_currency"] is True and "cannot be ranked on price" in out["price_note"]
    assert any("Price not comparable" in c for c in eur["conditions"])


def test_a_stated_rate_makes_the_bid_comparable_again():
    from app.extraction.bid_review import rank_bids

    out = rank_bids([_row("eur", 90_000, "EUR", in_budget=97_200), _row("usd", 100_000, "USD", in_budget=100_000)],
                    target_currency="USD")
    assert [r["id"] for r in out["ranked"]] == ["eur", "usd"] and out["mixed_currency"] is False
    assert all(r["comparable"] for r in out["ranked"])


def test_with_no_target_currency_mixed_bids_are_not_ranked_on_price_but_one_currency_is():
    from app.extraction.bid_review import rank_bids

    mixed = rank_bids([_row("a", 90_000, "EUR", in_budget=90_000), _row("b", 80_000, "GBP", in_budget=80_000)],
                      target_currency=None)
    assert not any(r["comparable"] for r in mixed["ranked"]) and mixed["price_note"]
    same = rank_bids([_row("a", 90_000, "EUR", in_budget=90_000), _row("b", 80_000, "EUR", in_budget=80_000)],
                     target_currency=None)
    assert [r["id"] for r in same["ranked"]] == ["b", "a"] and same["price_note"] is None


def _ctx(db, comparison, **params):
    return SimpleNamespace(db=db, job=SimpleNamespace(id="job_x", instruction=""), step=SimpleNamespace(id="s"),
                           params=params, prior={"compare_quotations": {"comparison": comparison, "requirements": [],
                                                                       "bid_review": {}}},
                           tools=None, project_id="prj_alpha")


def _bid(i, amount, cur, review=True):
    row = {"id": i, "vendor": f"V-{i}", "reference": f"Q-{i}", "amount": amount, "currency": cur,
           "lead_time_weeks": 8, "compliant": True, "fails": 0, "unknowns": 0, "checks": [OK], "terms": None,
           "vendor_id": f"ven_{i}", "document_id": None, "uploaded_bid": True, "review": None}
    if review:
        row["review"] = _row(i, amount, cur, in_budget=amount if cur == "USD" else None)["review"]
    return row


def test_the_recommendation_does_not_pick_across_currencies_on_price(client):
    from app.agents.specialists.procurement import ProcurementAgent
    from app.database import SessionLocal

    with SessionLocal() as db:
        res = ProcurementAgent().skill_purchase_recommendation(
            _ctx(db, [_bid("eur", 90_000, "EUR"), _bid("usd", 100_000, "USD")], budget=150_000, currency="USD"))
    assert res.data["recommended_quotation_id"] is None
    assert "different currencies" in res.summary and "cannot rank them on price" in res.summary
    assert not any("Lowest price" in c for c in res.conflicts)


def test_one_currency_still_gets_a_recommendation_on_the_lowest_price(client):
    from app.agents.specialists.procurement import ProcurementAgent
    from app.database import SessionLocal

    with SessionLocal() as db:
        res = ProcurementAgent().skill_purchase_recommendation(
            _ctx(db, [_bid("a", 120_000, "USD"), _bid("b", 100_000, "USD")], budget=150_000, currency="USD"))
    assert res.data["recommended_quotation_id"] == "b"


# ---------------------------------------------------------------- 3. an unknown currency is never turned into USD
def test_a_bid_with_no_stated_currency_keeps_none_in_the_comparison_row():
    from app.agents.specialists.bid_compare import _uploaded_row

    d = SimpleNamespace(id="doc1", title="Acme quote", filename="q.pdf", content_text="Quotation Q-1\nTotal 5,000\n")
    terms = {"vendor": None, "reference": None, "lead_time": None, "validity": None,
             "price": {"amount": 5000.0, "currency": None}}
    row = _uploaded_row(d, terms, "pumps")
    assert row["amount"] == 5000.0 and row["currency"] is None


def test_the_po_approval_keeps_an_unknown_currency_as_none_and_lists_it_as_missing(client):
    from app.agents.specialists.procurement import ProcurementAgent
    from app.database import SessionLocal

    best = {k: v for k, v in _bid("x", 5000.0, None, review=False).items() if k != "checks"}
    with SessionLocal() as db:
        ctx = _ctx(db, [], package="pumps")
        res = ProcurementAgent()._propose_po(ctx, {"budget": None, "flags": []}, best, "k1", "V-x (Q-x)")
    pc = res.data["approval_requests"][0]["proposed_changes"]
    assert pc["currency"] is None
    assert any("currency" in m for m in res.missing_information)
    assert "currency not stated" in res.summary


def test_a_known_currency_is_carried_into_the_po_unchanged(client):
    from app.agents.specialists.procurement import ProcurementAgent
    from app.database import SessionLocal

    best = {k: v for k, v in _bid("x", 5000.0, "EUR", review=False).items() if k != "checks"}
    with SessionLocal() as db:
        res = ProcurementAgent()._propose_po(_ctx(db, [], package="pumps"), {"budget": None, "flags": []}, best,
                                             "k1", "V-x (Q-x)")
    assert res.data["approval_requests"][0]["proposed_changes"]["currency"] == "EUR"
    assert res.missing_information == []


def test_the_recommendation_lists_a_missing_currency_and_does_not_check_it_against_the_budget(client):
    from app.agents.specialists.procurement import ProcurementAgent
    from app.database import SessionLocal

    with SessionLocal() as db:
        res = ProcurementAgent().skill_purchase_recommendation(
            _ctx(db, [_bid("n", 5000.0, None, review=False)], budget=10_000, currency="USD"))
    assert any("currency of the price is not stated" in m for m in res.missing_information)
    assert any("currency of the price is not stated" in f for f in res.data["flags"])
    assert "USD 5,000" not in res.summary  # never shown as dollars


# ---------------------------------------------------------------- 4. float basis is stated
def test_the_schedule_link_states_how_float_is_read_against_a_calendar_day_gap(client):
    from app import clock
    from app.database import SessionLocal
    from app.schedule_link import FLOAT_BASIS, analyse

    with SessionLocal() as db:
        out = analyse(db, "prj_alpha", clock.today(db))
        linked = any(r["links"] for r in out["items"])
        assert "assumptions" in out
        assert (FLOAT_BASIS in out["assumptions"]) == linked
        assert linked, "the demo project has late items tied to activities"
        assert "calendar days" in FLOAT_BASIS and "working" in FLOAT_BASIS


def test_the_float_assumption_reaches_the_specialist_result():
    from app.general_skills import link_result
    from app.schedule_link import FLOAT_BASIS

    item = {"kind": "submittal", "id": "sub_x", "ref": "S-1", "label": "Valves", "rank": 1, "headline": "late",
            "on_critical_path": False, "impact_days": 0, "links": [], "arrival_known": True, "waiting_on": None}
    assert FLOAT_BASIS in link_result({"items": [item], "limits": [], "assumptions": [FLOAT_BASIS]}).assumptions


def test_the_budget_invariant_does_not_assume_an_unknown_currency_is_usd():
    from app.agents.invariants import _recommendation

    data = {"budget": 100, "currency": "USD", "recommended": {"amount": 500, "currency": None}}
    assert _recommendation(data) == []
    data["recommended"]["currency"] = "USD"
    assert len(_recommendation(data)) == 1

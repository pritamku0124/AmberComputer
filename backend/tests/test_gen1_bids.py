"""General bid comparison and spec reading, on documents invented here (passenger lifts, ducted fans, a water plant,
solar inverters): nothing in the app knows these names or numbers. No test here needs an API key.

Groups: 1 bid pickup, 2 bid total, 3 tolerances and ranges, 4 no compliance without a bid, 5 requirement labels,
6 unit conversions, 7 number formats and currencies, 8 validity and need date.
"""
import io
from datetime import date

import pytest

import accb_docs as D
from conftest import answer_questions, job, start_job as _start_job

TODAY = date(2027, 3, 15)


def bid(text: str) -> dict:
    from app.extraction.bids import extract_bid

    return extract_bid(text, today=TODAY)


# ================================================================ 2. the bid total
def test_a_labelled_total_beats_a_unit_amount_in_the_same_bid():
    t = bid("[Page 1]\nAlpenlift AG\nAngebot Nr. AL-24-0771\nUnit price per lift: EUR 1.150,00\n"
            "Total price per unit: EUR 1.150,00\nGesamtsumme: EUR 268.000,00 DAP site\nDelivery: 20 weeks delivered")
    assert t["price"]["amount"] == 268000 and t["price"]["currency"] == "EUR"
    assert t["price"]["method"] == "stated_total" and not t["price"].get("unclear")


@pytest.mark.parametrize("line,amount", [
    ("Grand total: USD 41,500", 41500), ("Net total: USD 41,500", 41500), ("Lump sum: USD 41,500", 41500),
    ("Total price: USD 41,500", 41500), ("Gesamtsumme: USD 41,500", 41500), ("Total: USD 41,500", 41500),
    ("Prix total: USD 41,500", 41500), ("Total quoted price: Rs. 2,47,00,000.00/- only", 24700000)])
def test_every_total_label_is_recognised_and_beats_a_line_amount(line, amount):
    t = bid(f"[Page 1]\nItem 1: Fan unit USD 1,150\n{line}\nLead time: 8 weeks")
    assert t["price"]["amount"] == amount and t["price"]["method"] == "stated_total"


def test_the_total_row_of_a_priced_table_is_read_from_the_amount_column_not_the_first_number():
    t = bid("[Sheet Quote]\nSl | Description | Qty | Unit price (INR) | Amount (INR)\n"
            "1 | Pump set | 2 | 1,150 | 2,300\n2 | Control panel | 1 | 5,000 | 5,000\n"
            "Total |  | 3 |  | 7,300\nLead time | 8 weeks")
    assert t["price"]["amount"] == 7300 and t["price"]["currency"] == "INR" and t["price"]["sheet"] == "Quote"


def test_with_no_labelled_total_the_line_items_are_added_and_it_says_so():
    t = bid("[Sheet Quote]\nSl | Description | Qty | Unit price (INR) | Amount (INR)\n"
            "1 | Pump set | 2 | 1,150 | 2,300\n2 | Control panel | 1 | 5,000 | 5,000\nLead time | 8 weeks")
    p = t["price"]
    assert p["amount"] == 7300 and p["method"] == "sum_of_line_items" and len(p["line_items"]) == 2
    assert any("sum of 2 line item" in n for n in t["notes"])
    from app.extraction.bid_review import price_flags

    assert "sum of 2 line items" in price_flags(p)[0]


def test_two_different_totals_are_unclear_and_both_are_cited_never_picked_silently():
    t = bid("[Page 1]\nTotal price: USD 100,000\nTotal price: USD 120,000\nLead time: 8 weeks")
    p = t["price"]
    assert p["unclear"] is True and {c["amount"] for c in p["candidates"]} == {100000, 120000}
    assert any("Total unclear" in n and "100,000" in n and "120,000" in n for n in t["notes"])
    from app.extraction.bid_review import price_flags

    assert "unclear" in price_flags(p)[0]


def test_a_net_total_and_a_grand_total_that_differ_by_the_stated_tax_are_not_unclear():
    t = bid("[Page 1]\nNet total: USD 100,000\nVAT 18%: USD 18,000\nGrand total incl. VAT: USD 118,000")
    assert t["price"]["amount"] == 118000 and not t["price"].get("unclear")
    assert t["price"]["other_totals"][0]["amount"] == 100000


def test_options_and_alternates_stay_out_of_the_base_total_and_are_reported():
    t = bid("[Page 1]\nTotal price excluding options: AED 268,000\nTotal price including options: AED 290,000\n"
            "Option OP-1: Remote monitoring kit, AED 22,000")
    assert t["price"]["amount"] == 268000
    assert [o["amount"] for o in t["options"]] == [22000]
    from app.extraction.bid_report import term_rows

    row = next(r for r in term_rows(t) if r["label"].startswith("Total price"))
    assert "kept out of this total" in row["detail"] and "22,000" in row["detail"]


def test_line_items_in_two_currencies_are_never_added_into_one_total():
    t = bid("[Page 1]\nItem 1: Inverters INR 5,00,000\nItem 2: Trackers EUR 4,000\nLead time: 8 weeks")
    assert t["price"] is None and any("different currencies" in n for n in t["notes"])


def test_a_total_on_the_line_after_its_label_is_paired_with_it():
    t = bid("[Page 1]\nGrand total\nINR 2,47,00,000.00\nQuotation No. Q-55")
    assert t["price"]["amount"] == 24700000 and t["price"]["label"] == "Grand total"


def test_the_amount_after_a_rate_is_not_the_total():
    t = bid("[Page 1]\nTotal price for 4 chillers at INR 67,000 each: INR 2,68,000")
    assert t["price"]["amount"] == 268000


def test_an_unclear_price_is_a_flag_and_keeps_the_bid_out_of_a_recommendation():
    from app.extraction.bid_review import review_bid

    t = bid("[Page 1]\nQuote Q-1\nTotal price: USD 100,000\nTotal price: USD 120,000\nLead time: 8 weeks")
    rev = review_bid(t, {}, order_date=TODAY, decision_date=TODAY)
    assert any("total is unclear" in f for f in rev["flags"])


# ================================================================ 3. tolerances and ranges
def _req(text: str, label: str) -> dict:
    from app.extraction.requirements import rules_requirements

    return {r["label"]: r for r in rules_requirements(f"[Page 1]\n{text}")}[label]


@pytest.mark.parametrize("text", [
    "Supply voltage shall be 415 V plus or minus 10 percent.", "Supply voltage shall be 415 V ±10%.",
    "Supply voltage shall be 415 V +/- 10 %.", "Supply voltage: 415 V (±10%)",
    "Supply voltage | 415 | V | +/-10%"])
def test_a_tolerance_is_one_range_requirement(text):
    from app.extraction.requirements import describe

    r = _req(text, "Supply voltage")
    assert r["operator"] == "range" and r["value"] == 415
    assert r["lo"] == pytest.approx(373.5) and r["hi"] == pytest.approx(456.5)
    assert "415 V" in describe(r) and "373.5 to 456.5 V" in describe(r)


def test_a_400_v_offer_complies_with_415_v_plus_or_minus_10_percent():
    from app.extraction.compare import check

    r = _req("Supply voltage shall be 415 V ±10%.", "Supply voltage")
    assert check(r, {"value": 400, "unit": "V"})["result"] == "pass"
    assert check(r, {"value": 0.4, "unit": "kV"})["result"] == "pass"
    assert check(r, {"value": 460, "unit": "V"})["result"] == "fail"
    assert check(r, {"value": 370, "unit": "V"})["result"] == "fail"
    assert check(r, {"value": 400, "unit": "V", "lo": 380, "hi": 440})["result"] == "pass"  # the bid's own band is inside
    assert check(r, {"value": 400, "unit": "V", "lo": 360, "hi": 440})["result"] == "fail"  # part of it is outside


@pytest.mark.parametrize("text", ["Operating range 400-440 V.", "Operating range 400 to 440 V.",
                                  "Operating range between 400 and 440 V."])
def test_a_band_is_a_range(text):
    from app.extraction.compare import check

    r = _req(text, "Operating range")
    assert r["operator"] == "range" and (r["lo"], r["hi"]) == (400, 440)
    assert check(r, {"value": 415, "unit": "V"})["result"] == "pass"
    assert check(r, {"value": 450, "unit": "V"})["result"] == "fail"


def test_an_asymmetric_tolerance_has_two_different_sides():
    r = _req("Supply voltage shall be 415 V +10%/-15%.", "Supply voltage")
    assert r["lo"] == pytest.approx(352.75) and r["hi"] == pytest.approx(456.5)


@pytest.mark.parametrize("text,op", [
    ("Cooling capacity at least 100 kW.", ">="), ("Cooling capacity minimum 100 kW.", ">="),
    ("Cooling capacity not less than 100 kW.", ">="), ("Cooling capacity of 100 kW or more.", ">="),
    ("Cooling capacity shall be no fewer than 100 kW.", ">="), ("Cooling capacity: 100 kW or above.", ">="),
    ("Cooling capacity maximum 100 kW.", "<="), ("Cooling capacity not more than 100 kW.", "<="),
    ("Cooling capacity up to 100 kW.", "<="), ("Cooling capacity shall not exceed 100 kW.", "<="),
    ("Cooling capacity: 100 kW or below.", "<=")])
def test_comparators_are_read_from_the_words(text, op):
    r = _req(text, "Cooling capacity")
    assert r["operator"] == op and r["value"] == 100


def test_a_converted_value_is_checked_against_the_comparator():
    from app.extraction.compare import check

    mn, mx = _req("Cooling capacity at least 100 kW.", "Cooling capacity"), _req("Cooling capacity up to 100 kW.",
                                                                                   "Cooling capacity")
    assert check(mn, {"value": 30, "unit": "TR"})["result"] == "pass"  # 105.5 kW
    assert check(mn, {"value": 25, "unit": "TR"})["result"] == "fail"  # 87.9 kW
    assert check(mx, {"value": 25, "unit": "TR"})["result"] == "pass"


def test_the_ai_reader_cannot_turn_a_plain_value_into_a_range_without_words_to_back_it():
    from app.extraction.requirements import ai_requirements

    text = "[Page 1]\nSupply voltage shall be 415 V ±10%.\nFrequency shall be 50 Hz."

    class FakeLLM:
        def complete_json(self, system, prompt):
            return {"requirements": [
                {"label": "Supply voltage", "operator": "=", "value": 415, "unit": "V",
                 "quote": "Supply voltage shall be 415 V ±10%.", "page": 1},
                {"label": "Frequency", "operator": "range", "value": 50, "unit": "Hz",
                 "quote": "Frequency shall be 50 Hz.", "page": 1}]}

    kept, dropped = ai_requirements(FakeLLM(), text)
    volt = next(r for r in kept if r["label"] == "Supply voltage")
    assert volt["operator"] == "range" and volt["lo"] == pytest.approx(373.5)  # the quoted words win
    assert [r["label"] for r in kept] == ["Supply voltage"] and "no tolerance or band" in dropped[0]


# ================================================================ 5. requirement labels from table rows
@pytest.mark.parametrize("raw,clean", [
    ("wet bulb) Fan motor rating |", "Fan motor rating"), ("| Fan motor rating |", "Fan motor rating"),
    ("Cooling tower | Fan motor rating |", "Fan motor rating"), ("2.1 Fan motor rating:", "Fan motor rating"),
    ("(a) Fan motor rating", "Fan motor rating"), ("Fan motor rating shall be", "Fan motor rating"),
    ("Fan motor rating ((", "Fan motor rating")])
def test_labels_are_cleaned_of_pipes_and_the_tail_of_the_row_above(raw, clean):
    from app.extraction.mentions import clean_label

    assert clean_label(raw) == clean


def test_a_wrapped_table_row_does_not_leak_the_row_above_into_the_label():
    from app.extraction.requirements import rules_requirements

    text = ("[Page 1]\nCooling tower fan duty at 28 C wet bulb and 35 C dry bulb design conditions, per clause 4\n"
            "wet bulb) | Fan motor rating | 7.5 | kW | minimum\n"
            "Basin heater | 3 kW |\nSump depth | 2,500 | mm | minimum")
    labels = [r["label"] for r in rules_requirements(text)]
    assert "Fan motor rating" in labels and "Basin heater" in labels and "Sump depth" in labels
    assert not any("|" in lb or ")" in lb or "wet bulb" in lb for lb in labels)
    rows = {r["label"]: r for r in rules_requirements(text)}
    assert rows["Fan motor rating"]["quote"] == "wet bulb) | Fan motor rating | 7.5 | kW | minimum"
    assert (rows["Basin heater"]["value"], rows["Basin heater"]["unit"]) == (3, "kW")


def test_a_row_without_bars_starts_a_new_label_after_a_complete_value():
    from app.extraction.requirements import rules_requirements

    text = "[Page 1]\nStatic pressure at fan outlet 450 Pa maximum\nFan motor rating at least 7.5 kW"
    got = {r["label"]: r for r in rules_requirements(text)}
    assert "Fan motor rating" in got and got["Fan motor rating"]["operator"] == ">="
    assert not any("450" in lb or "Pa" in lb.split() for lb in got)


def test_a_value_with_its_unit_in_the_label_is_read():
    from app.extraction.requirements import rules_requirements

    r = {x["label"]: x for x in rules_requirements("[Page 1]\nTotal head (m) | 45 | minimum\n")}["Total head"]
    assert (r["value"], r["unit"], r["operator"]) == (45, "m", ">=")


# ================================================================ 6. unit conversions
@pytest.mark.parametrize("value,unit,to,factor,expected", [
    (1000, "CFM", "m3/h", "x1.699", 1699.0), (2, "in.wg", "Pa", "x249.1", 498.2), (100, "TR", "kW", "x3.517", 351.685),
    (10, "HP", "kW", "x0.7457", 7.457), (600, "US gpm", "L/s", "x0.06309", 37.854),
    (150, "psi", "kPa", "x6.895", 1034.2)])
def test_each_conversion_shows_the_factor_and_the_converted_figure(value, unit, to, factor, expected):
    from app.extraction.unit_convert import conversion

    req = {"kind": "quantity", "unit": to, "value": 1.0, "operator": ">=", "label": "x", "words": []}
    conv = conversion(req, {"value": value, "unit": unit})
    assert conv["factor"].startswith(factor[:5]) and conv["converted"] == pytest.approx(expected, rel=2e-3)


def test_a_converted_value_below_a_minimum_is_a_deviation_and_the_report_row_says_so():
    from app.agents.specialists.procurement import _technical_check

    req = _req("Total airflow at least 5,000 m3/h.", "Total airflow")
    low = _technical_check(req, {"value": 2500.0, "unit": "CFM", "quote": "Airflow 2,500 CFM", "page": 1})
    assert low["result"] == "fail" and low["verdict"] == "deviates"
    assert "2500 CFM = 4,248 m3/h" in low["reason"] and "x1.699" in low["reason"] and "does not meet" in low["reason"]
    assert low["conversion"].startswith("2500 CFM = 4,248 m3/h")
    ok = _technical_check(req, {"value": 3500.0, "unit": "CFM", "quote": "Airflow 3,500 CFM", "page": 1})
    assert ok["result"] == "pass" and ok["verdict"] == "complies" and "meets 5,000 m3/h" in ok["reason"]


def test_horsepower_is_mechanical_and_the_metric_figure_is_given_beside_it():
    from app.extraction.unit_convert import conversion

    req = {"kind": "quantity", "unit": "kW", "value": 11.0, "operator": ">=", "label": "Motor", "words": []}
    conv = conversion(req, {"value": 15.0, "unit": "HP"})
    assert conv["converted"] == pytest.approx(11.19, abs=0.01)
    assert "mechanical horsepower" in conv["note"] and "0.7355" in conv["note"] and "11.03 kW" in conv["note"]


def test_kva_against_kw_needs_a_power_factor_and_says_so_when_none_is_given():
    from app.extraction.compare import check
    from app.extraction.unit_convert import conversion, power_factor_in

    req = {"kind": "quantity", "unit": "kW", "value": 50.0, "operator": ">=", "label": "Output", "words": []}
    offer = {"value": 60.0, "unit": "kVA"}
    got = check(req, offer)
    assert got["result"] == "unknown" and "power factor" in got["reason"]
    assert check(req, offer, power_factor=0.9)["result"] == "pass"  # 54 kW
    assert check(req, offer, power_factor=0.8)["result"] == "fail"  # 48 kW
    assert "60 kVA x power factor 0.9 = 54.0 kW" in conversion(req, offer, 0.9)["text"]
    assert power_factor_in("Inverter output 60 kVA at power factor 0.9 lagging")[0] == 0.9


def test_temperature_pressure_and_flow_conversions_in_a_row():
    from app.extraction.compare import check

    assert check({"operator": "<=", "value": 40.0, "unit": "°C"}, {"value": 104.0, "unit": "°F"})["result"] == "pass"
    assert check({"operator": "<=", "value": 40.0, "unit": "°C"}, {"value": 110.0, "unit": "°F"})["result"] == "fail"
    assert check({"operator": "<=", "value": 500.0, "unit": "Pa"}, {"value": 2.0, "unit": "in.wg"})["result"] == "pass"
    assert check({"operator": ">=", "value": 10.0, "unit": "l/s"}, {"value": 200.0, "unit": "gpm"})["result"] == "pass"
    assert check({"operator": ">=", "value": 5.0, "unit": "bar"}, {"value": 75.0, "unit": "psi"})["result"] == "pass"


def test_a_value_the_bid_does_not_state_is_not_stated_never_complies():
    from app.agents.specialists.procurement import _technical_check

    req = _req("Total airflow at least 5,000 m3/h.", "Total airflow")
    row = _technical_check(req, None)
    assert row["result"] == "unknown" and row["verdict"] == "not stated" and row["offered"] is None
    assert row["reason"] == "not stated in the offer"


# ================================================================ 7. number formats and currencies
@pytest.mark.parametrize("text,currency,amount", [
    ("INR 2,47,00,000.00", "INR", 24_700_000), ("Rs. 12,00,000/-", "INR", 1_200_000), ("₹ 5,00,000", "INR", 500_000),
    ("₹ 2.47 crore", "INR", 24_700_000), ("INR 24.7 lakh", "INR", 2_470_000), ("Rs 1.5 Cr", "INR", 15_000_000),
    ("EUR 1.234.567,89", "EUR", 1_234_567.89), ("EUR 1 234 567,89", "EUR", 1_234_567.89),
    ("1.234.567,89 EUR", "EUR", 1_234_567.89), ("€ 96.000,50", "EUR", 96_000.5), ("USD 1,234,567.50", "USD", 1_234_567.5),
    ("$ 41,500", "USD", 41_500), ("GBP 3,500", "GBP", 3_500), ("£ 1.2 million", "GBP", 1_200_000),
    ("AED 250,000", "AED", 250_000), ("SGD 15,000.50", "SGD", 15_000.5), ("S$ 4,200", "SGD", 4_200)])
def test_amounts_and_currencies_in_every_common_format(text, currency, amount):
    from app.extraction.bids import find_money

    got = find_money(text)
    assert len(got) == 1 and got[0]["currency"] == currency and got[0]["amount"] == pytest.approx(amount)


def test_a_bid_total_in_indian_grouping_is_read_as_the_real_figure():
    t = bid("[Page 1]\nOffer No. OF/22/118\nGrand total: INR 2,47,00,000.00 (Rupees two crore forty seven lakh only)")
    assert t["price"]["amount"] == 24_700_000 and t["price"]["currency"] == "INR"


def _row(i, total, cur):
    ok = {"result": "pass", "key": "k", "requirement": "r", "reason": ""}
    return {"id": i, "vendor": i, "reference": i, "checks": [ok],
            "review": {"normalised": {"compliant_total": total, "compliant_currency": cur, "in_budget_currency": None},
                       "timing": {"verdict": "meets"}, "additions": [], "flags": []}}


def test_bids_in_two_currencies_with_no_stated_rate_cannot_be_ranked_on_price():
    from app.extraction.bid_review import rank_bids

    out = rank_bids([_row("inr", 24_700_000, "INR"), _row("eur", 270_000, "EUR"), _row("inr2", 25_100_000, "INR")],
                    target_currency="INR")
    by = {r["id"]: r for r in out["ranked"]}
    assert by["eur"]["comparable"] is False and "no exchange rate to INR is stated" in by["eur"]["price_note"]
    assert by["inr"]["comparable"] and by["inr2"]["comparable"]
    assert [r["id"] for r in out["ranked"]][:2] == ["inr", "inr2"] and "cannot be ranked on price" in out["price_note"]


# ================================================================ 8. validity and need date
def test_an_expired_and_an_expiring_quotation_are_flagged_against_todays_date():
    from app.extraction.bid_review import review_bid, validity_status

    expired = bid("[Page 1]\nDate: 01.01.2027\nValidity: 28.02.2027\nTotal price: USD 5")
    rev = review_bid(expired, {}, order_date=TODAY, decision_date=TODAY, today=TODAY)
    assert rev["validity_status"]["state"] == "expired" and rev["validity_status"]["days_left"] == -15
    assert any("expired on 28 Feb 2027" in f and "15 days before today" in f for f in rev["flags"])
    soon = bid("[Page 1]\nDate: 01.03.2027\nValidity: 25.03.2027\nTotal price: USD 5")
    rev = review_bid(soon, {}, order_date=TODAY, decision_date=TODAY, today=TODAY)
    assert rev["validity_status"]["state"] == "expiring" and any("expires on 25 Mar 2027, in 10 days" in f
                                                                 for f in rev["flags"])
    ok = bid("[Page 1]\nDate: 01.03.2027\nValidity: 30.06.2027\nTotal price: USD 5")
    rev = review_bid(ok, {}, order_date=TODAY, decision_date=TODAY, today=TODAY)
    assert rev["validity_status"]["state"] == "valid" and not rev["flags"]
    assert validity_status(None, None, TODAY)["state"] == "none"


def test_a_validity_in_days_with_no_bid_date_cannot_be_dated_and_says_so():
    from app.extraction.bid_review import review_bid

    t = bid("[Page 1]\nValidity: 30 days\nTotal price: USD 5")
    rev = review_bid(t, {}, order_date=TODAY, decision_date=TODAY, today=TODAY)
    assert rev["validity_status"]["state"] == "unknown" and "bid date is not stated" in rev["validity_status"]["text"]


def test_the_latest_order_date_is_worked_out_and_a_miss_is_flagged():
    from app.extraction.bid_review import arrival

    terms = {"lead_time": {"days": 140, "delivered": True, "quote": "x", "page": 1}}
    late = arrival(terms, date(2027, 3, 15), date(2027, 6, 1))  # 20 weeks from 15 Mar is 1 Aug
    assert late["verdict"] == "misses" and late["order_by"] == "2027-01-12"
    assert "Latest order date to arrive on time: 12 Jan 2027 (already 62 days past)" in late["text"]
    fine = arrival(terms, date(2027, 3, 15), date(2027, 9, 1))
    assert fine["verdict"] == "meets" and fine["order_by"] == "2027-04-14"
    assert "Latest order date to arrive on time: 14 Apr 2027." in fine["text"]
    ex_works = {"lead_time": {"days": 70, "delivered": False, "quote": "x", "page": 1}, "transit": {"days": 21}}
    assert arrival(ex_works, date(2027, 3, 15), date(2027, 9, 1))["order_by"] == "2027-06-02"  # 70 + 21 days earlier


# ================================================================ 1. bid pickup
def test_the_requested_number_of_bids_is_read_from_the_instruction():
    from app.extraction.bid_pickup import expected_bid_count

    assert expected_bid_count("Compare the three bids for the lifts") == 3
    assert expected_bid_count("level the 4 quotations and recommend one") == 4
    assert expected_bid_count("review the bids from five suppliers") == 5
    assert expected_bid_count("compare the two supplier quotes") == 2
    assert expected_bid_count("Compare the quotations for the lifts") is None


def test_the_same_vendor_and_reference_is_one_bid_and_different_ones_are_not():
    from app.extraction.bid_pickup import same_bid

    a = {"vendor": "Alpenlift AG", "reference": "AL-24-0771", "amount": 268000}
    assert same_bid(a, {"vendor": "Alpenlift", "reference": "al 24 0771", "amount": None})
    assert same_bid(a, {"vendor": None, "reference": "AL-24-0771"})
    assert not same_bid(a, {"vendor": "Merlion Pte Ltd", "reference": "AL-24-0771"})
    assert not same_bid(a, {"vendor": "Alpenlift AG", "reference": "AL-24-0772"})
    assert same_bid({"vendor": "Merlion Pte Ltd", "reference": None, "amount": 301000},
                    {"vendor": "Merlion", "reference": None, "amount": 301000})


def test_a_request_for_quotation_is_not_a_bid_and_an_angebot_is():
    from app.extraction.bid_pickup import bid_signals, reads_as_bid
    from app.extraction.bids import extract_bid

    rfq = "[Page 1]\nRequest for quotation RFQ-22\nPlease quote your best price for 2 passenger lifts by 1 March 2027."
    assert not reads_as_bid("other", bid_signals("other", "RFQ-22_request_for_quotation.pdf", "RFQ 22", rfq,
                                                  extract_bid(rfq, today=TODAY)))
    angebot = "[Page 1]\nAlpenlift AG\nAngebot Nr. AL-24-0771\nGesamtsumme: EUR 268.000,00\nLieferzeit: 20 weeks"
    sig = bid_signals("report", "AL-24-0771.pdf", "Alpenlift", angebot, extract_bid(angebot, today=TODAY))
    assert reads_as_bid("report", sig) and "price" in sig and "quote reference" in sig
    assert not reads_as_bid("schedule", bid_signals("schedule", "programme.xlsx", "Programme", angebot, None))


# ---------------------------------------------------------------- end to end, on documents only
SPEC_LIFT = D.pdf(
    """SECTION 14 21 00 PASSENGER LIFTS
PART 1 COMMERCIAL
1.1 Bid validity: bids shall remain valid for not less than 60 days from the bid date.
1.2 Passenger lifts are required on site by 30.09.2027.
1.3 Budget for this package: SGD 400,000.""",
    """PART 2 PERFORMANCE
Parameter | Requirement | Unit | Basis
Rated load | 1000 | kg | minimum
Motor rating | 11 | kW | minimum
Supply voltage | 400 | V | +/-10%""")

BID_ALPEN = D.pdf(
    """Alpenlift AG
Angebot Nr. AL-24-0771
Date: 01.03.2027
Subject: Passenger lift package, 2 lifts
Rated load: 1,000 kg
Motor rating: 17 HP
Supply voltage: 380 V""",
    """Unit price per lift: EUR 1.150,00
Gesamtsumme: EUR 268.000,00 DAP project site
Delivery: 20 weeks delivered to site
Validity: 30.04.2027""")

BID_MERLION = D.xlsx({"Quote": [
    ["Vendor", "Merlion Vertical Transport Pte Ltd"], ["Quotation no.", "ML-0042"], ["Date", "05.03.2027"],
    ["Rated load", "1200 kg"], ["Motor rating", "13 kW"], ["Supply voltage", "400 V"],
    ["Item", "Description", "Qty", "Unit price (SGD)", "Amount (SGD)"],
    [1, "Passenger lift, 1000 kg", 2, 140000, 280000], [2, "Installation and testing", 1, 21000, 21000],
    ["Total", "", 3, "", 301000],
    ["Lead time", "18 weeks delivered to site"], ["Validity", "90 days"], ["Incoterm", "DAP project site"]]})

INSTRUCTION = ("Review the passenger lift package: compare the three bids against the specification and prepare a "
               "purchase recommendation. We would order on 15 March 2027.")


def _up(client, name: str, data: bytes, title: str, kind: str) -> dict:
    r = client.post("/api/projects/prj_alpha/documents", files={"file": (name, io.BytesIO(data))},
                    data={"title": title, "doc_type": kind})
    assert r.status_code == 201, r.text
    return r.json()


def _run(client, text: str = INSTRUCTION) -> dict:
    j = _start_job(client, text)
    while j["status"] == "waiting_input":
        j = answer_questions(client, j["id"])
    return j


def _step(j: dict, skill: str) -> dict:
    return next(s for s in j["steps"] if s["skill"] == skill)


def _add_vendor_and_record(name: str, trade: str, reference: str | None):
    from datetime import date as d

    from app.database import SessionLocal
    from app.models import Quotation, Vendor

    with SessionLocal() as db:
        v = Vendor(project_id="prj_alpha", name=name, trade=trade)
        db.add(v)
        db.flush()
        if reference:
            db.add(Quotation(project_id="prj_alpha", vendor_id=v.id, package="Passenger lifts", reference=reference,
                             amount=268000, currency="EUR", lead_time_weeks=20, valid_until=d(2027, 4, 30)))
        db.commit()


def test_bid_documents_with_no_quotation_record_are_all_found_and_the_missing_bid_is_named(client):
    _up(client, "Spec_14-21-00_Lifts.pdf", SPEC_LIFT, "Specification 14 21 00 - Passenger lifts", "specification")
    _up(client, "AL-24-0771.pdf", BID_ALPEN, "Alpenlift Angebot - passenger lift package", "report")  # wrong type
    _up(client, "ML-0042.xlsx", BID_MERLION, "Merlion price schedule - passenger lifts", "quotation")
    _add_vendor_and_record("Sentosa Lifts Pte Ltd", "Passenger lifts", None)  # on record, no bid sent
    j = _run(client)
    cmp = _step(j, "compare_quotations")["result"]
    rows = cmp["data"]["comparison"]
    assert {r["reference"] for r in rows} == {"AL-24-0771", "ML-0042"} and all(r["uploaded_bid"] for r in rows)
    pickup = cmp["data"]["bid_pickup"]
    assert pickup["expected"] == 3 and pickup["shortfall"]
    assert "asked for 3 bids, Amber found 2" in pickup["shortfall"] and "1 bid is missing" in pickup["shortfall"]
    assert "Sentosa Lifts Pte Ltd" in pickup["shortfall"]
    assert any("asked for 3 bids" in m for m in cmp["missing_information"])
    assert any(f["label"] == "Bids found" and "Alpenlift" in f["detail"] and "Merlion" in f["detail"]
               for f in cmp["findings"])


def test_the_bid_total_is_the_real_total_and_each_bid_keeps_its_own_currency(client):
    _up(client, "Spec_14-21-00_Lifts.pdf", SPEC_LIFT, "Specification 14 21 00 - Passenger lifts", "specification")
    _up(client, "AL-24-0771.pdf", BID_ALPEN, "Alpenlift Angebot - passenger lift package", "other")
    _up(client, "ML-0042.xlsx", BID_MERLION, "Merlion price schedule - passenger lifts", "quotation")
    j = _run(client)
    rows = {r["reference"]: r for r in _step(j, "compare_quotations")["result"]["data"]["comparison"]}
    assert rows["AL-24-0771"]["amount"] == 268000 and rows["AL-24-0771"]["currency"] == "EUR"  # not 1,150
    assert rows["ML-0042"]["amount"] == 301000 and rows["ML-0042"]["currency"] == "SGD"
    # the two bids are in different currencies and nothing states a rate: not ranked on price against each other
    ranking = _step(j, "compare_quotations")["result"]["data"]["bid_review"]["ranking"]
    eur = next(r for r in ranking if r["reference"] == "AL-24-0771")
    assert eur["comparable"] is False and "no exchange rate to SGD is stated" in eur["price_note"]
    # the lift spec's tolerance: 380 V and 400 V are both inside 400 V +/-10%
    spec = _step(j, "check_technical_specs")["result"]
    volt = next(r for r in spec["data"]["requirements"] if r["label"] == "Supply voltage")
    assert volt["operator"] == "range" and volt["lo"] == pytest.approx(360) and volt["hi"] == pytest.approx(440)
    alpen = next(c for c in rows["AL-24-0771"]["checks"] if c["requirement"] == "Supply voltage")
    assert alpen["result"] == "pass" and alpen["verdict"] == "complies"
    motor = next(c for c in rows["AL-24-0771"]["checks"] if c["requirement"] == "Motor rating")
    assert "17 HP = 12.68 kW" in motor["reason"] and "x0.7457" in motor["reason"] and motor["result"] == "pass"
    # the spec step lists requirements and says that nothing is judged yet
    assert "nothing is marked as complying" in spec["summary"]
    assert spec["data"]["compliance"].startswith("not assessed")


def test_a_quotation_record_and_its_document_for_the_same_vendor_and_reference_count_once(client):
    _up(client, "Spec_14-21-00_Lifts.pdf", SPEC_LIFT, "Specification 14 21 00 - Passenger lifts", "specification")
    _add_vendor_and_record("Alpenlift AG", "Passenger lifts", "AL-24-0771")  # a record with no document
    _up(client, "AL-24-0771.pdf", BID_ALPEN, "Alpenlift Angebot - passenger lift package", "other")
    _up(client, "AL-24-0771_copy.pdf", BID_ALPEN, "Alpenlift Angebot (copy) - passenger lift package", "other")
    _up(client, "ML-0042.xlsx", BID_MERLION, "Merlion price schedule - passenger lifts", "quotation")
    j = _run(client, "Review the passenger lift package: compare the two bids and prepare a purchase recommendation.")
    cmp = _step(j, "compare_quotations")["result"]
    rows = cmp["data"]["comparison"]
    assert sorted(r["reference"] for r in rows) == ["AL-24-0771", "ML-0042"]  # no duplicate of Alpenlift
    alpen = next(r for r in rows if r["reference"] == "AL-24-0771")
    assert not alpen.get("uploaded_bid") and alpen["terms"] and alpen["terms"]["price"]["amount"] == 268000  # read in full
    assert any("counted once" in a for a in cmp["assumptions"])
    assert not cmp["data"]["bid_pickup"]["shortfall"]  # two asked for, two found


def test_with_no_bid_at_all_nothing_is_marked_as_complying(client):
    _up(client, "Spec_14-21-00_Lifts.pdf", SPEC_LIFT, "Specification 14 21 00 - Passenger lifts", "specification")
    j = _run(client)
    spec = _step(j, "check_technical_specs")["result"]
    assert spec["data"]["requirements"] and "nothing is marked as complying" in spec["summary"]
    assert not any(" complies" in f["detail"] for f in spec["findings"])
    assert any("per bid, per line" in a for a in spec["assumptions"])
    cmp = _step(j, "compare_quotations")["result"]
    assert cmp["data"]["comparison"] == [] and "no requirement is marked as complying" in cmp["summary"]


def test_a_need_on_site_schedule_activity_and_the_latest_order_date_reach_the_comparison(client):
    from datetime import timedelta

    from app.database import SessionLocal
    from app.models import ScheduleActivity

    with SessionLocal() as db:
        db.add(ScheduleActivity(project_id="prj_alpha", activity_code="Z900", name="Passenger lifts required on site",
                                start_date=date(2027, 9, 1), finish_date=date(2027, 9, 3)))
        db.commit()
    _up(client, "Spec_14-21-00_Lifts.pdf", SPEC_LIFT, "Specification 14 21 00 - Passenger lifts", "specification")
    _up(client, "AL-24-0771.pdf", BID_ALPEN, "Alpenlift Angebot - passenger lift package", "other")
    j = _run(client, "Review the passenger lift package: compare the bids and prepare a purchase recommendation. "
                     "We would order on 15 March 2027.")
    cmp = _step(j, "compare_quotations")["result"]
    review = cmp["data"]["bid_review"]
    assert review["need_by"] == "2027-09-01"  # the schedule activity is earlier than the specification's 30 Sep
    assert {c["kind"] for c in review["need_dates"]} == {"specification", "schedule"}
    assert any("Z900" in c["quote"] for c in review["need_dates"] if c["kind"] == "schedule")
    row = next(r for r in cmp["data"]["comparison"] if r["reference"] == "AL-24-0771")
    timing = row["review"]["timing"]
    assert timing["verdict"] == "meets" and timing["arrival"] == (date(2027, 3, 15) + timedelta(days=140)).isoformat()
    assert timing["order_by"] == (date(2027, 9, 1) - timedelta(days=140)).isoformat()
    assert "Latest order date to arrive on time" in timing["text"]


def test_a_record_and_its_document_that_disagree_on_the_price_are_called_out(client):
    from app.database import SessionLocal
    from app.models import Quotation

    _up(client, "Spec_14-21-00_Lifts.pdf", SPEC_LIFT, "Specification 14 21 00 - Passenger lifts", "specification")
    _add_vendor_and_record("Alpenlift AG", "Passenger lifts", "AL-24-0771")
    with SessionLocal() as db:
        q = db.query(Quotation).filter_by(reference="AL-24-0771").one()
        q.amount = 250000
        db.commit()
    _up(client, "AL-24-0771.pdf", BID_ALPEN, "Alpenlift Angebot - passenger lift package", "other")
    j = _run(client, "Review the passenger lift package: compare the bids and prepare a purchase recommendation.")
    cmp = _step(j, "compare_quotations")["result"]
    assert any("record says EUR 250,000 but the document says EUR 268,000" in a for a in cmp["assumptions"])


def test_a_bid_in_two_currencies_with_no_total_gets_no_made_up_price():
    from types import SimpleNamespace

    from app.agents.specialists.bid_compare import _uploaded_row
    from app.extraction.bids import extract_bid

    text = "[Page 1]\nQuote Q-9\nItem 1: Inverters INR 5,00,000\nItem 2: Trackers EUR 4,000\nLead time: 8 weeks"
    d = SimpleNamespace(id="d1", title="Acme quote", filename="q.pdf", content_text=text)
    row = _uploaded_row(d, extract_bid(text, today=TODAY), "solar")
    assert row["amount"] is None and row["currency"] is None


def test_a_spec_requirement_reads_as_a_requirement_not_a_verdict():
    from app.extraction.requirements import describe

    r = {"operator": "yes", "value": "IEC 61439-2", "unit": ""}
    assert describe(r) == "must comply with IEC 61439-2" and "complies" not in describe(r)

"""P3: strict citation check (whole tokens, page rules, page breaks) and the value-in-quote rule."""
import pytest

from app.citations import check_quote, doc_evidence, grounded, locate, number_candidates, value_in_quote


def doc(*page_texts: str) -> str:
    return "\n".join(f"[Page {i}]\n{t}" for i, t in enumerate(page_texts, 1))


# ---------------------------------------------------------------- whole tokens
def test_a_quote_is_not_found_inside_a_longer_number():
    text = doc("Interest rate is 15.75 % per year.")
    assert not grounded(text, 1, "5.75 %")
    assert grounded(text, 1, "15.75 %")


def test_short_number_is_not_found_inside_a_longer_number():
    text = doc("Quantity ordered: 120 units")
    assert not grounded(text, 1, "Quantity ordered: 12")
    assert grounded(text, 1, "Quantity ordered: 120")


def test_decimal_tail_thousands_tail_and_range_end_are_not_matches():
    text = doc("Pressure 5.75 bar. Cost 1,250 USD. Lead time 10-15 days.")
    assert not grounded(text, 1, "75 bar")
    assert not grounded(text, 1, "250 USD")
    assert not grounded(text, 1, "15 days")
    assert not grounded(text, 1, "Lead time 10")
    assert grounded(text, 1, "Lead time 10-15 days")


def test_a_sign_is_part_of_the_number():
    text = doc("Operating range -5 C to 40 C")
    assert not grounded(text, 1, "5 C to 40 C")
    assert grounded(text, 1, "-5 C to 40 C")


def test_a_word_inside_a_longer_word_is_not_found():
    assert not grounded(doc("The busbar 4000 A rating"), 1, "bus")
    assert grounded(doc("The busbar 4000 A rating"), 1, "busbar 4000 A")


# ---------------------------------------------------------------- normalisation
def test_case_whitespace_and_line_breaks_do_not_matter():
    text = doc("Delivery within\n  14   WEEKS\nof order")
    assert grounded(text, 1, "delivery within 14 weeks of order")


def test_ligatures_and_curly_quotes_and_dash_forms_match():
    text = doc("The \ufb01nal o\ufb00er is vendor\u2019s \u201cbest\u201d price \u2013 firm")
    assert grounded(text, 1, "The final offer is vendor's \"best\" price - firm")


def test_soft_hyphen_and_line_end_hyphen_are_joined_or_kept():
    wrapped = doc("The trans\u00adformer rating is high")
    assert grounded(wrapped, 1, "transformer rating")
    hard = doc("The trans-\nformer rating is high")
    assert grounded(hard, 1, "transformer rating")  # a wrap
    real = doc("A step-\nup transformer is used")
    assert grounded(real, 1, "step-up transformer")  # a real hyphen at a line end
    assert grounded(real, 1, "stepup transformer")


# ---------------------------------------------------------------- pages
def test_quote_on_another_page_is_a_page_mismatch_and_not_grounded():
    text = doc("Nothing here", "The warranty period is 24 months")
    r = check_quote(text, 1, "warranty period is 24 months")
    assert r.status == "page_mismatch" and r.page == 2 and not r.ok
    assert not grounded(text, 1, "warranty period is 24 months")
    assert locate(text, "warranty period is 24 months") == 2


def test_quote_on_several_pages_but_not_the_cited_one_is_ambiguous():
    text = doc("Alpha", "Payment terms are net 30 days", "Payment terms are net 30 days")
    r = check_quote(text, 1, "Payment terms are net 30 days")
    assert r.status == "ambiguous" and r.pages == (2, 3) and not r.ok
    assert grounded(text, 2, "Payment terms are net 30 days")
    assert grounded(text, 3, "Payment terms are net 30 days")


def test_missing_quote_missing_page_and_short_quote():
    text = doc("Some words on page one")
    assert check_quote(text, 1, "words that are absent").status == "not_found"
    assert check_quote(text, 9, "words that are absent").status == "not_found"
    assert check_quote(text, 1, "On").status == "too_short"
    assert check_quote(text, None, "Some words").status == "no_page"
    assert not grounded(text, 1, None)


def test_quote_may_span_a_page_break_once_running_lines_are_removed():
    p1 = "ACME Switchgear Ltd - Offer 7\nThe panel is supplied with a main breaker rated at\nPage 1 of 3"
    p2 = "ACME Switchgear Ltd - Offer 7\n4000 A and a short circuit rating of 65 kA.\nPage 2 of 3"
    p3 = "ACME Switchgear Ltd - Offer 7\nAnything\nPage 3 of 3"
    text = doc(p1, p2, p3)
    quote = "main breaker rated at 4000 A and a short circuit rating of 65 kA"
    r = check_quote(text, 1, quote)
    assert r.status == "joined" and r.ok
    assert grounded(text, 2, quote)
    assert check_quote(text, 3, quote).status == "page_mismatch"
    assert locate(text, quote) == 1


def test_without_stripping_a_running_header_would_break_the_join():
    # the footer and header repeat on every page, so they are not part of the sentence
    pages_ = [f"Contract X\nbody {i}\nPage {i} of 3" for i in (1, 2)]
    pages_[0] = "Contract X\nthe vendor shall deliver\nPage 1 of 3"
    pages_[1] = "Contract X\nall goods by 5 March\nPage 2 of 3"
    text = doc(*pages_, "Contract X\nend\nPage 3 of 3")
    assert grounded(text, 1, "the vendor shall deliver all goods by 5 March")


def test_a_quote_spanning_a_break_with_a_hyphenated_word():
    text = doc("The switch-\ngear is made of", "steel and copper.")
    assert grounded(text, 1, "The switchgear is made of steel and copper")


def test_existing_callers_still_work():
    d = {"id": "d1", "title": "T", "filename": "t.pdf", "text": doc("Hello there", "Lead time is 14 weeks from order")}
    e = doc_evidence(d, "Lead time is 14 weeks from order")
    assert e and e["page"] == 2 and e["grounded"] is True
    assert doc_evidence(d, "Lead time is 1") is None, "half a number is not a quote"


# ---------------------------------------------------------------- value in quote
@pytest.mark.parametrize("quote,value", [
    ("Total price 1,250.5 USD", 1250.5),
    ("Total price 1.250,5 USD", 1250.5),
    ("Total price 1 250,5 USD", 1250.5),
    ("Total price 1\u00a0250,5 USD", 1250.5),
    ("Total price 1'250.5 USD", 1250.5),
    ("Total price 12,50,000 USD", 1250000),
    ("Total price 1,250,000 USD", 1250000),
    ("Total price 1250.5 USD", 1250.5),
])
def test_number_in_any_common_format(quote, value):
    assert value_in_quote(value, "USD", quote), value_in_quote(value, "USD", quote)


def test_value_in_string_formats_too():
    assert value_in_quote("1.250,5", "USD", "price 1.250,5 USD")
    assert value_in_quote("12,50,000", "INR", "Rs. 12,50,000 only")
    assert not value_in_quote("1.250,5", "USD", "price 1.250 USD")


def test_the_number_must_not_be_inside_a_longer_number():
    assert not value_in_quote(5.75, "%", "rate of 15.75 %")
    assert value_in_quote(15.75, "%", "rate of 15.75 %")
    assert not value_in_quote(12, "days", "lead time 120 days")
    assert not value_in_quote(250, "USD", "price 1,250 USD")


def test_unit_of_the_same_dimension_is_required():
    assert value_in_quote(65, "kA", "short circuit 65 kA for 1 s")
    assert value_in_quote(65000, "A", "short circuit 65 kA for 1 s")
    assert value_in_quote(65, "kA", "short circuit 65,000 A")
    assert not value_in_quote(65, "kA", "weighs 65 kg")
    assert not value_in_quote(65, "kA", "short circuit 65 A")
    assert not value_in_quote(65, "kA", "short circuit 65")
    assert value_in_quote(14, "weeks", "delivery in 14 weeks")
    assert value_in_quote(14, "weeks", "a 14-week delivery")
    assert value_in_quote(98, "days", "delivery in 14 weeks"), "same dimension, same base value"
    assert not value_in_quote(14, "days", "delivery in 14 weeks")  # the number is there, the unit is not


def test_currency_before_or_after_and_lakh_crore():
    assert value_in_quote(48000, "USD", "Price: USD 48,000 ex works")
    assert value_in_quote(48000, "USD", "Price: $48,000")
    assert value_in_quote(48000, "USD", "Price: 48,000 USD")
    assert not value_in_quote(48000, "EUR", "Price: USD 48,000")
    assert value_in_quote(24700000, "INR", "INR 2.47 crore")
    assert value_in_quote(2.47, "INR", "INR 2.47 crore")
    assert value_in_quote(1250000, "INR", "Rs. 12.5 lakh")
    assert not value_in_quote(48000, "USD", "Price: bars 48,000")


def test_percent_forms():
    assert value_in_quote(5.75, "%", "margin 5.75 %")
    assert value_in_quote(5.75, "%", "margin 5.75%")
    assert value_in_quote(5.75, "percent", "margin 5.75 percent")


def test_a_range_never_proves_a_value():
    r = value_in_quote(15, "days", "lead time 10-15 days")
    assert not r and r.reason == "range"
    assert not value_in_quote(10, "days", "lead time 10 to 15 days")
    assert value_in_quote(15, "days", "lead time 15 days, and 10 days for repeat orders")


def test_negative_and_unitless_claims():
    assert value_in_quote(-5, "degC", "minimum -5 degC")
    assert not value_in_quote(5, "degC", "minimum -5 degC")
    r = value_in_quote(12, None, "12 weeks")
    assert not r and r.reason == "unit_missing_in_claim"
    assert value_in_quote(12, None, "Quantity: 12")
    assert value_in_quote(12, "nos", "Quantity: 12 nos")
    assert not value_in_quote(12, "nos", "Quantity: 12 sets")


def test_bad_input_never_raises():
    assert value_in_quote(None, "kg", "5 kg").reason == "bad_value"
    assert value_in_quote("abc", "kg", "5 kg").reason == "bad_value"
    assert value_in_quote(True, "kg", "5 kg").reason == "bad_value"
    assert value_in_quote(5, "kg", "").reason == "no_number"
    assert value_in_quote(5, "kg", None).reason == "no_number"
    assert value_in_quote(5, "qq-unknown", "5 kg").reason == "unit_not_in_quote"


def test_iso_date_digits_are_not_a_value():
    assert not value_in_quote(20, "days", "due 2027-01-20 days")
    assert not value_in_quote(2027, "days", "due 2027-01-20")


def test_number_candidates():
    assert sorted(number_candidates("1,250")) == [1.25, 1250.0]
    assert number_candidates("1.250,5") == [1250.5]
    assert number_candidates("12,50,000") == [1250000.0]
    assert number_candidates("1 250,5") == [1250.5]
    assert number_candidates("0.750") == [0.75]
    assert number_candidates("1,25,0") == []
    assert number_candidates("12,5") == [12.5]

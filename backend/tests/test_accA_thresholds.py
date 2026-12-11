"""Accuracy A, item 1: plain-English thresholds are read exactly ("more than a week late" excludes exactly 7 days).

Pure unit tests (no database, no model). Wording comes from our own list, not from any test world."""
from datetime import date

import pytest

from app.services.thresholds import Threshold, mentions_lateness, parse_threshold, working_days_between


def rule(text: str) -> Threshold:
    t = parse_threshold(text)
    assert t is not None, text
    return t


@pytest.mark.parametrize("text,op,days,working", [
    ("items more than a week late", ">", 7, False),
    ("more than 7 days overdue", ">", 7, False),
    ("over ten days late", ">", 10, False),
    ("greater than 3 days behind", ">", 3, False),
    ("later than two weeks", ">", 14, False),
    ("at least 5 days late", ">=", 5, False),
    ("no less than a fortnight overdue", ">=", 14, False),
    ("7 days or more late", ">=", 7, False),
    ("a minimum of 3 working days late", ">=", 3, True),
    ("within 10 days", "<=", 10, False),
    ("up to a week late", "<=", 7, False),
    ("no more than 5 working days overdue", "<=", 5, True),
    ("3 days or less overdue", "<=", 3, False),
    ("less than 4 days late", "<", 4, False),
    ("under a month late", "<", 30, False),
    ("more than 5 business days late", ">", 5, True),
    ("more than two (2) weeks late", ">", 14, False),
])
def test_operator_words_are_read_correctly(text, op, days, working):
    t = rule(text)
    assert (t.op, t.days, t.working) == (op, days, working)
    assert not t.bare


def test_more_than_a_week_excludes_exactly_seven_days():
    t = rule("more than a week late")
    assert [d for d in (6, 7, 8, 9) if t.qualifies(d)] == [8, 9]
    assert t.min_exclusive == 7


def test_at_least_a_week_includes_exactly_seven_days():
    t = rule("at least a week late")
    assert [d for d in (6, 7, 8) if t.qualifies(d)] == [7, 8]
    assert t.min_exclusive == 6  # the tools only know "more than N": 6 keeps everything the exact rule keeps


def test_upper_bounds_have_no_lower_bound_for_the_tools():
    for text in ("within 10 days", "less than 4 days late"):
        assert rule(text).min_exclusive is None
    assert [d for d in (9, 10, 11) if rule("within 10 days").qualifies(d)] == [9, 10]
    assert [d for d in (3, 4, 5) if rule("less than 4 days late").qualifies(d)] == [3]


def test_no_operator_word_is_read_as_n_or_more_and_says_so():
    t = rule("anything a week late")
    assert (t.op, t.days, t.bare) == (">=", 7, True)
    assert "no 'more than' or 'at least' wording" in t.interpretation.lower()


def test_the_longer_operator_wins_inside_no_more_than():
    t = rule("no more than 7 days late")  # contains "more than" but is an upper bound
    assert t.op == "<="


def test_in_the_past_seven_days_is_not_a_threshold():
    assert parse_threshold("emails received in the past 7 days") is None


def test_a_threshold_unrelated_to_lateness_is_still_parsed_but_the_planner_gates_it():
    assert mentions_lateness("which submittals are late") is True
    assert mentions_lateness("compare the quotations") is False


def test_working_days_skip_weekends():
    friday, next_friday = date(2027, 3, 5), date(2027, 3, 12)
    assert friday.weekday() == 4
    assert working_days_between(friday, next_friday) == 5
    assert working_days_between(friday, date(2027, 3, 7)) == 0  # Saturday and Sunday only
    assert working_days_between(friday, date(2027, 3, 8)) == 1
    assert working_days_between(friday, friday) == 0


def test_working_day_rule_uses_working_days_when_given():
    t = rule("more than 5 working days late")
    assert not t.qualifies(7, working_days=5)  # a calendar week late is exactly 5 working days
    assert t.qualifies(8, working_days=6)
    assert t.min_exclusive == 5  # calendar days >= working days, so this never drops a qualifying item


def test_interpretation_states_the_edge_case_and_units():
    text = rule("more than a week late").interpretation
    assert "NOT included" in text and "7 days" in text and "1 week = 7 days" in text
    assert "IS included" in rule("at least 3 days late").interpretation
    assert "Weekends are skipped" in rule("more than 5 working days late").interpretation


def test_round_trip_through_a_dict_for_step_params():
    t = rule("at least 2 weeks late")
    again = Threshold.from_dict(t.as_dict())
    assert again == t
    assert Threshold.from_dict(None) is None
    assert Threshold.from_dict({"op": "??"}) is None

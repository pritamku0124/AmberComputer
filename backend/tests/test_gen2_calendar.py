"""General rules for ANY project (second round): working calendar, date formats, reply reading, chase drafts, schedule risk.

Everything here is invented data (tests/gen2_world.py and small strings written for these tests). Nothing reads a
project the app was tuned on. Offline: rules mode, no model.
"""
from datetime import date, datetime

import pytest

import gen2_world as G
from accC_world import make_session
from app.services import late, replies, workcal
from app.services.scope import vague_request
from app.services.thresholds import Threshold, parse_threshold
from app.textdates import detect_order, find_dates, locale_order

REF = date(2027, 12, 10)


# ---------------------------------------------------------------- 1. date formats (pure)
@pytest.mark.parametrize("text", ["ships in week 51", "KW 51 delivery", "wk 51/2027", "CW51", "2027-W51",
                                  "calendar week 51, 2027"])
def test_a_week_number_is_a_week_and_its_friday_is_used_and_said(text):
    (f,) = find_dates(text, REF)
    assert f.value == date(2027, 12, 24) and f.period == "week"  # ISO week 51 of 2027 is 20-26 Dec
    assert (f.period_start, f.period_end) == (date(2027, 12, 20), date(2027, 12, 26))
    assert "gave a week, not a day" in f.note


@pytest.mark.parametrize("text,expected", [
    ("by end of month", date(2027, 12, 31)), ("end of the month", date(2027, 12, 31)),
    ("EOM", date(2027, 12, 31)), ("month-end", date(2027, 12, 31)),
    ("end of next month", date(2028, 1, 31)), ("by the end of February 2028", date(2028, 2, 29)),
    ("end of June", date(2028, 6, 30)),
])
def test_end_of_month_is_the_last_day_of_that_month(text, expected):
    (f,) = find_dates(text, REF)
    assert f.value == expected and f.period == "month_end"


@pytest.mark.parametrize("text,expected", [
    ("26-Feb-2027", date(2027, 2, 26)), ("26.Feb.2027", date(2027, 2, 26)), ("26-Feb-27", date(2027, 2, 26)),
    ("Feb 26, 2027", date(2027, 2, 26)), ("26th of February 2027", date(2027, 2, 26)),
    ("26.02.2027", date(2027, 2, 26)), ("26.02.27", date(2027, 2, 26)), ("2027/02/26", date(2027, 2, 26)),
    ("2027-02-26", date(2027, 2, 26)), ("26 Feb '27", date(2027, 2, 26)),
])
def test_the_common_written_forms_are_read(text, expected):
    (f,) = find_dates(text, REF)
    assert f.value == expected and not f.ambiguous


def test_a_day_range_with_a_dash_is_not_read_as_a_two_digit_year():
    got = [f.value for f in find_dates("closed 12 March-14 April 2028", date(2028, 1, 1))]
    assert got == [date(2028, 3, 12), date(2028, 4, 14)]


def test_numeric_dates_follow_the_locale_and_are_flagged_when_nothing_decides():
    (plain,) = find_dates("3/9/2027", REF)
    assert plain.value == date(2027, 9, 3) and plain.ambiguous  # day first by default, flagged
    (us,) = find_dates("3/9/2027", REF, order="mdy")
    assert us.value == date(2027, 3, 9) and not us.ambiguous and "month first" in us.note
    (dotted,) = find_dates("3.9.2027", REF, order="mdy")
    assert dotted.value == date(2027, 9, 3)  # dotted dates are day first everywhere
    assert detect_order("25/12/2027 and 1/1/2028") == "dmy" and detect_order("12/25/2027") == "mdy"
    assert locale_order("Doha, Qatar") == "dmy" and locale_order("Houston, Texas") == "mdy"
    assert locale_order("Site 14") is None


def _mail_reading(text, *, sender="v@vendor.test", locale=None):
    return replies.read_dates(text, date(2027, 3, 1), sender=sender, locale=locale)[0]


def test_an_all_numeric_date_with_no_clue_is_called_ambiguous_and_the_project_locale_settles_it():
    amb = _mail_reading("Ships 04/05/2027.")
    assert amb.ambiguous and amb.value == date(2027, 5, 4) and "two ways" in amb.note
    us = _mail_reading("Ships 04/05/2027.", locale="mdy")
    assert not us.ambiguous and us.value == date(2027, 4, 5) and "project locale" in us.how
    other = _mail_reading("Ships 04/05/2027 and 25/05/2027.", locale="mdy")  # the same email shows day first
    assert other.value == date(2027, 5, 4)
    assert _mail_reading("Ships 04/05/2027.", sender="a@vendor.us").value == date(2027, 4, 5)


# ---------------------------------------------------------------- 2. the working calendar (pure)
def test_working_week_statements_in_many_wordings():
    cases = {
        "Working days: Sun, Mon, Tue, Wed, Thu": (6, 0, 1, 2, 3),
        "Site works Sunday to Thursday": (6, 0, 1, 2, 3),
        "Friday and Saturday are non-working days.": (0, 1, 2, 3, 6),
        "Weekend: Fri-Sat": (0, 1, 2, 3, 6),
        "Working week: Monday to Saturday (Sunday is the weekend).": (0, 1, 2, 3, 4, 5),
        "We run a 6-day week.": (0, 1, 2, 3, 4, 5),
        "Saturdays are working days.": (0, 1, 2, 3, 4, 5),
    }
    for text, want in cases.items():
        assert workcal.parse_workdays(text)[0] == want, text
    assert workcal.parse_workdays("Nothing about days here")[0] is None


def test_holidays_come_from_lines_that_name_a_holiday_ranges_and_a_year_heading():
    text = ("Public holidays 2028:\n1 Jan - New Year\n24-26 March Eid break\n5 May Labour day\n\n"
            "Issued 3 Dec 2027\nPaint inspection 9 May 2028\n")
    days, _ = workcal.parse_holidays(text, date(2027, 12, 10))
    assert days == [date(2028, 1, 1), date(2028, 3, 24), date(2028, 3, 25), date(2028, 3, 26), date(2028, 5, 5)]
    spaced, _ = workcal.parse_holidays("Site closed from 24 Dec 2027 to 27 Dec 2027", date(2027, 12, 1))
    assert spaced == [date(2027, 12, 24), date(2027, 12, 25), date(2027, 12, 26), date(2027, 12, 27)]


def test_working_day_arithmetic_on_a_sunday_to_thursday_week_with_holidays():
    cal = workcal.WorkCalendar((6, 0, 1, 2, 3), frozenset({date(2027, 3, 14), date(2027, 3, 15)}), "test")
    assert cal.week_text == "Sunday to Thursday" and cal.per_week == 5
    assert cal.working_between(date(2027, 3, 2), date(2027, 3, 18)) == 10
    assert workcal.working_between(date(2027, 3, 2), date(2027, 3, 18)) == 12  # Monday to Friday, no holidays
    assert cal.add_working_days(date(2027, 3, 11), 1) == date(2027, 3, 16)  # skips Fri, Sat, and the two holidays
    assert cal.subtract_working_days(date(2027, 3, 16), 1) == date(2027, 3, 11)
    assert cal.last_working_day_of(date(2027, 3, 21), date(2027, 3, 27)) == date(2027, 3, 25)  # Thursday
    six = workcal.WorkCalendar((0, 1, 2, 3, 4, 5))
    assert six.week_text == "Monday to Saturday" and six.working_between(date(2027, 3, 5), date(2027, 3, 12)) == 6


def test_the_default_calendar_says_it_was_assumed():
    text = workcal.DEFAULT_CALENDAR.statement()
    assert "assumed Monday to Friday, no holidays" in text and workcal.DEFAULT_CALENDAR.assumed


@pytest.fixture
def db():
    s = make_session()
    G.build(s)
    return s


def test_the_calendar_is_read_from_a_project_document(db):
    cal = workcal.load_calendar(db, G.PID, G.TODAY)
    assert not cal.assumed and cal.week_text == "Sunday to Thursday"
    assert cal.holidays == {date(2027, 3, 14), date(2027, 3, 15)}  # 14/03 can only be day first
    assert "Site working calendar" in cal.statement() and "2 holidays" in cal.statement()


def test_no_calendar_document_means_monday_to_friday_and_the_report_says_so():
    s = make_session()
    G.build(s, calendar=False)
    cal = workcal.load_calendar(s, G.PID, G.TODAY)
    assert cal.assumed and "assumed Monday to Friday, no holidays" in cal.statement()


def test_a_calendar_setting_wins_over_documents(db):
    from app.models import AppSetting

    db.add(AppSetting(key=f"calendar:{G.PID}", value={"workdays": ["mon", "tue", "wed", "thu", "fri", "sat"],
                                                      "holidays": ["2027-03-16"]}))
    db.flush()
    cal = workcal.load_calendar(db, G.PID, G.TODAY)
    assert cal.week_text == "Monday to Saturday" and cal.holidays == {date(2027, 3, 16)}
    assert "setting" in cal.source


# ---------------------------------------------------------------- 3. working days everywhere a count is made
def test_late_rows_carry_working_days_on_the_project_calendar(db):
    rows = {r["ref"]: r for r in late.late_items(db, G.PID, G.TODAY)}
    assert (rows["SUB-G1"]["days_late"], rows["SUB-G1"]["working_days_late"]) == (16, 10)
    assert rows["SUB-G2"]["working_days_late"] == 11 and rows["PO-G10"]["working_days_late"] == 8
    plain = late.late_items(db, G.PID, G.TODAY, cal=workcal.DEFAULT_CALENDAR)
    assert {r["ref"]: r["working_days_late"] for r in plain}["SUB-G1"] == 12  # the wrong answer without the calendar


def test_more_than_n_working_days_excludes_exactly_n_and_says_so(db):
    cal = workcal.load_calendar(db, G.PID, G.TODAY)
    rule = parse_threshold("more than 10 working days late", late_only=True).with_calendar(cal)
    kept, out = late.select_by_rule(late.late_items(db, G.PID, G.TODAY, cal=cal), rule)
    assert {r["ref"] for r in kept} == {"SUB-G5", "SUB-G2"}
    edge = next(x for x in out if x["ref"] == "SUB-G1")
    assert "exactly 10 working days late, not over 10" in edge["why_left_out"] and edge["edge"]
    assert not next(x for x in out if x["ref"] == "PO-G10")["edge"]


def test_at_least_n_working_days_includes_exactly_n(db):
    cal = workcal.load_calendar(db, G.PID, G.TODAY)
    rule = parse_threshold("at least 10 working days late", late_only=True).with_calendar(cal)
    kept, _ = late.select_by_rule(late.late_items(db, G.PID, G.TODAY, cal=cal), rule)
    assert "SUB-G1" in {r["ref"] for r in kept}


def test_a_working_week_follows_the_calendars_working_days():
    rule = parse_threshold("more than a working week late", late_only=True)
    assert rule.days == 5
    six = rule.with_calendar(workcal.WorkCalendar((0, 1, 2, 3, 4, 5), frozenset(), "x"))
    assert six.days == 6 and Threshold.from_dict(six.as_dict()) == six  # survives the step parameters
    text = six.explain(workcal.WorkCalendar((0, 1, 2, 3, 4, 5), frozenset(), "x"))
    assert "Monday to Saturday" in text and "1 working week = 6 working days" in text
    assert "assumed" in rule.explain(workcal.DEFAULT_CALENDAR) and "Weekends are skipped" in rule.interpretation


def test_items_not_owed_are_listed_with_the_reason(db):
    out = {x["ref"]: x for x in late.excluded_items(db, G.PID, G.TODAY)}
    assert set(out) == {"SUB-G3", "SUB-G4"}
    assert "with the reviewer" in out["SUB-G3"]["reason"] and "not yet due" in out["SUB-G4"]["reason"]
    assert "5 working days" in out["SUB-G4"]["reason"]  # 21, 22, 23, 24 and 25 March on a Sunday to Thursday week


def test_a_row_sentence_names_the_vendor_and_both_counts(db):
    rows = {r["ref"]: r for r in late.late_items(db, G.PID, G.TODAY)}
    r = dict(rows["SUB-G2"], state_text="No earlier contact about this on record.")
    text = late.row_sentence(r)
    assert "owed by Oryx Pumps" in text and "17 days late (11 working days)" in text


# ---------------------------------------------------------------- 4. which item a reply is about
def _vendor(db, key="falcon"):
    from app.models import Vendor

    return db.get(Vendor, f"ven_{key}")


G5 = {"kind": "submittal", "id": "sub_sub-g5", "ref": "SUB-G5", "label": "Valve schedule"}
G1 = {"kind": "submittal", "id": "sub_sub-g1", "ref": "SUB-G1", "label": "Chiller control schematics"}
G2 = {"kind": "submittal", "id": "sub_sub-g2", "ref": "SUB-G2", "label": "Pump curves and data"}
D10 = {"kind": "delivery", "id": "dlv_g10", "ref": "PO-G10", "label": "Pump skids"}


def test_a_reply_about_another_item_is_not_an_answer_and_the_report_says_which(db):
    st = replies.vendor_inbox_state(db, G.PID, _vendor(db), [G5], today=G.TODAY, other_items=[G1])["items"]["sub_sub-g5"]
    assert st["state"] == "replied_other_item" and st["chase"] is True
    assert ("Falcon Controls replied on 12 Mar 2027 but about SUB-G1 Chiller control schematics (a different item), "
            "not SUB-G5 Valve schedule") in st["text"]
    assert st["reply"]["about"] == "SUB-G1 Chiller control schematics"


def test_prior_chase_emails_are_counted_so_the_next_one_is_a_second_reminder(db):
    state = replies.vendor_inbox_state(db, G.PID, _vendor(db), [G5], today=G.TODAY, other_items=[G1])
    assert [e["date"] for e in state["earlier_chases"]] == ["2027-03-08"]
    from app.agents.specialists.communication import chase_round, _intro

    row = {"chase": True, "earlier": state["items"]["sub_sub-g5"]["earlier"], "reply": None, "reminder": None}
    n, earlier = chase_round([row])
    assert n == 2 and earlier[0]["email_id"] == "eml_f_out"
    assert _intro([row]).startswith("This is our second reminder: we first wrote on 8 Mar 2027")
    assert chase_round([{"chase": True, "earlier": []}])[0] == 1


def _inbound(db, body, key="falcon", subject="Update"):
    from app.models import EmailMessage

    v = _vendor(db, key)
    db.add(EmailMessage(project_id=G.PID, vendor_id=v.id, thread_id="thr_t", direction="inbound",
                        from_addr=v.contact_email, to_addr="pm@dune.test", subject=subject, body=body,
                        sent_at=datetime(2027, 3, 16, 10, 0), is_simulated=True))
    db.flush()


def _state(db, items, key="falcon"):
    return replies.vendor_inbox_state(db, G.PID, _vendor(db, key), items, today=G.TODAY)["items"]


def test_ship_date_and_arrival_date_in_one_email_keep_the_arrival(db):
    _inbound(db, "PO-G10 ships on 28 March 2027 and arrives on site on 12 April 2027.", key="oryx")
    st = _state(db, [D10], "oryx")["dlv_g10"]
    assert st["state"] == "replied_firm" and st["reply"]["parsed_date"] == "2027-04-12"


def test_two_unexplained_dates_for_one_item_are_vague_and_nothing_is_applied(db):
    _inbound(db, "PO-G10 will arrive on 12 April 2027. PO-G10 will arrive on 20 April 2027.", key="oryx")
    st = _state(db, [D10], "oryx")["dlv_g10"]
    assert st["state"] == "replied_vague" and st["reply"]["parsed_date"] is None
    assert "two different dates" in st["reply"]["summary"]


def test_a_date_the_vendor_cannot_meet_is_not_a_promise(db):
    _inbound(db, "We cannot ship PO-G10 on 25 March 2027, the mill is closed.", key="oryx")
    st = _state(db, [D10], "oryx")["dlv_g10"]
    assert st["state"] != "replied_firm" and st["chase"] is True


def test_a_week_number_in_a_reply_is_a_dated_promise_and_the_reading_is_stated(db):
    _inbound(db, "PO-G10 will be delivered in week 14.", key="oryx")
    st = _state(db, [D10], "oryx")["dlv_g10"]
    assert st["state"] == "replied_firm" and st["reply"]["parsed_date"] == "2027-04-09"  # Friday of ISO week 14
    assert any("gave a week, not a day" in n for n in st["reply"]["date_notes"])


def test_end_of_the_month_in_a_reply_is_the_last_day_of_the_month_the_email_was_sent(db):
    _inbound(db, "PO-G10 will be delivered by end of month.", key="oryx")
    assert _state(db, [D10], "oryx")["dlv_g10"]["reply"]["parsed_date"] == "2027-03-31"


def test_the_projects_location_settles_a_month_first_date(db):
    from app.models import Project

    db.get(Project, G.PID).location = "Houston, Texas"
    _inbound(db, "PO-G10 will arrive on 04/05/2027.", key="oryx")
    assert _state(db, [D10], "oryx")["dlv_g10"]["reply"]["parsed_date"] == "2027-04-05"


def test_a_gulf_project_reads_the_same_numeric_date_day_first_and_says_so(db):
    _inbound(db, "PO-G10 will arrive on 04/05/2027.", key="oryx")
    st = _state(db, [D10], "oryx")["dlv_g10"]
    assert st["state"] == "replied_firm" and st["reply"]["parsed_date"] == "2027-05-04"
    assert any("project locale" in n for n in st["reply"]["date_notes"])


def test_where_nothing_settles_the_order_the_date_is_ambiguous_and_never_firm(db):
    from app.models import Project

    db.get(Project, G.PID).location = "Site 14"
    _inbound(db, "PO-G10 will arrive on 04/05/2027.", key="oryx")
    st = _state(db, [D10], "oryx")["dlv_g10"]
    assert st["state"] == "replied_vague" and st["reply"]["parsed_date"] is None
    assert "can be read two ways" in st["reply"]["summary"]


# ---------------------------------------------------------------- 5. schedule risk
def test_a_promise_is_followed_past_the_review_time_to_the_activity_and_its_float(db):
    from app import schedule_link

    cal = workcal.load_calendar(db, G.PID, G.TODAY)
    got = schedule_link.check_promise(db, G.PID, "submittal", "sub_sub-g1", date(2027, 3, 30), G.TODAY, cal)
    assert got["review"]["days"] == 5 and got["review"]["working"]
    assert got["approval_date"] == "2027-04-06"  # 5 working days after Tue 30 Mar on a Sunday to Thursday week
    w = got["worst"]
    assert (w["code"], w["gap_days"], w["float_days"], w["float_calendar_days"], w["impact_days"]) == ("G310", 2, 1, 1, 1)
    assert "approval is about 6 Apr 2027" in got["text"] and "float 1 working day (about 1 calendar day)" in got["text"]
    assert "critical" in got["text"]


def test_a_promise_with_no_review_time_says_what_cannot_be_computed(db):
    from app import schedule_link

    got = schedule_link.check_promise(db, G.PID, "submittal", "sub_sub-g2", date(2027, 3, 29), G.TODAY)
    assert got["approval_date"] is None
    assert any("no review time is stated" in c for c in got["cannot_compute"])


def test_a_delivery_promise_lands_against_the_activity_start_and_float(db):
    from app import schedule_link

    got = schedule_link.check_promise(db, G.PID, "delivery", "dlv_g10", date(2027, 4, 4), G.TODAY)
    w = got["worst"]
    assert (w["code"], w["gap_days"], w["float_calendar_days"], w["float_remaining_days"]) == ("G200", 5, 6, 1)
    assert "absorbs it" in got["text"] and got["late_vs_required_days"] == 31


def test_analyse_ranks_by_float_remaining_and_names_review_gaps(db):
    from app import schedule_link

    out = schedule_link.analyse(db, G.PID, G.TODAY)
    assert out["calendar"]["week"] == "Sunday to Thursday" and out["assumptions"][0].startswith("Working calendar used")
    by = {i["ref"]: i for i in out["items"]}
    assert by["SUB-G1"]["review"]["n"] == 5 and by["SUB-G1"]["approval_date"] == "2027-03-25"  # today + 5 working days
    assert by["SUB-G5"]["float_remaining_days"] is None and by["SUB-G5"]["cannot_compute"]
    assert any(x.startswith("no_review_time") and "SUB-G2" in x for x in out["limits"])
    floats = [i["float_remaining_days"] for i in out["items"] if i["float_remaining_days"] is not None]
    assert floats == sorted(floats)  # least float left first
    assert out["items"][-1]["ref"] == "SUB-G5"  # nothing could be tied to it, so it cannot be ranked by float


def test_review_time_is_read_from_a_project_document_when_the_notes_do_not_say(db):
    from app import schedule_link
    from app.models import ProjectDocument

    db.add(ProjectDocument(project_id=G.PID, filename="gen_req.txt", title="General requirements", doc_type="other",
                           content_text="Submittals are reviewed within 14 days of receipt."))
    db.flush()
    hit = schedule_link.review_time(db, G.PID, "", workcal.load_calendar(db, G.PID, G.TODAY))
    assert hit["n"] == 14 and not hit["working"] and "General requirements" in hit["source"]


def test_float_is_calendar_days_and_the_report_says_so_when_there_is_no_calendar():
    from app import schedule_link

    s = make_session()
    G.build(s, calendar=False)
    out = schedule_link.analyse(s, G.PID, G.TODAY)
    assert "assumed Monday to Friday, no holidays" in out["assumptions"][0]
    assert any("no working calendar" in a for a in out["assumptions"])
    top = next(i for i in out["items"] if i["ref"] == "PO-G10")["links"][0]
    assert top["float_calendar_days"] == top["float_days"] == 4


# ---------------------------------------------------------------- 6. vague wording
@pytest.mark.parametrize("text,kind", [("Who is ducking us?", "ducking us"),
                                       ("who's dragging their feet on the site items", "dragging their feet"),
                                       ("What's stuck right now?", "stuck")])
def test_casual_wording_is_read_in_one_sentence(text, kind):
    v = vague_request(text)
    assert v and v["kind"] == kind and v["reading"].count(". ") == 0 and "was read as" in v["reading"]


def test_a_precise_request_has_no_vague_reading():
    assert vague_request("List submittals more than 7 days late") is None


# ---------------------------------------------------------------- 7. whole jobs
@pytest.fixture
def world(frozen_clock, client):
    from app.database import SessionLocal

    frozen_clock.move_to(G.TODAY)
    with SessionLocal() as s:
        G.build(s)
    return G.PID


def run(client, text):
    r = client.post("/api/jobs", json={"project_id": G.PID, "instruction": text})
    assert r.status_code == 201, r.text
    from conftest import job

    return job(client, r.json()["id"])


def step(j, skill):
    return next(s for s in j["steps"] if s["skill"] == skill)


def drafts(client, j):
    return [a for a in client.get("/api/approvals?status=pending").json()
            if a["job_id"] == j["id"] and a["action_type"] == "send_email"]


CHASE = "Chase every vendor with a submittal more than 10 working days late."
LIST = "Which vendors owe submittals more than 10 working days late?"  # no emails: the job completes, so it has a report


def findings_text(j, skill="identify_responsible_vendors") -> str:
    return " ".join(f"{f['label']}: {f['detail']}" for f in step(j, skill)["result"]["findings"])


def test_a_listing_applies_the_project_calendar_and_states_it_once_at_the_top(client, world):
    j = run(client, LIST)
    assert j["status"] == "completed", (j["status"], j["status_message"])
    text = j["final_report"]
    top = text.split("## Results")[0]
    assert "## How Amber read your request" in top
    assert "Working calendar used: Sunday to Thursday, 2 holidays (14 Mar 2027, 15 Mar 2027)" in top
    assert text.count("Working calendar used") == 1  # once, not repeated under Assumptions
    assert "more than 10 working days late (an item exactly 10 working days late is NOT included)" in top
    data = step(j, "identify_responsible_vendors")["result"]["data"]
    refs = {i["ref"] for v in data["vendors"] for i in v["issues"]}
    assert refs == {"SUB-G2", "SUB-G5"}  # SUB-G1 is exactly 10 working days: not over
    unverified = text.split("## Not shown: could not verify")[-1].split("\n## ")[0] if "## Not shown: could not verify" in text else ""
    assert "Working calendar" not in unverified and "SUB-G" not in unverified  # calendar and item lines are backed by evidence


def test_the_report_states_per_item_working_days_calendar_days_and_the_vendor_who_owes_it(client, world):
    text = run(client, LIST)["final_report"]
    line = next(ln for ln in text.splitlines() if "SUB-G2" in ln and "days late" in ln)
    assert "owed by Oryx Pumps" in line and "17 days late (11 working days)" in line
    g5 = next(ln for ln in text.splitlines() if "SUB-G5" in ln and "owed by Falcon Controls" in ln)
    assert "22 days late (14 working days)" in g5
    assert "exactly 10 working days late, not over 10" in text
    assert "Not counted as late (excluded)" in text and "SUB-G3" in text and "with the reviewer" in text
    assert "SUB-G4 Insulation data: not yet due" in text


def test_a_reply_about_a_different_item_is_named_in_the_report(client, world):
    text = run(client, LIST)["final_report"]
    assert "Falcon Controls replied on 12 Mar 2027 but about SUB-G1 Chiller control schematics (a different item)" in text
    assert "Oryx Pumps replied on 14 Mar 2027 but about PO-G10 Pump skids (a different item)" in text


def test_one_draft_per_vendor_a_second_reminder_for_falcon_and_a_first_chase_for_oryx(client, world):
    j = run(client, CHASE)
    assert j["status"] == "waiting_approval", (j["status"], j["status_message"])
    mails = {a["proposed_changes"]["to"]: a["proposed_changes"] for a in drafts(client, j)}
    assert sorted(mails) == ["karim@oryxpumps.test", "reem@falcon-controls.test"]
    falcon, oryx = mails["reem@falcon-controls.test"], mails["karim@oryxpumps.test"]
    assert falcon["subject"].startswith("Second reminder:") and "This is our second reminder" in falcon["body"]
    assert not oryx["subject"].startswith(("Second", "Third")) and "second reminder" not in oryx["body"]
    assert [i["ref"] for i in falcon["items"]] == ["SUB-G5"] and [i["ref"] for i in oryx["items"]] == ["SUB-G2"]
    assert "your reply of 12 Mar 2027 did not cover this item" in falcon["body"]
    assert "10 working days" not in falcon["body"] and "SUB-G1" not in falcon["body"]  # one list, only what is owed


def test_nothing_is_sent_everything_waits_for_approval(client, world):
    from app.database import SessionLocal
    from app.models import EmailMessage
    from sqlalchemy import func, select

    def sent():
        with SessionLocal() as s:
            return s.scalar(select(func.count()).select_from(EmailMessage).where(EmailMessage.project_id == G.PID))

    before = sent()
    j = run(client, CHASE)
    assert sent() == before and j["status"] == "waiting_approval"
    assert drafts(client, j) and all(a["status"] == "pending" for a in drafts(client, j))


def test_a_reply_that_gives_a_date_is_checked_against_the_schedule(client, world):
    j = run(client, "Which vendors owe late submittals or deliveries?")
    text = findings_text(j) + " " + " ".join(step(j, "identify_responsible_vendors")["result"]["recommendations"])
    assert "Oryx Pumps replied on 14 Mar 2027" in text and "committed to 4 Apr 2027" in text
    assert "Schedule check: Promised 4 Apr 2027" in text and "G200 Install chilled water pumps starts 30 Mar 2027" in text
    assert "float 4 working days (about 6 calendar days)" in text and "absorbs it" in text


def test_casual_wording_is_interpreted_in_one_sentence_at_the_top(client, world):
    j = run(client, "Who is ducking us on the site items?")
    text = j["final_report"]
    top = text.split("## Results")[0]
    assert '"ducking us" is casual wording' in top and "was read as" in top
    assert text.count("is casual wording") == 1
    assert "Working calendar used: Sunday to Thursday" in top
    summary = step(j, "identify_responsible_vendors")["result"]["summary"]
    assert "have not gone quiet" in summary  # Falcon and Oryx both replied since our last email


def test_whats_stuck_lists_who_owes_what_without_a_chase(client, world):
    j = run(client, "What's stuck?")
    assert not drafts(client, j) and j["status"] == "completed"
    assert '"stuck" is casual wording' in j["final_report"].split("## Results")[0]


def test_with_no_calendar_the_report_says_monday_to_friday_was_assumed(client, frozen_clock):
    from app.database import SessionLocal

    frozen_clock.move_to(G.TODAY)
    with SessionLocal() as s:
        G.build(s, calendar=False)
    text = run(client, LIST)["final_report"]
    top = text.split("## Results")[0]
    assert "assumed Monday to Friday, no holidays" in top and text.count("assumed Monday to Friday") == 1
    line = next(ln for ln in text.splitlines() if "SUB-G2" in ln and "days late" in ln)
    assert "17 days late (13 working days)" in line  # on a Monday to Friday week there are 13, not the Gulf 11


def test_a_late_item_report_ranks_schedule_risk_and_names_the_activity(client, world):
    j = run(client, "Which late submittals and deliveries put the schedule at risk? Identify the risks.")
    assert j["status"] == "waiting_input"  # Amber is only 55% sure and says so; a person tells it to continue
    from conftest import answer_questions
    j = answer_questions(client, j["id"])
    risks = step(j, "assess_risks")["result"]["data"]["risks"]
    assert risks and all("float_remaining_days" in r for r in risks)
    assert "Working calendar used: Sunday to Thursday" in j["final_report"].split("## Results")[0]
    assert "G310" in j["final_report"] and "float" in j["final_report"]
    floats = [r["float_remaining_days"] for r in risks if r["float_remaining_days"] is not None]
    assert floats == sorted(floats) or len({r["score"] for r in risks}) > 1  # ties on score are ranked by float left

"""Accuracy work package C: the general checks, on an invented project (tests/accC_world.py).

These tests use an in-memory database and a fixed "today", so they are fast and every date can be checked by hand.
"""
from datetime import date

import pytest

from accC_world import PID, TODAY, build, make_session


@pytest.fixture
def db():
    s = build(make_session())
    yield s
    s.close()


@pytest.fixture
def db_nologic():
    s = build(make_session(), logic=False)
    yield s
    s.close()


# ---------------------------------------------------------------- dates written by people
@pytest.mark.parametrize("text,expected", [
    ("by Fri 26th February", date(2027, 2, 26)),   # the weekday fixes the year (26 Feb 2027 is a Friday)
    ("5th March 2027", date(2027, 3, 5)),
    ("26/02/2027", date(2027, 2, 26)),
    ("2027-03-05", date(2027, 3, 5)),
    ("due Mar 5", date(2027, 3, 5)),                # no year, no weekday: the year nearest the reference date
    ("Fri, 26 Feb 2027", date(2027, 2, 26)),
    ("w/c 8 March", date(2027, 3, 12)),             # a week commencing date ends on the Friday of that week
    ("raised 3 Feb, due by 26 Feb", date(2027, 2, 26)),  # the cued date wins over the earlier one
    ("27.02.27", date(2027, 2, 27)),
])
def test_textdates_reads_the_formats_people_write(text, expected):
    from app.textdates import deadline_of

    got = deadline_of(text, date(2026, 12, 10))
    assert got is not None and got.value == expected, text


def test_textdates_flags_what_it_had_to_decide():
    from app.textdates import find_dates

    one = find_dates("5/3/2027", date(2026, 12, 10))[0]
    assert one.value == date(2027, 3, 5) and one.ambiguous and "day first" in one.note  # 5 March, flagged
    assert not find_dates("26/02/2027", date(2026, 12, 10))[0].ambiguous  # 26 can only be a day
    wrong = find_dates("Wed 26th Feb", date(2026, 12, 10))[0]  # 26 Feb is never a Wednesday near this date
    assert wrong.value == date(2027, 2, 26) and "weekday" in wrong.note
    assert find_dates("no dates here, only 12 pallets and 4 units", date(2026, 12, 10)) == []


def test_textdates_source_has_no_long_dashes():
    import app.textdates as mod

    src = open(mod.__file__, encoding="utf-8").read()
    assert "\u2013" not in src and "\u2014" not in src


# ---------------------------------------------------------------- 1. late items -> the activities they feed
def test_late_delivery_is_tied_to_its_activity_with_gap_float_and_effect(db):
    from app import schedule_link

    out = schedule_link.analyse(db, PID, TODAY)
    bus = next(i for i in out["items"] if i["ref"] == "PO-7001")
    lk = bus["links"][0]
    assert (lk["code"], lk["method"], lk["is_critical"], lk["float_days"]) == ("B2010", "record link", True, 3)
    assert lk["start_date"] == "2027-02-20" and bus["expected_date"] == "2027-03-12"
    assert (lk["gap_days"], lk["impact_days"]) == (20, 17)
    assert bus["headline"].startswith("PO-7001 Busway risers arrives 12 Mar 2027, 20 days after B2010 Install busway "
                                      "risers starts (20 Feb 2027); float 3, so the critical path slips about 17 days")
    assert bus["on_critical_path"] and bus["rank"] == 1, "the critical item is ranked first"


def test_late_submittal_feeds_a_non_critical_activity_whose_successor_is_hit(db):
    from app import schedule_link

    out = schedule_link.analyse(db, PID, TODAY)
    sub = next(i for i in out["items"] if i["ref"] == "SUB-C1")
    lk = sub["links"][0]
    assert lk["code"] == "B2020" and lk["method"] == "stated in text" and not lk["is_critical"]
    assert (lk["gap_days"], lk["float_days"], lk["impact_days"]) == (8, 5, 3)  # promised 5 Mar vs B2020 start 25 Feb
    nxt = lk["successors"][0]
    assert nxt["code"] == "B2030" and nxt["shift_days"] == 8 and nxt["exceeds_float"] and nxt["float_days"] == 2
    assert "Its successor B2030 Fit cladding panels moves 8 days, past its float of 2" in sub["headline"]
    # float-aware, in working days of the (assumed Mon-Fri) calendar: B2030 is recorded as finishing on a Saturday,
    # so moved 6 working days it ends Mon 19 Apr and the handover starts Tue 20 Apr, 8 calendar days late
    assert lk["end_delay_days"] == 8
    assert sub["waiting_on"] == "Pennine Fabrication"


def test_items_are_ranked_by_impact_and_unlinked_ones_come_last(db):
    from app import schedule_link

    out = schedule_link.analyse(db, PID, TODAY)
    refs = [i["ref"] for i in out["items"]]
    assert refs[:2] == ["PO-7001", "SUB-C1"] and refs[-1] == "SUB-C2"
    assert [i["rank"] for i in out["items"]] == list(range(1, len(refs) + 1))
    assert out["unlinked"] == ["SUB-C2"]
    assert any(x.startswith("unlinked_items") and "SUB-C2" in x for x in out["limits"])
    sub = next(i for i in out["items"] if i["ref"] == "SUB-C2")
    assert "cannot be stated" in sub["headline"] and not sub["linked"]


def test_name_matches_are_labelled_and_never_outrank_a_firm_link(db):
    from app import schedule_link

    out = schedule_link.analyse(db, PID, TODAY)
    panels = next(i for i in out["items"] if i["ref"] == "PO-7002")
    assert panels["links"][0]["code"] == "B2030" and panels["links"][0]["method"] == "name match"
    assert "matched by name, please confirm" in panels["headline"]
    assert any(x.startswith("name_match_only") and "PO-7002" in x for x in out["limits"])
    # a late item the record links firmly is not diluted by a name match to a second activity
    bus = next(i for i in out["items"] if i["ref"] == "PO-7001")
    assert [lk["code"] for lk in bus["links"]] == ["B2010"]


def test_no_logic_links_is_said_plainly_and_no_end_date_effect_is_invented(db_nologic):
    from app import schedule_link

    out = schedule_link.analyse(db_nologic, PID, TODAY)
    assert not out["has_logic"] and any(x.startswith("no_logic_links") for x in out["limits"])
    sub = next(i for i in out["items"] if i["ref"] == "SUB-C1")
    assert sub["links"][0]["successors"] == [] and "cannot be computed" in sub["headline"]
    assert "end date slips" not in sub["headline"]
    bus = next(i for i in out["items"] if i["ref"] == "PO-7001")  # a critical activity: the float arithmetic still holds
    assert bus["links"][0]["impact_days"] == 17


def test_no_schedule_at_all_is_a_limit_not_a_guess():
    from app import schedule_link
    from accC_world import make_session

    s = make_session()
    from app.models import Project, Submittal, Vendor
    s.add(Project(id="p", name="x", code="X"))
    s.add(Vendor(id="v", project_id="p", name="Acme", trade="t"))
    s.add(Submittal(project_id="p", vendor_id="v", number="S-1", title="Drawings", status="not_submitted",
                    required_by=date(2027, 1, 1)))
    s.commit()
    out = schedule_link.analyse(s, "p", TODAY)
    assert out["limits"][0].startswith("no_schedule") and out["items"][0]["linked"] is False


def test_an_item_whose_activity_already_started_is_not_called_a_delay(db):
    from app import schedule_link
    from app.models import ScheduleActivity

    db.query(ScheduleActivity).filter_by(activity_code="B2010").update({"percent_complete": 40})
    db.commit()
    bus = next(i for i in schedule_link.analyse(db, PID, TODAY)["items"] if i["ref"] == "PO-7001")
    assert "already started (40% complete)" in bus["headline"]


# ---------------------------------------------------------------- 3. delivery details: part deliveries, promised dates
def test_part_delivery_quantities_and_balance_date_come_from_the_notes(db):
    from app import schedule_link

    out = schedule_link.analyse(db, PID, TODAY)
    clad = next(i for i in out["items"] if i["ref"] == "PO-7002")
    det = clad["details"]
    assert (det["delivered_qty"], det["total_qty"], det["balance_qty"], det["unit"]) == (2, 16, 14, "pallets")
    assert det["balance_date"] == "2027-03-05" and clad["expected_date"] == "2027-03-05" and clad["arrival_known"]
    assert "Part delivery: 2 of 16 pallets delivered, balance of 14 pallets due 5 Mar 2027" in clad["headline"]
    assert clad["planned_date"] == "2027-02-05" and clad["slip_days"] == 28  # original vs promised, from the record


def test_a_delivery_marked_delivered_but_part_is_still_listed_for_its_balance(db):
    from app import schedule_link

    trim = next(i for i in schedule_link.analyse(db, PID, TODAY)["items"] if i["ref"] == "PO-7003")
    assert trim["partial"] and trim["details"]["delivered_qty"] == 40 and trim["details"]["balance_qty"] == 60
    assert trim["details"]["unit"] == "metres" and trim["expected_date"] == "2027-02-26"
    assert "Part delivery: 40 of 100 metres delivered, balance of 60 metres due 26 Feb 2027" in trim["headline"]
    ids = [i["id"] for i in schedule_link.late_items(db, PID, TODAY)]
    assert "dlv_glaze" not in ids, "a delivery on time and complete is never listed"


@pytest.mark.parametrize("notes,delivered,balance,unit,balance_date", [
    ("Part delivery. 4 pallets short, balance promised 15/03/2027.", None, 4, "pallets", "2027-03-15"),
    ("Delivered 2 pallets, remaining 14 pallets to follow", 2, 14, "pallets", None),
    ("12 units still to come, expected Fri 26th Feb", None, 12, "units", "2027-02-26"),
    ("1,200 of 5,000 bricks delivered; rest on 20 March 2027", 1200, 3800, "bricks", "2027-03-20"),
])
def test_delivery_notes_in_other_words(notes, delivered, balance, unit, balance_date):
    from app.schedule_link import delivery_details

    det = delivery_details(notes, date(2027, 2, 1), None, date(2027, 2, 10))
    assert det["partial"] and det["delivered_qty"] == delivered and det["balance_qty"] == balance
    assert det["unit"] == unit and det["balance_date"] == balance_date


def test_a_date_in_the_notes_is_not_mistaken_for_a_quantity():
    from app.schedule_link import delivery_details

    det = delivery_details("Balance 12 March, vendor to confirm.", date(2027, 2, 1), None, date(2027, 2, 10))
    assert not det["partial"] and det["balance_qty"] is None  # no quantity was written, none is made up
    assert not delivery_details("Fan motor shortage at the factory.", None, None, date(2027, 2, 10))["partial"]


def test_record_and_notes_that_disagree_are_both_shown(db):
    from app import schedule_link
    from app.models import DeliveryRecord

    db.query(DeliveryRecord).filter_by(id="dlv_clad").update({"revised_date": date(2027, 3, 20)})
    db.commit()
    clad = next(i for i in schedule_link.analyse(db, PID, TODAY)["items"] if i["ref"] == "PO-7002")
    assert clad["expected_date"] == "2027-03-20"  # the later date is used
    assert "5 Mar 2027" in clad["date_conflict"] and "20 Mar 2027" in clad["date_conflict"]


# ---------------------------------------------------------------- 7. totals
def test_totals_by_vendor_never_mix_currencies(db):
    from app import project_checks

    t = project_checks.po_totals(db, PID)
    by = {(r["vendor"], r["currency"]): r["total"] for r in t["by_vendor"]}
    assert by == {("Coralfield Systems", "USD"): 120_000.0, ("Pennine Fabrication", "USD"): 95_500.5,
                  ("Delta Glazing", "EUR"): 60_000.0}  # the cancelled EUR order is left out
    assert t["overall"] == {"EUR": {"total": 60_000.0, "po_count": 1}, "USD": {"total": 215_500.5, "po_count": 3}}
    assert t["combined_total"] is None and any(x.startswith("mixed_currencies") for x in t["limits"])
    assert [e["po_number"] for e in t["excluded"]] == ["PO-7005"]
    lines = project_checks.totals_lines(t)
    assert "Overall committed in USD: USD 215,500.50 (3 POs)" in lines


def test_one_currency_gives_a_single_overall_figure_and_unknown_currency_stays_apart(db):
    from app import project_checks
    from app.models import PurchaseOrder

    db.query(PurchaseOrder).filter_by(po_number="PO-7004").update({"currency": ""})
    db.commit()
    t = project_checks.po_totals(db, PID)
    assert "UNSPECIFIED" in t["overall"] and any(x.startswith("currency_missing") for x in t["limits"])
    db.query(PurchaseOrder).filter(PurchaseOrder.currency != "USD").update({"currency": "USD"})
    db.commit()
    t = project_checks.po_totals(db, PID)
    assert t["currencies"] == ["USD"] and t["combined_total"] == 275_500.5 and not t["limits"]


# ---------------------------------------------------------------- 2. honest limits
def test_data_gaps_names_what_the_records_cannot_answer(db_nologic):
    from app import project_checks

    codes = lambda q: {g["code"] for g in project_checks.data_gaps(db_nologic, PID, q)}  # noqa: E731
    assert "no_logic_links" in codes("When will the project complete?")
    assert "no_budget_figure" in codes("Are we within budget on the glazing package?")
    assert "no_spec_for_package" in codes("Does the glazing quotation comply with the spec?")
    assert codes("Who is the busway vendor?") == set()  # nothing asked that the records cannot answer
    gap = next(g for g in project_checks.data_gaps(db_nologic, PID, "within budget?") if g["code"] == "no_budget_figure")
    assert "budget" in gap["needs"] and "spend cannot be compared" in gap["message"]


def test_a_budget_in_a_document_is_found_and_no_gap_is_reported(db):
    from app import project_checks
    from app.models import ProjectDocument

    db.add(ProjectDocument(project_id=PID, filename="brief.txt", title="Project brief", doc_type="report",
                           content_text="The budget for the glazing package is EUR 70,000 including fixings."))
    db.commit()
    assert not [g for g in project_checks.data_gaps(db, PID, "are we within budget?") if g["code"] == "no_budget_figure"]


def test_named_records_report_references_that_do_not_exist(db):
    from app import project_checks

    out = project_checks.named_records(db, PID, "What is the status of PO-7001, SUB-C1, B2010, PO-9999 and B2099?")
    assert {r["label"].split()[0] for r in out["found"]} == {"PO-7001", "SUB-C1", "B2010"}
    assert out["not_found"] == ["PO-9999", "B2099"]


def test_coverage_lists_only_plain_facts(db):
    from app import project_checks

    from app.models import PurchaseOrder

    assert project_checks.coverage(db, PID)["pos_without_delivery_record"] == []
    db.add(PurchaseOrder(id="po_new", project_id=PID, vendor_id="ven_delta", po_number="PO-7009", description="Seals",
                         amount=10, currency="EUR", status="issued", issued_on=date(2027, 2, 1)))
    db.commit()
    c = project_checks.coverage(db, PID)
    assert [p["po_number"] for p in c["pos_without_delivery_record"]] == ["PO-7009"]  # a cancelled PO is not listed
    assert {s["number"] for s in c["submittals_without_vendor"]} == set()
    assert "dlv_clad" in {d["id"] for d in c["open_deliveries_not_in_schedule"]}


# ---------------------------------------------------------------- 4. meeting actions
MINUTES = """Harbour Annex progress meeting no. 12
Date: 3 February 2027
No | Action | Owner | Due | Status
1 | Submit the cladding rail shop drawings to the register | Pennine Fabrication | by Fri 26th February | Open
2 | Confirm the crane booking for the riser lift | Site team | 5th March 2027 |
3 | Issue the RFI response on slab thickness | A. Khan | 10/02/2027 |
4 | Update the risk register | PM | 31/01/2027 | Closed
5 | Order the spare fixings | Procurement | 01/02/2027 | Not complete
6 | Review the sealant test programme | Delta Glazing | ASAP |
"""


def test_action_table_is_read_with_mixed_date_formats():
    from app.meeting_actions import read_actions

    r = read_actions(MINUTES, TODAY)
    assert r["meeting_date"] == "2027-02-03"
    got = {x["number"]: (x["owner"], x["due_date"], x["log_status"]) for x in r["rows"]}
    assert got == {"1": ("Pennine Fabrication", "2027-02-26", "Open"), "2": ("Site team", "2027-03-05", ""),
                   "3": ("A. Khan", "2027-02-10", ""), "4": ("PM", "2027-01-31", "Closed"),
                   "5": ("Procurement", "2027-02-01", "Not complete"), "6": ("Delta Glazing", None, "")}
    assert next(x for x in r["rows"] if x["number"] == "6")["due_text"] == "ASAP"  # shown as written, not guessed


def test_actions_are_classified_against_today_and_done_needs_evidence(db):
    from app.meeting_actions import classify, completion_evidence, read_actions

    rows = read_actions(MINUTES, TODAY)["rows"]
    since = date(2027, 2, 3)
    status = {}
    for r in rows:
        status[r["number"]] = classify(r, TODAY, completion_evidence(db, PID, r, since))
    assert status["1"]["status"] == "done"  # the vendor's own email says it was submitted
    assert status["1"]["evidence"]["type"] == "email" and "submitted the cladding rail" in status["1"]["evidence"]["quote"]
    assert status["2"]["status"] == "future" and status["2"]["days_until"] == 23
    assert status["3"]["status"] == "due today"
    assert status["4"]["status"] == "done" and "Closed" in status["4"]["why"]  # the log says so
    assert status["5"]["status"] == "overdue" and status["5"]["days_overdue"] == 9  # "Not complete" is not done
    assert status["6"]["status"] == "no date"


def test_a_request_or_a_promise_is_not_proof_that_an_action_was_done(db):
    from app.meeting_actions import completion_evidence
    from app.models import EmailMessage
    from datetime import datetime

    action = {"action": "Confirm the crane booking for the riser lift", "number": "2"}
    db.add(EmailMessage(id="eml_ask", project_id=PID, vendor_id=None, thread_id="t9", direction="inbound",
                        from_addr="x@y.example", to_addr="pm@site.example", subject="Crane booking riser lift",
                        body="Please confirm the crane booking for the riser lift. We will confirm once the hire "
                             "company replies.", sent_at=datetime(2027, 2, 9, 8, 0)))
    db.commit()
    assert completion_evidence(db, PID, action, date(2027, 2, 3)) is None
    db.add(EmailMessage(id="eml_done", project_id=PID, vendor_id=None, thread_id="t9", direction="inbound",
                        from_addr="x@y.example", to_addr="pm@site.example", subject="Crane booking riser lift",
                        body="The hire company has confirmed the crane booking for the riser lift on 4 March.",
                        sent_at=datetime(2027, 2, 9, 10, 0)))
    db.commit()
    ev = completion_evidence(db, PID, action, date(2027, 2, 3))
    assert ev and ev["id"] == "eml_done"
    assert completion_evidence(db, PID, action, date(2027, 2, 10)) is None, "an email from before the meeting is no proof"


def test_a_record_the_action_names_is_evidence_only_if_it_changed_after_the_meeting(db):
    from app.meeting_actions import completion_evidence
    from app.models import Submittal

    action = {"action": "Resubmit SUB-C2 sealant reports", "number": "7"}
    assert completion_evidence(db, PID, action, date(2027, 2, 3)) is None  # still not_submitted
    db.query(Submittal).filter_by(number="SUB-C2").update({"status": "submitted", "submitted_on": date(2027, 2, 9)})
    db.commit()
    ev = completion_evidence(db, PID, action, date(2027, 2, 3))
    assert ev and ev["type"] == "submittal" and "SUB-C2 is submitted" in ev["label"]
    db.query(Submittal).filter_by(number="SUB-C2").update({"submitted_on": date(2027, 1, 20)})
    db.commit()
    assert completion_evidence(db, PID, action, date(2027, 2, 3)) is None  # sent before the meeting: not this action


def test_numbered_lines_from_a_pdf_are_read_too_and_unread_lines_are_reported():
    from app.meeting_actions import read_actions

    text = ("[Page 1]\nMinutes of meeting held on 3 February 2027\n"
            "1 Submit revised layout drawings, J. Smith, by Fri 26th February\n"
            "2 Confirm crane booking - Site team - 5th March 2027\n"
            "3 Carry out the sealant survey 12/03/2027 Contractor Ltd\n"
            "4 Agree the access arrangements with the neighbour\n")
    r = read_actions(text, TODAY, ["Contractor Ltd"])
    got = {x["number"]: (x["owner"], x["due_date"], x["action"]) for x in r["rows"]}
    assert got["1"] == ("J. Smith", "2027-02-26", "Submit revised layout drawings")
    assert got["2"][:2] == ("Site team", "2027-03-05")
    assert got["3"] == ("Contractor Ltd", "2027-03-12", "Carry out the sealant survey")
    assert [x for x in r["rows"] if x["number"] == "3"][0]["due_ambiguous"]  # 12/03 could be 3 December: flagged
    assert r["unreadable"] == ["4 Agree the access arrangements with the neighbour"]


def test_actions_report_from_a_real_docx_table(db, tmp_path):
    import docx

    from app import meeting_actions
    from app.models import ProjectDocument
    from app.services.documents import extract

    d = docx.Document()
    d.add_paragraph("Harbour Annex progress meeting")
    d.add_paragraph("Date: 3 February 2027")
    t = d.add_table(rows=1, cols=5)
    for c, h in zip(t.rows[0].cells, ("No", "Action", "Owner", "Due", "Status")):
        c.text = h
    for row in (("1", "Submit the cladding rail shop drawings to the register", "Pennine Fabrication",
                 "by Fri 26th February", "Open"),
                ("2", "Confirm the crane booking for the riser lift", "Site team", "5th March 2027", ""),
                ("3", "Order the spare fixings", "Procurement", "01/02/2027", "")):
        cells = t.add_row().cells
        for c, v in zip(cells, row):
            c.text = v
    path = tmp_path / "Meeting_12_Minutes.docx"
    d.save(str(path))
    text, _ = extract(path)
    db.add(ProjectDocument(id="doc_min", project_id=PID, filename=path.name, title="Meeting 12 minutes",
                           doc_type="report", file_format="docx", content_text=text))
    db.commit()
    rep = meeting_actions.actions_report(db, PID, "", TODAY)
    by = {r["number"]: r["status"] for r in rep["rows"]}
    assert by == {"1": "done", "2": "future", "3": "overdue"}
    assert rep["counts"]["overdue"] == 1 and rep["rows"][0]["status"] == "overdue"  # worst first
    table = meeting_actions.table_of(rep["rows"])
    assert table["columns"] == ["No", "Action", "Owner", "Due", "Status", "Evidence"]
    assert ["3", "Order the spare fixings", "Procurement", "1 Feb 2027", "overdue (9 days)", "-"] in table["rows"]


def test_no_minutes_in_the_project_is_a_limit_not_an_empty_table(db):
    from app import meeting_actions

    rep = meeting_actions.actions_report(db, PID, "", TODAY)
    assert rep["rows"] == [] and rep["limits"][0].startswith("no_action_document")


# ---------------------------------------------------------------- 5. the briefing
def _add_pending(db):
    from app.models import ApprovalRequest, ClarificationRequest, Job, JobPlan, JobStep

    db.add(Job(id="job_b", project_id=PID, title="t", instruction="i"))
    db.add(JobPlan(id="pln_b", job_id="job_b"))
    db.add(JobStep(id="stp_b", job_id="job_b", plan_id="pln_b", order_index=0, title="s", skill="x"))
    db.add(ApprovalRequest(id="apr_b", job_id="job_b", project_id=PID, action_type="send_email",
                           title="Send follow-up to Pennine Fabrication", description="d", reason="r", target="t",
                           idempotency_key="k1"))
    db.add(ClarificationRequest(id="clr_b", job_id="job_b", step_id="stp_b", question="Which glazing bid do you prefer?",
                                confidence=0.5, threshold=0.6))
    db.commit()


def test_briefing_is_short_and_puts_decisions_first(db):
    from app import briefing

    _add_pending(db)
    b = briefing.briefing(db, PID, TODAY, days=7)
    keys = [s["key"] for s in b["sections"]]
    assert keys[:3] == ["decisions", "suspicious", "decisions_due"], keys
    assert keys.index("deadlines") < keys.index("late_submittals") < keys.index("deliveries")
    assert all(len(s["items"]) <= briefing.TOP for s in b["sections"])
    dec = b["sections"][0]
    assert dec["count"] == 2 and "Send follow-up to Pennine Fabrication" in dec["lines"][0]
    sus = b["sections"][1]
    assert sus["items"][0]["id"] == "eml_bad" and "bank" in " ".join(sus["items"][0]["reasons"]).lower()
    assert all(i["id"] != "eml_ok" for i in sus["items"]), "an email from the contact on record is not flagged"
    assert b["needs_decision"] == 3
    quote = next(s for s in b["sections"] if s["key"] == "decisions_due")
    assert "DG-31" in quote["lines"][0] and "14 Feb 2027" in quote["lines"][0]


def test_briefing_says_who_is_waiting_on_whom_and_which_deliveries_threaten_work(db):
    from app import briefing

    b = briefing.briefing(db, PID, TODAY, days=7)
    subs = next(s for s in b["sections"] if s["key"] == "late_submittals")
    line = next(x for x in subs["lines"] if x.startswith("Pennine Fabrication owes SUB-C1"))
    assert "B2020 Fix cladding rails (starts 25 Feb 2027) is waiting on it" in line
    assert any("no schedule activity could be tied to it" in x for x in subs["lines"])  # SUB-C2: said, not hidden
    threat = next(s for s in b["sections"] if s["key"] == "deliveries")
    assert threat["lines"][0].startswith("PO-7001 Busway risers arrives 12 Mar 2027, 20 days after B2010")
    dead = next(s for s in b["sections"] if s["key"] == "deadlines")
    assert any("PO-7004 Glazing units is expected on 13 Feb 2027" in x for x in dead["lines"])
    assert not any("SUB-C4" in x for x in dead["lines"])  # due 1 Mar: outside the week
    assert b["limits"], "limits are carried into the briefing"


def test_briefing_with_nothing_to_report_says_so():
    from app import briefing
    from app.models import Project

    s = make_session()
    s.add(Project(id="empty", name="Empty", code="E"))
    s.commit()
    b = briefing.briefing(s, "empty", TODAY)
    assert b["sections"] == [] and [x for x in b["limits"] if x.startswith("nothing_flagged")]


def test_inbox_triage_is_used_when_it_exists_and_never_hides_the_built_in_checks(db, monkeypatch):
    import sys
    import types

    from app import briefing

    fake = types.ModuleType("app.services.replies")
    seen = {}

    def triage_inbox(db_, project_id):
        seen["called"] = project_id
        return [{"id": "eml_ok", "vendor": "Pennine Fabrication", "class": "payment_change_request",
                 "reason": "asks to change payee", "date": "2027-03-01", "safe_next_step": "call the vendor on the number on file",
                 "subject": "Cladding rail drawings", "from": "tomas@pennine.example"},
                {"id": "eml_other", "vendor": "x", "class": "delay_notice", "reason": "late", "subject": "s"}]

    fake.triage_inbox = triage_inbox
    monkeypatch.setitem(sys.modules, "app.services.replies", fake)
    import app.services
    monkeypatch.setattr(app.services, "replies", fake, raising=False)
    sus = briefing.suspicious_emails(db, PID)
    ids = {x["id"] for x in sus}
    assert seen["called"] == PID and ids == {"eml_ok", "eml_bad"}  # the triage's flag and the built-in flag, not the delay notice
    ok = next(x for x in sus if x["id"] == "eml_ok")
    assert ok["source"].startswith("inbox triage") and ok["next_step"] == "call the vendor on the number on file"

    def broken(db_, project_id):
        raise RuntimeError("boom")

    fake.triage_inbox = broken
    assert {x["id"] for x in briefing.suspicious_emails(db, PID)} == {"eml_bad"}  # the built-in checks still run

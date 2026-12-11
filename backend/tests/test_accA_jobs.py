"""Accuracy A, through the whole job pipeline on a made-up project (tests/acca_world.py).

Offline, rules mode (no model). Items 1-4 and 6-7 of the weakness list: exact thresholds, a chase that reads the
inbox first, a per-item report, a question instead of a guess, record coverage, the approval statement.
"""
import re

import pytest
from sqlalchemy import select

import acca_world as W
from conftest import approve_all, job, pending_approvals


@pytest.fixture
def world(client):
    from app.database import SessionLocal

    with SessionLocal() as db:
        return W.build(db)


def run(client, text: str, **extra) -> dict:
    r = client.post("/api/jobs", json={"project_id": W.PID, "instruction": text, **extra})
    assert r.status_code == 201, r.text
    return job(client, r.json()["id"])


def step(j: dict, skill: str) -> dict:
    return next(s for s in j["steps"] if s["skill"] == skill)


def data(j: dict, skill: str) -> dict:
    return (step(j, skill).get("result") or {}).get("data", {})


def report(j: dict) -> str:
    return j.get("final_report") or ""


def finish(client, j: dict) -> dict:
    """Approve everything, then let simulated days pass until the vendors have replied or timed out."""
    from datetime import datetime, timedelta, timezone

    from app.database import SessionLocal
    from app.simulation.scheduler import tick

    t0 = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
    client.put("/api/settings/simulation", json={"seconds_per_day": 60})
    with SessionLocal() as db:
        tick(db, t0)
    for day in (0, 3, 8, 14, 20):
        approve_all(client, j["id"])
        with SessionLocal() as db:
            tick(db, t0 + timedelta(seconds=day * 60))
    approve_all(client, j["id"])
    return job(client, j["id"])


def drafts(client, j: dict) -> list[dict]:
    return [a for a in client.get("/api/approvals?status=pending").json()
            if a["job_id"] == j["id"] and a["action_type"] == "send_email"]


# ---------------------------------------------------------------- 1. exact thresholds
def test_more_than_a_week_late_excludes_the_item_exactly_seven_days_late(client, world):
    j = run(client, "List the submittals that are more than a week late.")
    refs = {i["number"] for i in data(j, "find_overdue_submittals")["overdue"]}
    assert "SUB-802" in refs and "SUB-801" not in refs  # 8 days in, exactly 7 days out
    assert "SUB-851" not in refs  # 3 days late
    assert any("exactly 7 calendar days late is NOT included" in c for c in j["plan"]["constraints"])
    assert "more than 7 calendar days late" in report(j)  # the reading is stated in the report itself


def test_at_least_a_week_includes_exactly_seven_days(client, world):
    j = run(client, "List the submittals that are at least 7 days late.")
    refs = {i["number"] for i in data(j, "find_overdue_submittals")["overdue"]}
    assert {"SUB-801", "SUB-802"} <= refs and "SUB-851" not in refs
    assert any("IS included" in c for c in j["plan"]["constraints"])


def test_within_and_working_day_rules_are_applied_by_the_ledger(client, world):
    j = run(client, "Which submittals are within 10 days late?")
    got = data(j, "check_late_items")
    refs = {r["ref"] for r in got["items"]}
    assert refs == {"SUB-801", "SUB-802", "SUB-851"}  # 7, 8 and 3 days late; the 12 day one is out
    assert got["threshold"]["op"] == "<=" and got["threshold"]["days"] == 10
    assert "10 calendar days late or fewer" in " ".join(step(j, "check_late_items")["result"]["assumptions"])


def test_slipped_by_more_than_ten_days_excludes_a_slip_of_exactly_ten(client, world):
    j = run(client, "Which delayed deliveries have slipped by more than 10 days?")
    got = data(j, "check_late_items")
    assert got["result_ids"] == ["dlv_b"]  # 18 days; the other slipped exactly 10
    assert any("exactly 10" in x["why_left_out"] for x in got["left_out"])
    assert "exactly 10 days late" in report(j)  # the edge case is visible in the report, not only in the data


# ---------------------------------------------------------------- 2 and 3. chase reads the inbox, report is per item
def _chase(client, text="Chase every vendor with a submittal more than a week late."):
    j = run(client, text)
    assert j["status"] == "waiting_approval", (j["status"], j["status_message"])
    return j


def test_chase_does_not_cold_chase_a_vendor_who_already_gave_a_firm_date(client, world):
    j = _chase(client)
    to = {a["proposed_changes"]["to"] for a in drafts(client, j)}
    assert "priya@delta.test" not in to  # Delta replied with a firm date
    assert "lena@quill.test" not in to  # Quill promised part of it
    rep = data(j, "identify_responsible_vendors")
    delta = next(v for v in rep["vendors"] if v["id"] == "ven_delta")
    assert delta["skip_draft"] and delta["answered"][0]["state"] == "replied_firm"
    recs = " ".join(step(j, "identify_responsible_vendors")["result"]["recommendations"])
    assert re.search(r"Delta Controls replied on \d+ \w{3} \d{4}: committed to \d+ \w{3} \d{4}", recs)


def test_chase_drafts_for_vague_unanswered_and_other_item_vendors_one_each_to_the_record_contact(client, world):
    j = _chase(client)
    mails = drafts(client, j)
    to = [a["proposed_changes"]["to"] for a in mails]
    assert sorted(to) == ["aiko@tern.test", "omar@marlow.test", "sam@nimbus.test", "tomas@kestrel.test"]
    assert len(to) == len(set(to))  # one draft per vendor
    by = {a["proposed_changes"]["to"]: a["proposed_changes"]["body"] for a in mails}
    assert "no firm date" in by["omar@marlow.test"]  # a targeted ask, not a cold chase
    assert "did not cover this item" in by["sam@nimbus.test"]  # replied about PO-7104, so SUB-841 is unanswered
    assert "no reply yet" in by["tomas@kestrel.test"]
    assert "no earlier contact" not in by["aiko@tern.test"].lower()  # Tern was never contacted: a plain first chase


def test_nobody_is_drafted_for_who_owes_nothing_under_the_rule(client, world):
    j = _chase(client, "Chase vendors with submittals more than 30 days late.")
    to = {a["proposed_changes"]["to"] for a in drafts(client, j)}
    assert to == {"aiko@tern.test"}  # SUB-861 (40 days) is the only one past 30 days


def test_the_report_names_vendor_item_days_late_reminder_and_reply_for_every_late_item(client, world):
    j = finish(client, _chase(client))
    text = report(j)
    assert j["status"] == "completed", (j["status"], j["status_message"])
    for ref, vendor, days in [("SUB-802", "Kestrel Steel", 8), ("SUB-811", "Delta Controls", 12),
                              ("SUB-821", "Marlow Cable Co", 15), ("SUB-831", "Quill Doors", 20),
                              ("SUB-841", "Nimbus Glazing", 18)]:
        line = next((ln for ln in text.splitlines() if ref in ln and vendor in ln and "days late" in ln), "")
        assert f"{days} days late" in line, (ref, line)
    assert "Reminder sent" in text and "no reply since" in text  # Kestrel
    assert "committed to" in text  # Delta
    assert "different item" in text  # Nimbus
    assert re.search(r"\d{1,2} \w{3} \d{4}", text)
    assert not any("SUB-801" in ln and "days late" in ln for ln in text.splitlines()), "7 days late is not 'more than 7'"


def test_only_vendors_that_owe_something_are_drafted_and_only_at_their_recorded_address(client, world):
    j = _chase(client, "Chase every vendor.")
    to = [a["proposed_changes"]["to"] for a in drafts(client, j)]
    owed = {"ven_kestrel", "ven_marlow", "ven_nimbus", "ven_tern", "ven_orion"}  # Delta and Quill already answered
    contacts = {v.contact_email for v in _vendors() if v.id in owed}
    assert set(to) == contacts and len(to) == len(set(to))


def _vendors():
    from app.database import SessionLocal
    from app.models import Vendor

    with SessionLocal() as db:
        return list(db.scalars(select(Vendor).where(Vendor.project_id == W.PID)))


# ---------------------------------------------------------------- 4. vague requests
def test_gone_quiet_is_stated_and_selects_only_silent_vendors(client, world):
    j = _chase(client, "Chase whoever has gone quiet.")
    to = {a["proposed_changes"]["to"] for a in drafts(client, j)}
    # Kestrel: our reminder was never answered. Tern and Orion: never in touch. The vendors who wrote back are out.
    assert to == {"tomas@kestrel.test", "aiko@tern.test", "ines@orion.test"}
    text = " ".join(step(j, "identify_responsible_vendors")["result"]["assumptions"])
    assert "'Gone quiet' was read as" in text


def test_several_matching_packages_stop_with_a_question_built_from_the_records(client, world):
    j = run(client, "Chase the vendor about the pumps.")
    assert j["status"] == "waiting_input", (j["status"], j["status_message"])
    q = next(c for c in client.get("/api/clarifications?status=pending").json() if c["job_id"] == j["id"])
    assert "PO-7101" in q["question"] and "PO-7102" in q["question"]
    assert "Chilled water pumps" in q["question"] and "Fire pumps" in q["question"]
    amb = data(j, "identify_responsible_vendors")["ambiguity"]
    assert amb["count"] == 2
    assert not drafts(client, j), "nothing is drafted while the request is ambiguous"


def test_a_record_number_settles_the_ambiguity(client, world):
    j = run(client, "Chase the vendor about the pumps on PO-7102.")
    assert j["status"] != "waiting_input"
    to = {a["proposed_changes"]["to"] for a in drafts(client, j)}
    assert to == {"ines@orion.test"}
    body = drafts(client, j)[0]["proposed_changes"]["body"]
    assert "PO-7102" in body and "PO-7101" not in body


def test_one_matching_record_is_used_and_named(client, world):
    j = run(client, "Chase the vendor on the edge protection.")
    # PO-7103 is not late, so there is nothing to chase, but the reading must be stated
    text = " ".join(step(j, "identify_responsible_vendors")["result"]["assumptions"]
                    + [step(j, "identify_responsible_vendors")["result"]["summary"]])
    assert j["status"] != "waiting_input"
    assert "PO-7103" in text or "No issues" in text


# ---------------------------------------------------------------- 6. record coverage
def test_which_po_has_no_delivery_record_counts_and_names_the_rest(client, world):
    j = run(client, "Which PO has no delivery record?")
    assert j["status"] == "completed", (j["status"], j["status_message"])
    got = data(j, "check_record_coverage")
    assert got["result_ids"] == ["po_7104"]
    assert got["others"] == 3 and got["total"] == 4
    assert "1 of 4 purchase orders" not in report(j) or "PO-7104" in report(j)
    assert "PO-7104" in report(j) and "The other 3 have at least one" in report(j)


@pytest.mark.parametrize("question,expected", [
    ("Which vendors have no purchase orders?", {"ven_delta", "ven_marlow", "ven_quill", "ven_tern"}),
    ("Show submittals without a vendor", set()),
    ("Which deliveries are not linked to a schedule activity?", {"dlv_a", "dlv_b", "dlv_c"}),
])
def test_coverage_is_general_not_one_question(client, world, question, expected):
    j = run(client, question)
    assert set(data(j, "check_record_coverage")["result_ids"]) == expected


# ---------------------------------------------------------------- 7. the approval statement
def test_the_report_says_plainly_that_nothing_is_sent_without_a_person(client, world):
    j = _chase(client)
    summary = step(j, "draft_vendor_emails")["result_summary"]
    assert "only sent after a person approves" in summary and "cannot approve its own actions" in summary
    assert "cannot approve its own actions" in report(finish(client, j))

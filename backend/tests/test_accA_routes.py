"""Accuracy A: a plain-English goal reaches each general skill (briefing, late items against the schedule, meeting
actions) and its report, through the planner's own routing. Offline, rules mode."""
import tempfile
from pathlib import Path

import pytest

from conftest import answer_questions, job, start_job


def _settled(client, j):
    for _ in range(4):
        if j["status"] != "waiting_input":
            break
        j = answer_questions(client, j["id"], "Continue.")
    return j


def _skills(j):
    return [s["skill"] for s in j["steps"]]


def test_what_do_i_need_to_know_reaches_the_briefing_and_its_report(client):
    j = _settled(client, start_job(client, "What do I need to know this week?"))
    assert _skills(j) == ["project_briefing", "final_report"]
    assert j["status"] == "completed", (j["status"], j["status_message"])
    assert "Over the next 7 days" in j["final_report"] or "Nothing needs your decision" in j["final_report"]


def test_late_items_holding_up_activities_reach_the_schedule_link(client):
    j = _settled(client, start_job(client, "Which late deliveries are holding up site activities, and is any critical?"))
    assert "link_late_items" in _skills(j)
    assert j["status"] == "completed", (j["status"], j["status_message"])
    assert "late item" in j["final_report"].lower() or "No late" in j["final_report"]


def test_meeting_minutes_reach_the_action_table(client):
    import docx

    from app.database import SessionLocal
    from app.models import ProjectDocument
    from app.services.documents import extract

    d = docx.Document()
    d.add_paragraph("Date: 1 March 2027")
    t = d.add_table(rows=1, cols=5)
    for c, h in zip(t.rows[0].cells, ("No", "Action", "Owner", "Due", "Status")):
        c.text = h
    for row in (("1", "Re-issue the lift pit drawings", "Orbit Lifts", "12th March 2027", "Open"),
                ("2", "Book the tower crane", "Site team", "28.02.2027", "")):
        for c, v in zip(t.add_row().cells, row):
            c.text = v
    path = Path(tempfile.mkdtemp()) / "Site_Meeting_Minutes.docx"
    d.save(str(path))
    text, _ = extract(path)
    with SessionLocal() as db:
        db.add(ProjectDocument(id="doc_accA_minutes", project_id="prj_alpha", filename=path.name,
                               title="Site meeting minutes", doc_type="report", file_format="docx", content_text=text))
        db.commit()
    j = _settled(client, start_job(client, "List the action items from the site meeting minutes and who owns them"))
    assert "meeting_actions" in _skills(j)
    assert j["status"] == "completed", (j["status"], j["status_message"])
    assert "Book the tower crane" in j["final_report"] and "Orbit Lifts" in j["final_report"]


def test_an_unfamiliar_request_goes_to_the_analyst_as_well_as_the_search(client):
    j = start_job(client, "Summarise the concrete pour quality records for last month.")
    assert _skills(j)[:2] == ["search_project_records", "investigate"]


def test_this_week_alone_does_not_hijack_a_chase(client):
    j = start_job(client, "Chase the vendors with late submittals and ask them to reply by the end of this week")
    assert "project_briefing" not in _skills(j) and "identify_responsible_vendors" in _skills(j)

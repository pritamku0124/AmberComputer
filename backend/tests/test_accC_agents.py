"""Accuracy work package C, wired in: the schedule specialist's skills, the read tools, the analyst in rules mode (no AI
model) and the report. Uses the invented project in tests/accC_world.py inside the app's own test database, with the
clock fixed at the world's "today".
"""
import pytest

from accC_world import PID, TODAY, build


@pytest.fixture
def world(frozen_clock, client):
    """The invented project loaded next to the demo project, with today fixed at the world's date."""
    from app.database import SessionLocal

    frozen_clock.move_to(TODAY)
    with SessionLocal() as db:
        build(db)
    return PID


def make_ctx(db, instruction: str, skill: str = "investigate", specialist: str = "analyst", params: dict | None = None):
    from app.agents.types import StepContext
    from app.models import Job, JobPlan, JobStep
    from app.tools import ToolRunner

    job = Job(project_id=PID, title="Accuracy check", instruction=instruction)
    db.add(job)
    db.flush()
    plan = JobPlan(job_id=job.id)
    db.add(plan)
    db.flush()
    step = JobStep(job_id=job.id, plan_id=plan.id, order_index=0, title="Check", skill=skill, specialist=specialist,
                   params=params or {})
    db.add(step)
    db.flush()
    return StepContext(db=db, job=job, step=step, params=params or {}, prior={},
                       tools=ToolRunner(db, job.id, PID, step.id, specialist=specialist))


def report_for(db, ctx, result, skill: str) -> str:
    """Save the result on the step the way the engine does, then build the final report from it."""
    from app.agents.reporter import build_final_report

    rd = result.to_dict()
    ctx.step.result_data, ctx.step.evidence, ctx.step.result_summary = rd, result.evidence, result.summary
    ctx.step.status, ctx.step.skill = "completed", skill
    db.flush()
    return build_final_report(db, ctx.job).data["report_markdown"]


# ---------------------------------------------------------------- the tools
def test_new_read_tools_are_registered_with_schemas_and_stable_error_codes(world):
    from app.database import SessionLocal
    from app.tools import TOOLS, ToolError
    from app.tools.schema import tool_schema

    names = {"link_late_items", "committed_totals", "cross_check_records", "find_named_records", "list_data_gaps",
             "read_meeting_actions", "project_briefing"}
    assert names <= set(TOOLS)
    for n in names:
        params = tool_schema(TOOLS[n])["parameters"]
        assert params["type"] == "object" and "db" not in params["properties"]
    with SessionLocal() as db:
        ctx = make_ctx(db, "x")
        with pytest.raises(ToolError, match="bad_window"):
            ctx.tools.run("project_briefing", days=0)
        out = ctx.tools.run("link_late_items")
        assert {i["id"] for i in out["items"]} >= {"dlv_bus", "dlv_clad"}  # rows carry ids so an answer can cite them
        assert out["items"][0]["links"][0]["code"] == "B2010"


# ---------------------------------------------------------------- the schedule specialist
def test_link_skill_result_is_verified_and_reported_with_its_limits(world):
    from app.agents.specialists import SPECIALISTS
    from app.agents.verifier import verify
    from app.database import SessionLocal

    with SessionLocal() as db:
        ctx = make_ctx(db, "Which late submittals and deliveries hold up the schedule?", "link_late_items", "schedule")
        r = SPECIALISTS["schedule"].handle("link_late_items", ctx)
        assert r.status == "completed" and r.findings[0]["label"].startswith("1. PO-7001")
        assert r.summary.startswith("5 late items (2 submittals, 3 deliveries)")
        assert any("could not be tied to any schedule activity" in m for m in r.missing_information)  # SUB-C2
        assert r.data["needs_human"] is True
        v = verify(ctx, "link_late_items", r)
        assert v["status"] != "failed", v
        report = report_for(db, ctx, r, "link_late_items")
    assert "PO-7001 Busway risers arrives 12 Mar 2027, 20 days after B2010 Install busway risers starts (20 Feb 2027); " \
           "float 3, so the critical path slips about 17 days" in report
    assert "## Missing information (not assumed)" in report
    assert "Not shown: could not verify" not in report, "every date, id and number in the lines is backed by the data"


def test_the_existing_schedule_impact_skill_now_ties_late_items_to_activities(world):
    from app.agents.specialists import SPECIALISTS
    from app.agents.verifier import verify
    from app.database import SessionLocal

    with SessionLocal() as db:
        ctx = make_ctx(db, "What does the lateness do to the schedule?", "analyse_schedule_impact", "schedule")
        r = SPECIALISTS["schedule"].handle("analyse_schedule_impact", ctx)
        assert [i["ref"] for i in r.data["late_items"]["items"]][:2] == ["PO-7001", "SUB-C1"]
        assert any(f["label"].startswith("Late item 1. PO-7001") for f in r.findings)
        assert r.data["needs_human"] and any("SUB-C2" in m for m in r.missing_information)
        assert verify(ctx, "analyse_schedule_impact", r)["status"] != "failed"
        assert "Alpha_Master" not in str(r.evidence), "no demo file name outside the seed"


def test_schedule_impact_with_no_schedule_asks_for_the_programme_instead_of_failing(client):
    from app.agents.specialists import SPECIALISTS
    from app.database import SessionLocal
    from app.models import Project, Vendor

    with SessionLocal() as db:
        db.add(Project(id=PID, name="Bare", code="BARE"))
        db.add(Vendor(id="ven_bare", project_id=PID, name="Acme", trade="t"))
        db.commit()
        ctx = make_ctx(db, "What is late?", "analyse_schedule_impact", "schedule")
        r = SPECIALISTS["schedule"].handle("analyse_schedule_impact", ctx)
    assert r.status == "partial" and r.data["needs_human"] and "programme" in r.missing_information[0]


def test_briefing_skill_orders_decisions_first_and_stays_short(world):
    from app.agents.specialists import SPECIALISTS
    from app.agents.verifier import verify
    from app.database import SessionLocal

    with SessionLocal() as db:
        ctx = make_ctx(db, "What do I need to know this week?", "project_briefing", "schedule")
        r = SPECIALISTS["schedule"].handle("project_briefing", ctx)
        assert r.summary.startswith("Over the next 7 days: 1 suspicious email, 1 decision with a date")
        assert [f["label"] for f in r.findings][0] == "Suspicious emails (not acted on)"
        late = next(f for f in r.findings if f["label"].startswith("Late submittals"))
        assert "Pennine Fabrication owes SUB-C1" in late["detail"]
        assert all(len(f["detail"]) < 1200 for f in r.findings)
        assert verify(ctx, "project_briefing", r)["status"] != "failed"
        report = report_for(db, ctx, r, "project_briefing")
    assert "Not shown: could not verify" not in report


def test_meeting_actions_skill_returns_a_table_with_cited_rows(world):
    import docx

    from app.agents.specialists import SPECIALISTS
    from app.agents.verifier import verify
    from app.database import SessionLocal
    from app.models import ProjectDocument
    from app.services.documents import extract
    import tempfile
    from pathlib import Path

    d = docx.Document()
    d.add_paragraph("Date: 3 February 2027")
    t = d.add_table(rows=1, cols=5)
    for c, h in zip(t.rows[0].cells, ("No", "Action", "Owner", "Due", "Status")):
        c.text = h
    for row in (("1", "Submit the cladding rail shop drawings to the register", "Pennine Fabrication",
                 "by Fri 26th February", "Open"),
                ("2", "Confirm the crane booking for the riser lift", "Site team", "5th March 2027", ""),
                ("3", "Order the spare fixings", "Procurement", "01/02/2027", "")):
        for c, v in zip(t.add_row().cells, row):
            c.text = v
    path = Path(tempfile.mkdtemp()) / "Progress_Meeting_Minutes.docx"
    d.save(str(path))
    text, _ = extract(path)
    with SessionLocal() as db:
        db.add(ProjectDocument(id="doc_minutes", project_id=PID, filename=path.name, title="Progress meeting minutes",
                               doc_type="report", file_format="docx", content_text=text))
        db.commit()
        ctx = make_ctx(db, "List the actions from the meeting minutes", "meeting_actions", "schedule")
        r = SPECIALISTS["schedule"].handle("meeting_actions", ctx)
        assert r.summary == "3 actions: 1 overdue, 1 future, 1 done."
        assert r.data["table"]["rows"][0][:3] == ["3", "Order the spare fixings", "Procurement"]
        assert any(e["type"] == "document" and e["page"] == 1 for e in r.evidence)
        assert verify(ctx, "meeting_actions", r)["status"] != "failed", "each cited row is really in the document"
        report = report_for(db, ctx, r, "meeting_actions")
    assert "| No | Action | Owner | Due | Status | Evidence |" in report
    assert "| 3 | Order the spare fixings | Procurement | 1 Feb 2027 | overdue (9 days) | - |" in report
    assert "| 2 | Confirm the crane booking for the riser lift | Site team | 5 Mar 2027 | future (in 23 days) | - |" in report
    assert "Not shown: could not verify" not in report


# ---------------------------------------------------------------- the analyst without an AI model
def test_rules_mode_totals_by_vendor_in_their_own_currency(world):
    from app.agents.specialists import SPECIALISTS
    from app.agents.verifier import verify
    from app.database import SessionLocal

    with SessionLocal() as db:
        ctx = make_ctx(db, "Total the committed PO value by vendor and overall.")
        r = SPECIALISTS["analyst"].handle("investigate", ctx)
        assert r.data["checks"] == ["totals"] and r.data["mode"] == "rules"
        details = {f["label"]: f["detail"] for f in r.findings}
        assert details["Pennine Fabrication"].startswith("USD 95,500.50 (2 POs")
        assert details["Delta Glazing"].startswith("EUR 60,000.00 (1 PO")
        assert details["Overall committed in USD"].startswith("USD 215,500.50 (3 POs)")
        assert details["Overall committed in EUR"].startswith("EUR 60,000.00 (1 PO)")
        assert not any("275" in x["detail"] for x in r.findings), "USD and EUR are never added together"
        assert any("mixed_currencies" in x or "no combined total" in x for x in r.missing_information)
        assert "did not guess" in r.summary and r.data["tool_calls"] > 0
        assert verify(ctx, "investigate", r)["status"] != "failed"


def test_rules_mode_late_items_names_what_it_cannot_compute_and_hands_over(world):
    from app.agents.specialists import SPECIALISTS
    from app.database import SessionLocal
    from app.models import ScheduleActivity

    with SessionLocal() as db:
        db.query(ScheduleActivity).filter_by(project_id=PID).update({"predecessors": []})
        db.commit()
        ctx = make_ctx(db, "Which late submittals and deliveries affect the critical path, and when will the project "
                           "complete?")
        r = SPECIALISTS["analyst"].handle("investigate", ctx)
    assert "linkage" in r.data["checks"]
    said = " ".join(r.missing_information)
    assert "no activity lists a predecessor" in said and "cannot be recomputed" in said
    assert "Needed from a person" not in said.split("no activity lists")[0]  # said once, not twice
    assert sum("predecessor" in m for m in r.missing_information) == 1
    assert r.data["needs_human"] is True
    assert any(f["label"].startswith("1. PO-7001") for f in r.findings)  # what the records DO say is still shown


def test_rules_mode_says_when_there_is_no_budget_and_does_not_invent_one(world):
    from app.agents.specialists import SPECIALISTS
    from app.database import SessionLocal

    with SessionLocal() as db:
        ctx = make_ctx(db, "Is the committed spend on the glazing package within budget?")
        r = SPECIALISTS["analyst"].handle("investigate", ctx)
    assert any("No budget figure is stored" in m and "budget for the package or project" in m
               for m in r.missing_information)
    assert r.data["needs_human"] and "totals" in r.data["checks"]


def test_rules_mode_reports_a_named_record_that_does_not_exist(world):
    from app.agents.specialists import SPECIALISTS
    from app.database import SessionLocal

    with SessionLocal() as db:
        ctx = make_ctx(db, "What is late on PO-7001 and PO-9999?")
        r = SPECIALISTS["analyst"].handle("investigate", ctx)
    assert "PO-9999 is named in the job but is not in the project records; no near match was used." in \
           r.missing_information
    assert any(f["label"].startswith("Named in the job: PO-7001") for f in r.findings)
    assert "po_bus" in r.data["result_ids"]


def test_rules_mode_with_unfamiliar_wording_still_runs_the_general_checks_and_says_so(world):
    from app.agents.specialists import SPECIALISTS
    from app.database import SessionLocal

    with SessionLocal() as db:
        ctx = make_ctx(db, "Tell me about the cladding situation.")
        r = SPECIALISTS["analyst"].handle("investigate", ctx)
    assert set(r.data["checks"]) == {"linkage", "coverage", "totals"}
    assert any("does not match any fixed check" in m for m in r.missing_information)
    assert r.findings, "a generic answer is not enough: the checks' own findings are returned"


def test_rules_mode_briefing_job(world):
    from app.agents.specialists import SPECIALISTS
    from app.database import SessionLocal

    with SessionLocal() as db:
        ctx = make_ctx(db, "What do I need to know this week?")
        r = SPECIALISTS["analyst"].handle("investigate", ctx)
    assert r.data["checks"] == ["briefing"] and r.summary.count("Over the next 7 days") == 1


def test_the_analyst_without_tools_still_gives_the_old_honest_answer(client):
    from app.agents.specialists import SPECIALISTS
    from app.agents.types import StepContext
    from app.database import SessionLocal
    from conftest import start_job
    from app.models import Job

    jid = start_job(client, "submittals")["id"]
    with SessionLocal() as db:
        j = db.get(Job, jid)
        r = SPECIALISTS["analyst"].handle("investigate", StepContext(db=db, job=j, step=j.steps[0], params={},
                                                                     prior={}, tools=None))
    assert r.data["needs_human"] and "did not guess" in r.summary


# ---------------------------------------------------------------- the report
def test_evidence_lines_use_plain_hyphens_and_keep_their_citation_form():
    from app.agents.reporter import _evidence_line

    line = _evidence_line({"type": "document", "label": "Main busbar", "source": "Spec_26-23-00.pdf", "page": 1,
                           "quote": "Main busbar 4000 A minimum"})
    assert line == '- [document] Main busbar - Spec_26-23-00.pdf, p.1: “Main busbar 4000 A minimum”'
    import app.agents.reporter as mod
    src = open(mod.__file__, encoding="utf-8").read()
    assert "\u2013" not in src and "\u2014" not in src


def test_a_table_row_that_the_data_does_not_support_is_dropped_whole():
    from app.agents import claims
    from app.agents.reporter import _Claims, _table_lines

    table = {"columns": ["No", "Action", "Due"], "rows": [["1", "Fit rails", "26 Feb 2027"],
                                                          ["2", "Fit panels", "27 Feb 2027"]]}
    sup = claims.support_from({"rows": [{"due_date": "2027-02-26"}]})
    chk = _Claims()
    kept = [chk.whole(r, sup, f"row {n}") for n, r in enumerate(_table_lines(table), 1)]
    assert "| 1 | Fit rails | 26 Feb 2027 |" in kept and "| 2 | Fit panels | 27 Feb 2027 |" not in kept
    assert len(chk.removed) == 1 and "27" in chk.removed[0].reasons[0]

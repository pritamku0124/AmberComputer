"""The 16 FINAL ACCEPTANCE CRITERIA, one test (or more) each.

Run from backend/:   .venv\\Scripts\\python -m pytest -v
Criterion 16 (mobile + desktop) is a visual check done in the browser - see docs/ACCEPTANCE.md.
"""
from sqlalchemy import select

from conftest import approve_all, job, pending_approvals, start_job, start_job_answered


# 1 ---------------------------------------------------------------------
def test_01_user_can_create_job_in_plain_english(client):
    j = start_job(client, "Find every submittal that is more than seven days overdue and prepare vendor follow-ups.")
    assert j["instruction"].startswith("Find every submittal")  # original words preserved
    assert j["status"] in ("waiting_approval", "completed", "in_progress")
    r = client.post("/api/jobs", json={"project_id": "prj_alpha", "instruction": "hi"})
    assert r.status_code == 422  # too vague to accept


# 2 ---------------------------------------------------------------------
def test_02_plans_are_generated_dynamically(client):
    plans = {k: [s["skill"] for s in start_job(client, k)["steps"]] for k in ("submittals", "switchgear", "schedule")}
    assert len({tuple(p) for p in plans.values()}) == 3, "different jobs must get different plans"
    assert "compare_quotations" in plans["switchgear"] and "compare_quotations" not in plans["schedule"]
    assert "recovery_plan" in plans["schedule"]
    # dependencies are added automatically: asking to compare quotes pulls in the spec check
    assert plans["switchgear"].index("check_technical_specs") < plans["switchgear"].index("compare_quotations")


# 3 ---------------------------------------------------------------------
def test_03_amber_selects_appropriate_specialists(client):
    steps = {s["skill"]: s["specialist"] for s in start_job(client, "switchgear")["steps"]}
    assert steps["check_technical_specs"] == "document"
    assert steps["compare_quotations"] == "procurement"
    steps = {s["skill"]: s["specialist"] for s in start_job(client, "schedule")["steps"]}
    assert steps["analyse_schedule_impact"] == "schedule"
    execs = job(client, start_job(client, "schedule")["id"])["agent_executions"]
    assert all(a["reason_selected"] for a in execs), "every specialist call records WHY it was chosen"


# 4 ---------------------------------------------------------------------
def test_04_specialists_return_structured_results(client):
    j = start_job_answered(client, "switchgear")
    required = {"status", "summary", "findings", "evidence", "assumptions", "missing_information",
                "confidence", "recommendations"}
    for a in j["agent_executions"]:
        assert required <= set(a["output"]), f"{a['specialist']} output is missing fields"
        assert 0 <= a["output"]["confidence"] <= 1
    rec = next(s for s in j["steps"] if s["skill"] == "purchase_recommendation")
    assert "Voltline" in rec["result_summary"]  # the compliant supplier, not just the cheapest
    assert rec["result"]["conflicts"], "cheapest-but-non-compliant offer must be flagged as conflicting evidence"


# 5 ---------------------------------------------------------------------
def test_05_document_and_spreadsheet_tools_are_used(client):
    j = start_job(client, "switchgear")
    tools = {t["tool_name"] for t in j["tool_executions"]}
    assert {"search_documents", "extract_spec_requirements", "list_quotations"} <= tools
    spec = next(s for s in j["steps"] if s["skill"] == "check_technical_specs")
    reqs = spec["result"]["data"]["requirements"]
    # Phase 3: the GENERAL reader (no switchgear regexes) finds at least the 8 requirements the old
    # hard-coded patterns knew about - and every one is cited by page and exact quote.
    found = {(r["dimension"], str(r["value"])) for r in reqs}
    for want in [("current", "4000.0"), ("current", "65.0"), ("scale:form_of_separation", "4b"),
                 ("scale:ip_rating", "IP54"), ("standard", "IEC 61439-2"), ("time", "24.0"), ("time", "14.0"),
                 ("money_USD", "420000.0")]:
        assert want in found, f"missing requirement {want}"
    assert all(r["page"] >= 1 and r["quote"] for r in reqs)
    assert {r["page"] for r in reqs} == {1, 2}, "the spec has two pages; citations name the right one"
    j = start_job(client, "submittals")
    assert "find_overdue_items" in {t["tool_name"] for t in j["tool_executions"]}  # submittal tracker


# 6 ---------------------------------------------------------------------
def test_06_user_can_inspect_all_important_actions(client):
    j = start_job(client, "schedule")
    log = client.get(f"/api/activity?job_id={j['id']}&limit=200").json()
    cats = {e["category"] for e in log["items"]}
    assert {"plan", "agent", "tool", "verify"} <= cats or {"plan", "agent", "read", "verify"} <= cats
    tool_rows = [e for e in log["items"] if e["tool_name"]]
    assert all(e["action_id"] for e in tool_rows), "each tool call is traceable to its execution record"
    assert any(e["output_summary"] for e in tool_rows)
    assert client.get(f"/api/activity?job_id={j['id']}&category=verify").json()["total"] >= 3


# 7 ---------------------------------------------------------------------
def test_07_irreversible_actions_require_approval(client):
    j = start_job(client, "submittals")
    assert j["status"] == "waiting_approval"
    assert not [t for t in j["tool_executions"] if t["tool_name"] == "send_email"], "nothing sent before approval"
    a = pending_approvals(client, j["id"])[0]
    assert a["is_irreversible"]
    r = client.post(f"/api/approvals/{a['id']}/decision", json={"decision": "approve"})  # no confirmation
    assert r.status_code == 409


# 8 ---------------------------------------------------------------------
def test_08_approved_actions_execute_through_the_backend(client):
    j = start_job(client, "submittals")
    approvals = pending_approvals(client, j["id"])
    reject = approvals[0]
    client.post(f"/api/approvals/{reject['id']}/decision", json={"decision": "reject", "note": "I'll call them"})
    approve_all(client, j["id"])
    j = job(client, j["id"])
    sends = [t for t in j["tool_executions"] if t["tool_name"] == "send_email"]
    assert len(sends) == len(approvals) - 1, "rejected email must not be sent"
    assert all(t["status"] == "success" and t["idempotency_key"] and t["is_simulated"] for t in sends)
    assert reject["target"] not in {t["input"]["to"] for t in sends}
    # a decision can't be changed afterwards
    r = client.post(f"/api/approvals/{reject['id']}/decision", json={"decision": "approve", "confirm_irreversible": True})
    assert r.status_code == 409


# 9 ---------------------------------------------------------------------
def test_09_job_progress_updates_and_is_streamed(client):
    j = start_job(client, "submittals")
    assert 0 < j["progress"] < 100
    approve_all(client, j["id"])
    assert job(client, j["id"])["progress"] > j["progress"]
    with client.stream("GET", f"/api/jobs/{j['id']}/stream") as r:  # Server-Sent Events
        assert r.headers["content-type"].startswith("text/event-stream")
        data = next(line for line in r.iter_lines() if line.startswith("data:"))
    assert '"job_status"' in data


# 10 --------------------------------------------------------------------
def test_10_job_journey_explains_work_chronologically(client):
    j = start_job(client, "schedule")
    jr = client.get(f"/api/jobs/{j['id']}/journey").json()
    tl = jr["timeline"]
    assert tl[0]["kind"] == "understood" and tl[0]["status"] == "completed"
    assert len(tl) == len(j["steps"]) + 1
    assert [e["title"] for e in tl[1:]] == [
        "Checked equipment deliveries", "Checked the construction schedule impact", "Prepared recovery options",
        "Prepared the final report"]  # plain-language, past tense once done
    times = [e["at"] for e in tl if e["at"]]
    assert times == sorted(times)
    assert jr["now"]["headline"] and jr["saved"]["saved_at"]


# 11 --------------------------------------------------------------------
def test_11_delayed_external_response_updates_the_job(client):
    j = start_job(client, "submittals")
    approve_all(client, j["id"])
    assert job(client, j["id"])["status"] == "waiting_response"
    r = client.post("/api/simulation/advance", json={"days": 3}).json()
    assert any("replied" in h for h in r["happened"])
    j = job(client, j["id"])
    assert j["status"] == "waiting_response"  # Meridian has not replied yet
    client.post("/api/simulation/advance", json={"days": 3})  # past the 5-day timeout
    j = job(client, j["id"])
    assert j["status"] == "waiting_approval"  # Amber adapted: record updates need approval
    assert any(s["added_by_amber"] for s in j["steps"])
    approve_all(client, j["id"])
    j = job(client, j["id"])
    assert j["status"] == "completed"
    assert any("Re-check schedule" in s["title"] for s in j["steps"]), "changed delivery dates trigger a re-check"


# 12 + 14 ---------------------------------------------------------------
def test_12_failed_tools_are_retried_safely_without_repeating_sends(client):
    j = start_job(client, "submittals")
    n = len(pending_approvals(client, j["id"]))
    client.post("/api/simulation/faults", json={"tool_name": "send_email", "after": 1})  # 2nd send fails once
    approve_all(client, j["id"])
    j = job(client, j["id"])
    sends = [t for t in j["tool_executions"] if t["tool_name"] == "send_email"]
    assert len(sends) == n and all(t["status"] == "success" for t in sends)
    assert len({t["idempotency_key"] for t in sends}) == n
    assert any(t["attempt"] == 2 for t in sends), "the failed send was retried"
    assert any("already completed" in a["action"] for a in j["activity"]), "the 1st email was NOT sent twice"
    from app.database import SessionLocal
    from app.models import EmailMessage
    with SessionLocal() as db:
        outbound = db.scalars(select(EmailMessage).where(EmailMessage.direction == "outbound",
                                                         EmailMessage.is_simulated.is_(True))).all()
        assert len([m for m in outbound if m.body.startswith("Dear")]) == n  # exactly one email per vendor


# 13 + 14 ---------------------------------------------------------------
def test_13_restart_recovers_unfinished_job_without_repeating_work(client):
    from app.database import SessionLocal
    from app.models import Job
    from app.workers import worker

    j = start_job(client, "schedule")
    with SessionLocal() as db:  # simulate a crash in the middle of step 3
        row = db.get(Job, j["id"])
        steps = sorted(row.steps, key=lambda s: s.order_index)
        row.status, row.final_report = "in_progress", None
        steps[2].status, steps[3].status = "in_progress", "upcoming"
        db.commit()
    assert worker.recover() == 1  # what the server does on startup
    after = job(client, j["id"])
    assert after["status"] == "completed"
    assert [s["attempts"] for s in after["steps"]][:2] == [1, 1], "finished steps were not redone"
    assert any("restarted" in e["message"] for e in after["events"])


def test_14_completed_sends_are_not_repeated_after_recovery(client):
    from app.database import SessionLocal
    from app.models import Job
    from app.workers import worker

    from app.models import EmailMessage

    def emails_in_mailbox() -> int:
        # Count what actually went OUT - not just execution records (a retry could
        # re-use a record and still send a second email).
        with SessionLocal() as db:
            return len(db.scalars(select(EmailMessage).where(EmailMessage.direction == "outbound",
                                                             EmailMessage.body.startswith("Dear"))).all())

    j = start_job(client, "submittals")
    approve_all(client, j["id"])
    sent_before = emails_in_mailbox()
    assert sent_before > 0
    with SessionLocal() as db:  # crash: make the "send" step look interrupted
        row = db.get(Job, j["id"])
        send = next(s for s in row.steps if s.skill == "send_approved_emails")
        send.status, row.status = "in_progress", "in_progress"
        db.commit()
    worker.recover()
    assert emails_in_mailbox() == sent_before, "recovery must not send any email a second time"


# 15 --------------------------------------------------------------------
def test_15_final_report_has_supporting_evidence(client):
    j = start_job_answered(client, "switchgear")
    assert j["status"] == "completed"
    report = j["final_report"]
    for section in ("## Your instruction", "## Results", "## Conflicting evidence", "## Recommendations",
                    "## Missing information", "## Evidence"):
        assert section in report
    assert "Spec_26-23-00_LV_Switchgear.pdf" in report
    # Phase 3: sources name the page and quote the words (not just the file)
    assert 'Spec_26-23-00_LV_Switchgear.pdf, p.1: “Main busbar 4000 A minimum”' in report
    assert "Voltline_Quote_VQ-2291.pdf, p.1:" in report  # offered values cited from the bid PDF itself

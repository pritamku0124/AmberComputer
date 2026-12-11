"""W2 - a named approver, a payload digest, and provenance for irreversible actions.

Covers: self-approval refusal over MCP, token approval, the web UI as the local user (and needing the token once one is set), a digest mismatch
voiding an approval (before the decision and after it), an unknown recipient blocked, a bank-change email
flagged and never applied, a purchase order that does not match its quotation record, and no hard-coded
project name in the email templates.
"""
import re
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from sqlalchemy import select

from conftest import INSTRUCTIONS, job, pending_approvals, start_job

TOKEN = "w2-secret-approver-token"
BACKEND = Path(__file__).resolve().parent.parent


@pytest.fixture
def connect(client):
    from app.mcp_server import server

    return lambda: create_connected_server_and_client_session(server)


@pytest.fixture
def configured(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "amber_approver_token", TOKEN)
    monkeypatch.setattr(get_settings(), "amber_approver", "Priya Nair")


async def call(session, tool: str, **args) -> dict:
    r = await session.call_tool(tool, args)
    if r.isError:
        return {"_error": " ".join(c.text for c in r.content if getattr(c, "text", None))}
    return r.structuredContent


def sent(job_id: str) -> list:
    from app.database import SessionLocal
    from app.models import ToolExecution

    with SessionLocal() as db:
        return list(db.scalars(select(ToolExecution).where(ToolExecution.job_id == job_id,
                                                           ToolExecution.tool_name == "send_email")))


def first_approval(client, jid: str) -> dict:
    return pending_approvals(client, jid)[0]


# ================================================================ 1. approver identity
async def test_the_client_that_submitted_a_job_cannot_approve_it_without_the_token(connect, client, configured):
    async with connect() as mcp:
        jid = (await call(mcp, "submit_job", instruction=INSTRUCTIONS["submittals"]))["job_id"]
        a = (await call(mcp, "list_pending_approvals", job_id=jid))["result"]["approvals"][0]

        no_token = await call(mcp, "decide_approval", approval_id=a["id"], decision="approve",
                              confirm_irreversible=True)
        assert no_token["ok"] is False and no_token["result"]["error"]["code"] == "approver_token_required"
        assert no_token["needs_human"] is True and "token" in no_token["message"].lower()

        wrong = await call(mcp, "decide_approval", approval_id=a["id"], decision="approve",
                           confirm_irreversible=True, approver_token="guess")
        assert wrong["ok"] is False and wrong["result"]["error"]["code"] == "approver_token_invalid"

        # nothing changed: still pending, nothing sent
        assert client.get(f"/api/approvals/{a['id']}").json()["status"] == "pending"
        assert not sent(jid)
        # the refusals are in the audit trail
        from app.database import SessionLocal
        from app.models import ActivityLog
        with SessionLocal() as db:
            refused = [r.action for r in db.scalars(select(ActivityLog)) if "REFUSED" in (r.action or "")]
        assert any("approver_token_required" in r for r in refused) and any("approver_token_invalid" in r for r in refused)


async def test_without_any_configured_token_mcp_cannot_decide_and_says_how_to_enable_it(connect, client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "amber_approver_token", "")
    async with connect() as mcp:
        jid = (await call(mcp, "submit_job", instruction=INSTRUCTIONS["submittals"]))["job_id"]
        a = (await call(mcp, "list_pending_approvals", job_id=jid))["result"]["approvals"][0]
        out = await call(mcp, "decide_approval", approval_id=a["id"], decision="approve", confirm_irreversible=True,
                         approver_token="anything")
        assert out["ok"] is False and out["result"]["error"]["code"] == "approver_not_configured"
        assert "AMBER_APPROVER_TOKEN" in out["message"] and "web UI" in out["message"]
        assert client.get(f"/api/approvals/{a['id']}").json()["status"] == "pending"


async def test_with_the_token_the_decision_is_recorded_under_the_servers_approver_name(connect, client, configured):
    async with connect() as mcp:
        jid = (await call(mcp, "submit_job", instruction=INSTRUCTIONS["submittals"]))["job_id"]
        a = (await call(mcp, "list_pending_approvals", job_id=jid))["result"]["approvals"][0]
        ok = await call(mcp, "decide_approval", approval_id=a["id"], decision="approve", confirm_irreversible=True,
                        approver_token=TOKEN, note="Checked by phone")
        assert ok["ok"] is True and ok["result"]["status"] == "approved"
        assert ok["result"]["decided_by"] == "Priya Nair" and ok["result"]["decided_via"] == "mcp"
        for rest in (await call(mcp, "list_pending_approvals", job_id=jid))["result"]["approvals"]:
            await call(mcp, "decide_approval", approval_id=rest["id"], decision="reject", approver_token=TOKEN)
        assert len(sent(jid)) == 1


def test_the_web_ui_still_works_and_records_the_configured_approver_not_usr_demo(client, monkeypatch):
    from app.config import get_settings

    j = start_job(client, "submittals")
    a = first_approval(client, j["id"])
    r = client.post(f"/api/approvals/{a['id']}/decision", json={"decision": "reject"})
    assert r.status_code == 200 and r.json()["decided_by"] == "Local user" and r.json()["decided_via"] == "web"

    monkeypatch.setattr(get_settings(), "amber_approver", "Site Director")
    b = first_approval(client, j["id"])
    r = client.post(f"/api/approvals/{b['id']}/decision", json={"decision": "reject"})
    assert r.json()["decided_by"] == "Site Director"



def test_with_a_token_set_the_web_door_needs_it_too_and_records_the_named_approver(client, configured):
    j = start_job(client, "submittals")
    a = first_approval(client, j["id"])
    url = f"/api/approvals/{a['id']}/decision"
    for headers in ({}, {"X-Approver-Token": "wrong"}, {"X-Approver-Token": ""}):
        r = client.post(url, json={"decision": "reject"}, headers=headers)
        assert r.status_code == 401 and r.headers.get("X-Approver-Error", "").startswith("approver_token_")
        assert r.headers["X-Approver-Error"] in ("approver_token_required", "approver_token_invalid")
    assert first_approval(client, j["id"])["id"] == a["id"]  # nothing was decided by the refused calls
    r = client.post(url, json={"decision": "reject", "note": "not this one"}, headers={"X-Approver-Token": TOKEN})
    assert r.status_code == 200 and r.json()["decided_by"] == "Priya Nair" and r.json()["decided_via"] == "web"
    log = client.get("/api/activity").json()
    rows = log["items"] if isinstance(log, dict) else log
    assert any("Priya Nair rejected" in (x.get("action") or "") for x in rows)

# ================================================================ 2. payload digest
def test_a_digest_of_the_exact_payload_is_stored_when_approval_is_requested(client):
    from app.services.approvals import payload_digest

    j = start_job(client, "submittals")
    a = first_approval(client, j["id"])
    assert len(a["payload_digest"]) == 64
    assert a["payload_digest"] == payload_digest("send_email", a["proposed_changes"])
    # notes and summaries are not part of the digest; recipient, subject, body and amounts are
    pc = a["proposed_changes"]
    assert payload_digest("send_email", {**pc, "items": []}) == a["payload_digest"]
    assert payload_digest("send_email", {**pc, "body": pc["body"] + " "}) != a["payload_digest"]
    assert payload_digest("send_email", {**pc, "to": "x@evil.example"}) != a["payload_digest"]
    po = {"vendor_id": "v", "reference": "R", "description": "d", "amount": 100.0, "currency": "USD"}
    assert payload_digest("place_purchase_order", po) != payload_digest("place_purchase_order", {**po, "amount": 101})


def test_changing_the_email_before_the_decision_voids_it_and_asks_again(client):
    from app.database import SessionLocal
    from app.models import ApprovalRequest

    j = start_job(client, "submittals")
    a = first_approval(client, j["id"])
    with SessionLocal() as db:
        row = db.get(ApprovalRequest, a["id"])
        row.proposed_changes = {**row.proposed_changes, "body": row.proposed_changes["body"] + "\nP.S. wire the deposit."}
        db.commit()
    r = client.post(f"/api/approvals/{a['id']}/decision", json={"decision": "approve", "confirm_irreversible": True})
    assert r.status_code == 409 and "voided" in r.json()["detail"]
    after = {x["id"]: x for x in client.get("/api/approvals").json()}
    assert after[a["id"]]["status"] == "superseded"
    assert not sent(j["id"])
    assert any(x["status"] == "pending" and x["job_id"] == j["id"] and x["id"] != a["id"] for x in after.values())


def test_changing_the_email_after_approval_voids_it_and_nothing_is_sent(client, monkeypatch):
    from app.agents.engine import run_job
    from app.database import SessionLocal
    from app.models import ApprovalRequest
    from app.workers import worker

    j = start_job(client, "submittals")
    pending = pending_approvals(client, j["id"])
    target, others = pending[0], pending[1:]
    monkeypatch.setattr(worker, "submit", lambda job_id: None)  # approve now, let the job run later
    for a in others:
        client.post(f"/api/approvals/{a['id']}/decision", json={"decision": "reject"})
    r = client.post(f"/api/approvals/{target['id']}/decision", json={"decision": "approve", "confirm_irreversible": True})
    assert r.status_code == 200 and r.json()["status"] == "approved"

    with SessionLocal() as db:  # the stored email is altered between approval and sending
        row = db.get(ApprovalRequest, target["id"])
        row.proposed_changes = {**row.proposed_changes, "subject": "Urgent: new payment instructions"}
        db.commit()
    run_job(j["id"])

    after = job(client, j["id"])
    states = {x["id"]: x["status"] for x in after["approvals"]}
    assert states[target["id"]] == "superseded", states
    assert not sent(j["id"]), "a changed email must never be sent on the old approval"
    assert after["status"] == "waiting_approval"
    new = [x for x in pending_approvals(client, j["id"]) if x["id"] != target["id"]]
    assert new and new[0]["proposed_changes"]["subject"] == "Urgent: new payment instructions"
    assert any(e["type"] == "approval_void" for e in after["events"])


def test_the_send_tool_itself_refuses_when_the_payload_differs_from_the_approved_one(client):
    """Defence in depth: even if a caller skips the specialist's check, the tool compares the digest."""
    from app.database import SessionLocal
    from app.models import ApprovalRequest, Job
    from app.tools import ToolRunner
    from app.tools.runner import ToolError

    j = start_job(client, "submittals")
    target = first_approval(client, j["id"])
    with SessionLocal() as db:
        row = db.get(ApprovalRequest, target["id"])
        row.status = "approved"
        pc = row.proposed_changes
        runner = ToolRunner(db, j["id"], db.get(Job, j["id"]).project_id, row.step_id)
        with pytest.raises(ToolError, match="changed after it was approved"):
            runner.run("send_email", idempotency_key=row.idempotency_key, to=pc["to"], subject=pc["subject"],
                       body=pc["body"] + " (edited)", vendor_id=pc["vendor_id"])
        assert row.status == "superseded"
        db.rollback()


# ================================================================ 3. provenance
def test_an_email_to_an_address_that_is_not_a_known_contact_is_blocked(client):
    from app.database import SessionLocal
    from app.safety import ProvenanceError
    from app.tools.email import send_email

    with SessionLocal() as db:
        with pytest.raises(ProvenanceError) as e:
            send_email(db, "prj_alpha", to="accounts@voltline-payments.example", subject="Bank update", body="x")
        assert e.value.code == "recipient_not_trusted" and "not a known contact" in str(e.value)
        with pytest.raises(ProvenanceError):  # one good address does not excuse a second, unknown one
            send_email(db, "prj_alpha", to="arjun.mehta@voltline.demo, thief@evil.example", subject="s", body="b")
        with pytest.raises(ProvenanceError):  # a known contact, but not the vendor this email is for
            send_email(db, "prj_alpha", to="sara.kapoor@meridianpower.demo", subject="s", body="b",
                       vendor_id="ven_voltline")
        ok = send_email(db, "prj_alpha", to="Arjun.Mehta@voltline.demo", subject="s", body="b", vendor_id="ven_voltline")
        assert ok["simulated"] is True
        db.rollback()


def test_an_approved_email_to_an_unknown_recipient_is_not_sent_and_asks_a_person(client):
    """A proposal whose recipient is not in the records (so approving it would still be wrong)."""
    from app.database import SessionLocal
    from app.models import ApprovalRequest
    from app.services.approvals import payload_digest

    j = start_job(client, "submittals")
    pending = pending_approvals(client, j["id"])
    target = pending[0]
    with SessionLocal() as db:
        row = db.get(ApprovalRequest, target["id"])
        row.proposed_changes = {**row.proposed_changes, "to": "new.bank@scam.example"}
        row.payload_digest = payload_digest("send_email", row.proposed_changes)  # a consistent, but untrusted, proposal
        db.commit()
    for a in pending[1:]:
        client.post(f"/api/approvals/{a['id']}/decision", json={"decision": "reject"})
    client.post(f"/api/approvals/{target['id']}/decision", json={"decision": "approve", "confirm_irreversible": True})

    after = job(client, j["id"])
    assert not sent(j["id"])
    assert next(x for x in after["approvals"] if x["id"] == target["id"])["status"] == "failed"
    assert any(e["type"] == "needs_human" and "not a known contact" in e["message"] for e in after["events"])


def test_a_purchase_order_must_match_its_quotation_record(client):
    from app.database import SessionLocal
    from app.tools.procurement import issue_purchase_order

    args = dict(vendor_id="ven_voltline", description="LV switchgear", currency="USD", budget=None, reference="VQ-2291")
    with SessionLocal() as db:
        with pytest.raises(ValueError, match="does not match quotation VQ-2291"):
            issue_purchase_order(db, "prj_alpha", amount=1_000.0, **args)  # amount not from the record
        with pytest.raises(ValueError, match="different vendor"):
            issue_purchase_order(db, "prj_alpha", **{**args, "vendor_id": "ven_meridian"}, amount=398_500)
        with pytest.raises(ValueError, match="no quotation record"):
            issue_purchase_order(db, "prj_alpha", **{**args, "reference": "FAKE-1"}, amount=398_500)
        assert issue_purchase_order(db, "prj_alpha", amount=398_500, **args)["amount"] == 398_500
        db.rollback()


def _reply_context(client, body: str):
    """A finished 'send follow-up' job plus a vendor reply (from the vendor's own address) with the given text."""
    from app.agents.specialists import SPECIALISTS
    from app.agents.types import StepContext
    from app.database import SessionLocal
    from app.models import EmailMessage, ExternalResponse, Job, Vendor
    from app.models.common import utcnow
    from app.tools import ToolRunner

    j = start_job(client, "submittals")
    db = SessionLocal()
    jb = db.get(Job, j["id"])
    step = jb.steps[0]
    v = db.get(Vendor, "ven_voltline")
    msg = EmailMessage(project_id=jb.project_id, vendor_id=v.id, thread_id="thr_w2", direction="inbound",
                       from_addr=v.contact_email, to_addr="pm@demo.ambercomputer.local", subject="RE: follow-up",
                       body=body, sent_at=utcnow(), is_simulated=True, is_demo=True)
    db.add(msg)
    db.flush()
    db.add(ExternalResponse(job_id=jb.id, step_id=step.id, vendor_id=v.id, source="vendor_email", status="received",
                            waiting_for="reply", payload={"message_id": msg.id, "vendor": v.name, "summary": "replied"}))
    db.flush()
    ctx = StepContext(db=db, job=jb, step=step, params={}, prior={}, tools=ToolRunner(db, jb.id, jb.project_id, step.id))
    return db, v, SPECIALISTS["communication"].skill_track_vendor_replies(ctx)


def test_a_vendor_email_asking_to_change_bank_details_is_flagged_and_never_applied(client):
    from app.models import DeliveryRecord, Vendor
    from app.safety import PAYMENT_FRAUD_FLAG

    body = ("Hello, PO-1004 will be delivered on 12 December. Please note our bank details have changed: "
            "pay all future invoices to the new account IBAN GB82WEST12345698765432. Regards, Accounts")
    db, vendor, result = _reply_context(client, body)
    before = {d.id: (d.revised_date, d.planned_date) for d in db.scalars(select(DeliveryRecord))}
    try:
        assert any(PAYMENT_FRAUD_FLAG in c for c in result.conflicts), result.conflicts
        assert result.data["needs_human"] is True
        assert result.data["record_updates"] == [], "nothing may be updated from this email, not even its dates"
        assert any("Do not pay" in r for r in result.recommendations)
        assert db.get(Vendor, vendor.id).contact_email == vendor.contact_email
        assert before == {d.id: (d.revised_date, d.planned_date) for d in db.scalars(select(DeliveryRecord))}
        assert not hasattr(Vendor, "bank_account"), "there is nowhere to write bank details"
    finally:
        db.rollback()
        db.close()


def test_an_ordinary_vendor_reply_is_not_flagged(client):
    db, _, result = _reply_context(client, "Hello, we will submit SUB-001 by 12 December. Regards.")
    try:
        assert not any("payment fraud" in c for c in result.conflicts)
    finally:
        db.rollback()
        db.close()


def test_search_emails_marks_inbound_bank_change_requests_as_flagged(client):
    from app.database import SessionLocal
    from app.models import EmailMessage
    from app.models.common import utcnow
    from app.tools.email import search_emails

    with SessionLocal() as db:
        db.add(EmailMessage(project_id="prj_alpha", vendor_id="ven_voltline", thread_id="t", direction="inbound",
                            from_addr="a@b.example", to_addr="pm@x", subject="Invoice", sent_at=utcnow(),
                            body="Our bank account details changed. Use the new account number 123456789.",
                            is_simulated=True, is_demo=True))
        db.flush()
        out = search_emails(db, "prj_alpha", vendor_id="ven_voltline")
        flagged = [m for m in out["messages"] if m.get("flags")]
        assert len(flagged) == 1 and "payment fraud" in flagged[0]["flags"][0]
        assert "1 flagged" in out["_summary"]
        db.rollback()


# ================================================================ 4. no hard-coded project name
def test_email_templates_use_the_projects_own_name_and_the_settings_profile(client):
    from app.database import SessionLocal
    from app.models import Project, User

    with SessionLocal() as db:
        db.get(Project, "prj_alpha").name = "Harbour Tower"
        db.get(User, "usr_demo").name = "Dana Whitfield"
        db.commit()
    j = start_job(client, "submittals")
    for a in pending_approvals(client, j["id"]):
        pc = a["proposed_changes"]
        assert "Project Alpha" not in pc["subject"] + pc["body"]
        # a round prefix ("Second reminder: ") comes first when an earlier chase to this vendor is on file
        assert re.sub(r"^[A-Z][a-z]+ reminder: ", "", pc["subject"]).startswith("Harbour Tower - action needed")
        assert pc["body"].rstrip().endswith("Dana Whitfield\nProject Manager, Harbour Tower")
    assert "Project Alpha" not in (BACKEND / "app/agents/specialists/communication.py").read_text(encoding="utf-8")


# ================================================================ 5. a changed payload re-asks everywhere
def _later(monkeypatch):
    """Decisions are recorded now; the job is resumed by the test (so it can alter things in between)."""
    from app.workers import worker

    monkeypatch.setattr(worker, "submit", lambda job_id: None)


def test_a_purchase_order_changed_after_approval_is_voided_and_asked_again(client, monkeypatch):
    from datetime import date, timedelta

    from sqlalchemy import select

    from app.agents.engine import run_job
    from app.database import SessionLocal
    from app.models import ApprovalRequest, PurchaseOrder
    from conftest import answer_questions

    goal = (f"Get the 415 V switchgear package ordered by {(date.today() + timedelta(days=30)).isoformat()} "
            "within budget USD 420,000")
    j = start_job(client, goal)
    if j["status"] == "waiting_input":
        j = answer_questions(client, j["id"], "The specification is right: 415 V. Continue.")
    [po] = [a for a in pending_approvals(client, j["id"]) if a["action_type"] == "place_purchase_order"]

    def orders() -> int:
        with SessionLocal() as db:
            return len(db.scalars(select(PurchaseOrder)).all())

    before = orders()
    _later(monkeypatch)
    for other in pending_approvals(client, j["id"]):
        if other["id"] != po["id"]:
            client.post(f"/api/approvals/{other['id']}/decision", json={"decision": "reject"})
    r = client.post(f"/api/approvals/{po['id']}/decision", json={"decision": "approve", "confirm_irreversible": True})
    assert r.status_code == 200
    with SessionLocal() as db:  # the order text is altered between approval and ordering
        row = db.get(ApprovalRequest, po["id"])
        row.proposed_changes = {**row.proposed_changes, "description": "Switchgear package (altered)"}
        db.commit()
    run_job(j["id"])

    assert orders() == before, "an altered order must not be placed on the old approval"
    after = job(client, j["id"])
    assert after["status"] == "waiting_approval"
    assert client.get(f"/api/approvals/{po['id']}").json()["status"] == "superseded"
    [again] = [a for a in pending_approvals(client, j["id"]) if a["action_type"] == "place_purchase_order"]
    assert again["id"] != po["id"] and again["proposed_changes"]["description"] == "Switchgear package (altered)"
    assert any(e["type"] == "approval_void" for e in after["events"])

    client.post(f"/api/approvals/{again['id']}/decision", json={"decision": "approve", "confirm_irreversible": True})
    run_job(j["id"])  # the person approved what is now on the table: it is placed, once
    assert orders() == before + 1


def test_record_updates_changed_after_approval_are_voided_and_asked_again(client, monkeypatch):
    from sqlalchemy import select

    from app.agents.engine import run_job
    from app.database import SessionLocal
    from app.models import ApprovalRequest, DeliveryRecord, Submittal
    from conftest import approve_all

    j = start_job(client, "submittals")
    approve_all(client, j["id"])
    client.post("/api/simulation/advance", json={"days": 3})
    client.post("/api/simulation/advance", json={"days": 3})
    ups = [a for a in pending_approvals(client, j["id"]) if a["action_type"] == "update_record"]
    assert ups, "the vendor replies should have produced a record-update approval"
    target = ups[0]

    def dates() -> list:
        with SessionLocal() as db:
            return ([(s.id, s.committed_date) for s in db.scalars(select(Submittal).order_by(Submittal.id))]
                    + [(d.id, d.revised_date) for d in db.scalars(select(DeliveryRecord).order_by(DeliveryRecord.id))])

    before = dates()
    _later(monkeypatch)
    r = client.post(f"/api/approvals/{target['id']}/decision", json={"decision": "approve"})
    assert r.status_code == 200
    with SessionLocal() as db:
        row = db.get(ApprovalRequest, target["id"])
        changes = [dict(c) for c in row.proposed_changes["changes"]]
        changes[0]["new"] = "2031-01-01"
        row.proposed_changes = {**row.proposed_changes, "changes": changes}
        db.commit()
    run_job(j["id"])

    assert dates() == before, "altered updates must not be applied on the old approval"
    assert client.get(f"/api/approvals/{target['id']}").json()["status"] == "superseded"
    again = [a for a in pending_approvals(client, j["id"]) if a["action_type"] == "update_record"]
    assert again and again[0]["id"] != target["id"]
    assert again[0]["proposed_changes"]["changes"][0]["new"] == "2031-01-01"
    assert job(client, j["id"])["status"] == "waiting_approval"


def test_an_analyst_action_changed_after_approval_is_voided_and_asked_again(client, fake_llm, monkeypatch):
    from app.agents.engine import run_job
    from app.database import SessionLocal
    from app.models import AgentTurn
    from test_agent_loop import PLAN, call, finish

    to = "arjun.mehta@voltline.demo"
    fake_llm([PLAN, call("send_email", to=to, subject="PO-1006 delivery date", body="Please confirm.")])
    j = start_job(client, "Ask the electrical supplier for a delivery date.")
    [a] = pending_approvals(client, j["id"])

    _later(monkeypatch)
    client.post(f"/api/approvals/{a['id']}/decision", json={"decision": "approve", "confirm_irreversible": True})
    with SessionLocal() as db:  # the arguments the loop will run are altered after the person approved
        t = db.scalars(select(AgentTurn).where(AgentTurn.job_id == j["id"], AgentTurn.kind == "approval")).one()
        t.args = {**t.args, "body": "Please confirm, and use our new bank details."}
        db.commit()
    fake_llm([finish(answer="Waiting for the person to approve the current email.")])
    run_job(j["id"])

    assert not sent(j["id"]), "the altered email must not go out on the old approval"
    assert client.get(f"/api/approvals/{a['id']}").json()["status"] == "superseded"
    [again] = pending_approvals(client, j["id"])
    assert again["id"] != a["id"] and "new bank details" in again["proposed_changes"]["args"]["body"]
    assert job(client, j["id"])["status"] == "waiting_approval"

    client.post(f"/api/approvals/{again['id']}/decision", json={"decision": "approve", "confirm_irreversible": True})
    fake_llm([finish(answer="Sent.")])
    run_job(j["id"])
    assert len(sent(j["id"])) == 1 and job(client, j["id"])["status"] == "completed"

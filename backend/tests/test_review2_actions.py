"""Second code review: approvals and actions (findings 1, 2, 8, 9 and three smaller items).

Each section names its finding. Everything is made up for the test; nothing here depends on demo names."""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest


# ---------------------------------------------------------------- shared helpers
@pytest.fixture
def alpha(client):
    """Project Alpha (seeded by `client`) with a session; everything a test adds is rolled back."""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Project

    with SessionLocal() as s:
        yield s, s.scalar(select(Project)).id
        s.rollback()


def _job_with_step(s, project_id, title, skill="send_approved_emails", specialist="communication"):
    from app.models import Job, JobPlan, JobStep

    job = Job(project_id=project_id, title=title, instruction=title, status="in_progress")
    s.add(job)
    s.flush()
    plan = JobPlan(job_id=job.id, understanding="", objectives=[], constraints=[], missing_information=[],
                   planner="test")
    s.add(plan)
    s.flush()
    step = JobStep(job_id=job.id, plan_id=plan.id, order_index=0, title=title, description="", skill=skill,
                   params={}, specialist=specialist, tools=[])
    s.add(step)
    s.flush()
    return job, step


def _vendor(s, project_id):
    from sqlalchemy import select

    from app.models import Vendor

    return next(v for v in s.scalars(select(Vendor).where(Vendor.project_id == project_id)) if v.contact_email)


def _approved_email(s, job, step, project_id, key, body):
    from app.models import ApprovalRequest
    from app.services.approvals import payload_digest

    v = _vendor(s, project_id)
    pc = {"to": v.contact_email, "subject": "Hello", "body": body, "vendor_id": v.id}
    a = ApprovalRequest(job_id=job.id, step_id=step.id, project_id=project_id, action_type="send_email",
                        title=f"Email {key}", description="d", reason="r", target=v.contact_email,
                        proposed_changes=pc, evidence=[], is_irreversible=True, idempotency_key=key,
                        status="approved", created_sim_day=0)
    a.payload_digest = payload_digest("send_email", pc)
    s.add(a)
    s.flush()
    return a, pc


def _emails_with_body(s, body):
    from sqlalchemy import func, select

    from app.models import EmailMessage

    return s.scalar(select(func.count()).select_from(EmailMessage).where(EmailMessage.body == body))


# ---------------------------------------------------------------- 1. the guard fails closed inside the runner
def test_a_retry_with_changed_content_is_refused_after_a_failed_first_attempt(alpha, monkeypatch):
    from app.tools.runner import TOOLS, ToolError, ToolRunner

    s, pid = alpha
    job, step = _job_with_step(s, pid, "retry tamper")
    a, pc = _approved_email(s, job, step, pid, "k_retry_tamper", "Approved text")
    runner = ToolRunner(s, job.id, pid, step.id)
    real = TOOLS["send_email"].fn

    def boom(*args, **kw):
        raise RuntimeError("smtp down")

    monkeypatch.setattr(TOOLS["send_email"], "fn", boom)
    with pytest.raises(ToolError, match="smtp down"):
        runner.run("send_email", idempotency_key="k_retry_tamper", **pc)
    monkeypatch.setattr(TOOLS["send_email"], "fn", real)
    with pytest.raises(ToolError, match="changed after it was approved"):
        runner.run("send_email", idempotency_key="k_retry_tamper", **{**pc, "body": "TAMPERED text"})
    assert _emails_with_body(s, "TAMPERED text") == 0
    assert a.status == "superseded"


def test_a_retry_with_unchanged_content_still_sends_exactly_once(alpha, monkeypatch):
    from app.tools.runner import TOOLS, ToolError, ToolRunner

    s, pid = alpha
    job, step = _job_with_step(s, pid, "retry same")
    a, pc = _approved_email(s, job, step, pid, "k_retry_same", "Unique retry text")
    runner = ToolRunner(s, job.id, pid, step.id)
    real = TOOLS["send_email"].fn
    monkeypatch.setattr(TOOLS["send_email"], "fn", lambda *x, **k: (_ for _ in ()).throw(RuntimeError("smtp down")))
    with pytest.raises(ToolError):
        runner.run("send_email", idempotency_key="k_retry_same", **pc)
    monkeypatch.setattr(TOOLS["send_email"], "fn", real)
    first = runner.run("send_email", idempotency_key="k_retry_same", **pc)
    again = runner.run("send_email", idempotency_key="k_retry_same", **pc)
    assert "message_id" in first and again.get("_duplicate_prevented") is True
    assert _emails_with_body(s, "Unique retry text") == 1


def test_a_retry_records_the_arguments_of_the_attempt_that_actually_ran(alpha, monkeypatch):
    from app.models import ToolExecution
    from app.tools.runner import TOOLS, ToolError, ToolRunner

    s, pid = alpha
    job, step = _job_with_step(s, pid, "retry input")
    _, pc = _approved_email(s, job, step, pid, "k_retry_input", "Original")
    runner = ToolRunner(s, job.id, pid, step.id)
    real = TOOLS["send_email"].fn
    monkeypatch.setattr(TOOLS["send_email"], "fn", lambda *x, **k: (_ for _ in ()).throw(RuntimeError("down")))
    with pytest.raises(ToolError):
        runner.run("send_email", idempotency_key="k_retry_input", **pc)
    monkeypatch.setattr(TOOLS["send_email"], "fn", real)
    with pytest.raises(ToolError):
        runner.run("send_email", idempotency_key="k_retry_input", **{**pc, "body": "Edited"})
    ex = s.query(ToolExecution).filter_by(idempotency_key="k_retry_input").one()
    assert ex.input["body"] == "Edited"


def test_a_keyed_external_call_with_no_approval_behind_it_is_refused_in_the_runner(alpha):
    from app.tools.runner import ToolError, ToolRunner

    s, pid = alpha
    job, step = _job_with_step(s, pid, "orphan")
    v = _vendor(s, pid)
    with pytest.raises(ToolError, match="no approval on record"):
        ToolRunner(s, job.id, pid, step.id).run(
            "send_email", idempotency_key="k_orphan", to=v.contact_email, subject="s", body="b", vendor_id=v.id)


def test_an_approval_for_a_different_action_type_does_not_cover_a_send(alpha):
    from app.tools.runner import ToolError, ToolRunner

    s, pid = alpha
    job, step = _job_with_step(s, pid, "wrong type")
    a, pc = _approved_email(s, job, step, pid, "k_wrong_type", "Text")
    a.action_type = "update_record"
    s.flush()
    with pytest.raises(ToolError, match="not an approval for this kind of action"):
        ToolRunner(s, job.id, pid, step.id).run("send_email", idempotency_key="k_wrong_type", **pc)
    assert _emails_with_body(s, "Text") == 0


def test_a_direct_call_with_no_runner_context_is_not_judged_by_an_unrelated_approval(alpha):
    """Outside the runner there is no execution to tie to an approval (a script, a unit test): the provenance
    rules in app/safety.py still apply, but the approval guard has nothing to judge."""
    from app.services.approvals import guard_tool_execution

    s, pid = alpha
    job, step = _job_with_step(s, pid, "direct")
    _approved_email(s, job, step, pid, "k_direct", "Some text")
    assert "current_execution_id" not in s.info
    guard_tool_execution(s, "send_email", "send_email",
                         {"to": "b@x.test", "subject": "Hi", "body": "Different", "vendor_id": None})


def test_the_runner_clears_its_context_when_the_tool_ends(alpha):
    from app.tools.runner import ToolRunner

    s, pid = alpha
    job, step = _job_with_step(s, pid, "context")
    a, pc = _approved_email(s, job, step, pid, "k_context", "Context text")
    ToolRunner(s, job.id, pid, step.id).run("send_email", idempotency_key="k_context", **pc)
    assert "current_execution_id" not in s.info


# ---------------------------------------------------------------- 2. record updates only on an approved request
def _update_ctx(s, pid, job, step, record_id, status, skill_key="update_records"):
    from app.models import ApprovalRequest
    from app.tools.runner import ToolRunner

    ch = [{"record_type": "delivery", "record_id": record_id, "ref": "X", "field": "revised_date", "old": None,
           "new": "2031-01-01", "source": "V"}]
    key = f"{job.id}:{skill_key}:{step.id}"
    s.add(ApprovalRequest(job_id=job.id, step_id=step.id, project_id=pid, action_type="update_record", title="t",
                          description="", reason="", target="", proposed_changes={"changes": ch}, evidence=[],
                          is_irreversible=False, idempotency_key=key, status=status, created_sim_day=0))
    s.flush()
    return SimpleNamespace(db=s, job=job, step=step, project_id=pid, params={}, llm=None,
                           prior={"track_vendor_replies": {"record_updates": ch}},
                           tools=ToolRunner(s, job.id, pid, step.id))


def _open_delivery(s, pid):
    from sqlalchemy import select

    from app.models import DeliveryRecord

    return s.scalars(select(DeliveryRecord).where(DeliveryRecord.project_id == pid,
                                                  DeliveryRecord.status != "delivered")).first()


@pytest.mark.parametrize("status", ["superseded", "failed", "voided", "pending_review"])
def test_the_document_agent_does_not_update_records_on_an_approval_that_is_not_approved(alpha, status):
    from app.agents.specialists.document import DocumentIntelligenceAgent

    s, pid = alpha
    d = _open_delivery(s, pid)
    before = d.revised_date
    job, step = _job_with_step(s, pid, "u" + status, "update_project_records", "document")
    ctx = _update_ctx(s, pid, job, step, d.id, status)
    res = DocumentIntelligenceAgent().skill_update_project_records(ctx)
    assert d.revised_date == before
    assert "Updated" not in res.summary and status in res.summary
    assert res.data["applied"] == []


@pytest.mark.parametrize("status", ["approved", "executed"])
def test_the_document_agent_still_updates_records_on_an_approved_request(alpha, status):
    from app.agents.specialists.document import DocumentIntelligenceAgent

    s, pid = alpha
    d = _open_delivery(s, pid)
    job, step = _job_with_step(s, pid, "ok" + status, "update_project_records", "document")
    ctx = _update_ctx(s, pid, job, step, d.id, status)
    res = DocumentIntelligenceAgent().skill_update_project_records(ctx)
    assert d.revised_date == date(2031, 1, 1) and "Updated 1 project record" in res.summary


class _NoTools:
    def __init__(self):
        self.ran = []

    def run(self, name, **kw):
        self.ran.append(name)
        raise AssertionError(f"{name} must not run")


@pytest.mark.parametrize("status", ["superseded", "failed"])
def test_the_procurement_agent_does_not_place_an_order_on_an_approval_that_is_not_approved(alpha, status):
    from app.agents.specialists.procurement import ProcurementAgent
    from app.models import ApprovalRequest

    s, pid = alpha
    job, step = _job_with_step(s, pid, "po " + status, "draft_purchase_order", "procurement")
    best = {"id": "q1", "vendor": "V", "vendor_id": "v1", "reference": "R1", "amount": 100.0, "currency": "USD"}
    key = f"{job.id}:purchase_order:q1"
    pc = {"vendor": "V", "vendor_id": "v1", "reference": "R1", "quotation_id": "q1", "description": "Pkg",
          "amount": 100.0, "currency": "USD", "budget": None}
    s.add(ApprovalRequest(job_id=job.id, step_id=step.id, project_id=pid, action_type="place_purchase_order",
                          title="t", description="", reason="", target="V", proposed_changes=pc, evidence=[],
                          is_irreversible=True, idempotency_key=key, status=status, created_sim_day=0))
    s.flush()
    tools = _NoTools()
    ctx = SimpleNamespace(db=s, job=job, step=step, project_id=pid, params={}, llm=None, tools=tools,
                          prior={"purchase_recommendation": {"recommended": best},
                                 "compare_quotations": {"comparison": [{"id": "q1"}]}})
    res = ProcurementAgent().skill_draft_purchase_order(ctx)
    assert tools.ran == [] and res.data.get("purchase_order") is None
    assert status in res.summary and "not placed" in res.summary


# ---------------------------------------------------------------- 8. currency in the recommendation
def _bid(amount, currency):
    return {"price": {"amount": amount, "currency": currency, "quote": "q", "page": 1}, "fx_rates": [],
            "price_basis": {"delivered": True, "code": "DAP", "text": "DAP"},
            "lead_time": {"days": 70, "delivered": True, "quote": "l", "page": 1}}


FX = [{"from": "EUR", "to": "USD", "rate": 1.1, "quote": "1 EUR = 1.10 USD", "page": 1}]


def _recommend(s, bids, fx, params, target, with_target_key=False, terms=None):
    from app.agents.specialists.procurement import ProcurementAgent
    from app.extraction.bid_review import review_bid

    rows = []
    for vendor, amount, cur in bids:
        r = review_bid(_bid(amount, cur), {"fx_rates": fx}, order_date=date(2027, 1, 1),
                       decision_date=date(2027, 1, 1), target_currency=target)
        rows.append({"id": vendor, "vendor": vendor, "reference": "Q-" + vendor, "vendor_id": None,
                     "checks": [{"key": "k", "requirement": "Flow", "result": "pass", "reason": ""}], "review": r,
                     "amount": amount, "currency": cur, "document_id": None, "lead_time_weeks": 10,
                     "compliant": True, "fails": 0, "unknowns": 0, "terms": terms})
    reqs = [{"key": "k", "label": "Flow", "kind": "quantity", "dimension": "flow", "operator": ">=", "value": 1,
             "unit": "l/s", "base": 1, "page": 1, "quote": "x"}]
    review = {"fx_rates": fx, **({"target_currency": target} if with_target_key else {})}
    ctx = SimpleNamespace(
        params=params, db=s, job=SimpleNamespace(instruction="", id="j"), project_id="p", tools=None, llm=None,
        step=SimpleNamespace(id="s"),
        prior={"check_technical_specs": {"requirements": reqs},
               "compare_quotations": {"comparison": rows, "requirements": reqs, "bid_review": review}})
    return ProcurementAgent().skill_purchase_recommendation(ctx)


@pytest.mark.parametrize("with_key", [False, True])
def test_no_budget_but_a_stated_rate_still_compares_and_recommends(alpha, with_key):
    s, _ = alpha
    r = _recommend(s, [("A", 100_000, "USD"), ("B", 120_000, "USD"), ("C", 90_000, "EUR")], FX, {}, "USD", with_key)
    assert "no document states an exchange rate" not in r.summary
    assert r.data["recommended_quotation_id"] == "C"  # EUR 90,000 = USD 99,000, the lowest
    by = {x["id"]: x for x in r.data["ranking"]}
    assert by["C"]["compliant_total"] == pytest.approx(99_000) and by["C"]["currency"] == "USD"
    assert all(x["comparable"] for x in r.data["ranking"])


def test_a_budget_in_another_currency_than_most_bids_labels_every_figure_in_its_own_currency(alpha):
    s, _ = alpha
    r = _recommend(s, [("A", 300_000, "USD"), ("B", 280_000, "EUR"), ("C", 290_000, "EUR")], FX,
                   {"budget": 320_000, "currency": "USD"}, "EUR")
    by = {x["id"]: x for x in r.data["ranking"]}
    assert (by["B"]["compliant_total"], by["B"]["currency"]) == (pytest.approx(308_000), "USD")
    assert (by["A"]["compliant_total"], by["A"]["currency"]) == (pytest.approx(300_000), "USD")
    assert r.data["recommended_quotation_id"] == "A"
    assert "USD 280,000" not in " ".join(f"{x['currency']} {x['compliant_total']:,.0f}" for x in by.values())


def test_the_ranking_keeps_a_figure_in_the_currency_it_was_computed_in_without_a_rate():
    from app.extraction.bid_review import rank_bids

    ok = {"result": "pass", "key": "k", "requirement": "r", "reason": ""}
    row = lambda i, total, cur, fig, fig_cur: {  # noqa: E731
        "id": i, "vendor": i, "reference": i, "checks": [ok],
        "review": {"normalised": {"compliant_total": total, "compliant_currency": cur, "in_budget_currency": fig,
                                  "in_currency": fig_cur}, "timing": {"verdict": "meets"}, "additions": [],
                   "flags": []}}
    out = rank_bids([row("e", 280_000, "EUR", 280_000, "EUR"), row("u", 300_000, "USD", 300_000, "USD")],
                    target_currency="USD")
    eur = next(x for x in out["ranked"] if x["id"] == "e")
    assert eur["currency"] == "EUR" and eur["comparable"] is False  # never relabelled as USD
    out = rank_bids([row("e", 280_000, "EUR", 280_000, "EUR"), row("u", 300_000, "USD", 300_000, "USD")],
                    target_currency="USD", fx_rates=FX)
    eur = next(x for x in out["ranked"] if x["id"] == "e")
    assert eur["currency"] == "USD" and eur["compliant_total"] == pytest.approx(308_000) and eur["comparable"]


@pytest.mark.parametrize("currency", ["EUR", None])
def test_the_budget_is_not_claimed_when_the_price_cannot_be_compared_with_it(alpha, currency):
    s, _ = alpha
    r = _recommend(s, [("B", 900_000, currency)], [], {"budget": 420_000, "currency": "USD"}, currency)
    assert r.data["recommended_quotation_id"] == "B"
    assert "and the budget" not in r.summary and "budget was not checked" in r.summary
    assert r.data["budget_checked"] is False and r.data["flags"]


def test_the_budget_is_claimed_when_a_comparable_figure_is_within_it(alpha):
    s, _ = alpha
    r = _recommend(s, [("A", 300_000, "USD")], [], {"budget": 420_000, "currency": "USD"}, "USD")
    assert "and the budget" in r.summary and r.data["budget_checked"] is True


def test_the_purchase_order_reason_says_the_budget_was_not_checked_when_it_was_not(alpha):
    from app.agents.specialists.procurement import ProcurementAgent
    from app.tools.runner import ToolRunner

    s, pid = alpha
    rec = _recommend(s, [("B", 900_000, "EUR")], [], {"budget": 420_000, "currency": "USD"}, "EUR")
    job, step = _job_with_step(s, pid, "po reason", "draft_purchase_order", "procurement")
    ctx = SimpleNamespace(db=s, job=job, step=step, project_id=pid, params={}, llm=None,
                          tools=ToolRunner(s, job.id, pid, step.id),
                          prior={"purchase_recommendation": rec.data,
                                 "compare_quotations": {"comparison": [{"id": "B"}]}})
    ask = ProcurementAgent().skill_draft_purchase_order(ctx).data["approval_requests"][0]
    assert "and the budget" not in ask["reason"] and "budget was not checked" in ask["reason"]


# ---------------------------------------------------------------- 9. overdue deliveries with no revised date
def _overdue_delivery(s, pid, days_overdue):
    from app import clock

    d = _open_delivery(s, pid)
    d.item = "Zeta widget crates"  # a name nothing else in the project carries
    d.planned_date = clock.today(s) - timedelta(days=days_overdue)
    d.revised_date, d.status = None, "in_transit"
    s.commit()
    return d


def _delivery_ctx(s, pid, job, step):
    from app.tools.runner import ToolRunner

    return SimpleNamespace(db=s, job=job, step=step, project_id=pid, params={}, llm=None, prior={},
                           tools=ToolRunner(s, job.id, pid, step.id))


def test_the_delivery_review_reports_an_overdue_delivery_that_has_no_revised_date(alpha):
    from app.agents.invariants import violations
    from app.agents.specialists.procurement import ProcurementAgent

    s, pid = alpha
    d = _overdue_delivery(s, pid, 9)
    job, step = _job_with_step(s, pid, "overdue", "review_delivery_status", "procurement")
    res = ProcurementAgent().skill_review_delivery_status(_delivery_ctx(s, pid, job, step))
    ids = {x["id"]: x for x in res.data["past_due"]}
    assert d.id in ids and ids[d.id]["days_late"] == 9 and ids[d.id]["revised_date"] is None
    assert d.item in res.summary and "9" in res.summary
    assert violations("review_delivery_status", res.data) == []


def test_the_delivery_invariant_rejects_a_past_due_row_that_is_not_late():
    from app.agents.invariants import violations

    data = {"deliveries": [{"id": "d1"}], "delayed": [],
            "past_due": [{"id": "d1", "po_number": "PO-1", "days_late": 0}, {"id": "zz", "po_number": "PO-2",
                                                                          "days_late": 4}]}
    out = violations("review_delivery_status", data)
    assert any("PO-1" in v for v in out) and any("PO-2" in v for v in out)


def test_the_read_tool_counts_an_overdue_delivery_as_delayed(alpha):
    s, pid = alpha
    job, step = _job_with_step(s, pid, "read tool", "review_delivery_status", "procurement")
    n0 = int(_delivery_summary(s, pid, job, step).split(" delayed")[0].split(", ")[-1])
    _overdue_delivery(s, pid, 9)
    n1 = int(_delivery_summary(s, pid, job, step).split(" delayed")[0].split(", ")[-1])
    assert n1 == n0 + 1


def _delivery_summary(s, pid, job, step):
    from app.tools.runner import ToolRunner

    return ToolRunner(s, job.id, pid, step.id).run("read_delivery_records")["_summary"]


def _run_job(s, pid, text):
    from app.agents.engine import run_job
    from app.models import Job

    j = Job(project_id=pid, title=text, instruction=text, status="queued")
    s.add(j)
    s.commit()
    run_job(j.id)
    s.expire_all()
    return s.get(Job, j.id)


@pytest.mark.parametrize("text", [
    "Which deliveries are late?",
    "Chase the vendors with late deliveries",
    "Email the vendors whose deliveries are more than 5 days late",
])
def test_common_late_delivery_requests_include_an_overdue_delivery_with_no_revised_date(alpha, text):
    import json

    s, pid = alpha
    d = _overdue_delivery(s, pid, 9)
    po = d.purchase_order.po_number
    job = _run_job(s, pid, text)
    seen = " ".join((st.result_summary or "") + json.dumps(
        {k: v for k, v in (st.result_data or {}).items() if k != "data"}, default=str) + json.dumps(
        {k: v for k, v in ((st.result_data or {}).get("data") or {}).items() if k != "deliveries"}, default=str)
        for st in job.steps)  # everything said about items, but not the raw list of every delivery
    assert po in seen or d.item in seen, f"{text!r}: {[st.skill for st in job.steps]}"
    assert "to None" not in seen


# ---------------------------------------------------------------- can wait: replacement approvals show the new content
def test_a_replacement_approval_shows_the_new_recipient_not_the_old_one(alpha):
    from app.services.approvals import void_for_changed_payload

    s, pid = alpha
    job, step = _job_with_step(s, pid, "replace email")
    a, pc = _approved_email(s, job, step, pid, "k_replace_mail", "Body")
    a.title, a.target = f"Email {pc['to']}: Hello", pc["to"]
    a.description = f"Send a reminder to {pc['to']}."
    a.proposed_changes = {**pc, "summary": [f"To: {pc['to']}", "Subject: Hello"]}
    s.flush()
    new = {**pc, "to": "someone.else@example.test"}
    proposal = void_for_changed_payload(s, a, "it changed", payload=new)
    assert proposal["target"] == "someone.else@example.test"
    assert pc["to"] not in proposal["title"] and "someone.else@example.test" in proposal["title"]
    assert proposal["proposed_changes"]["summary"][0] == "To: someone.else@example.test"
    assert "What changed" in proposal["description"] and pc["to"] in proposal["description"].split("What changed")[1]
    assert pc["to"] not in proposal["description"].split("What changed")[0]


def test_a_replacement_approval_shows_the_new_amount(alpha):
    from app.models import ApprovalRequest
    from app.services.approvals import payload_digest, void_for_changed_payload

    s, pid = alpha
    job, step = _job_with_step(s, pid, "replace po")
    pc = {"vendor": "V", "vendor_id": "v1", "reference": "R1", "description": "Pkg", "amount": 100000.0,
          "currency": "USD", "summary": ["Supplier: V", "Amount: USD 100,000"]}
    a = ApprovalRequest(job_id=job.id, step_id=step.id, project_id=pid, action_type="place_purchase_order",
                        title="Place purchase order, USD 100,000", description="Order at USD 100,000.", reason="r",
                        target="V", proposed_changes=pc, evidence=[], is_irreversible=True,
                        idempotency_key="k_replace_po", status="approved", created_sim_day=0)
    a.payload_digest = payload_digest("place_purchase_order", pc)
    s.add(a)
    s.flush()
    proposal = void_for_changed_payload(s, a, "price changed",
                                        payload={"vendor_id": "v1", "reference": "R1", "description": "Pkg",
                                                 "amount": 120000.0, "currency": "USD"})
    assert "120,000" in proposal["title"] and "100,000" not in proposal["title"]
    assert proposal["proposed_changes"]["summary"][1] == "Amount: USD 120,000"
    assert proposal["proposed_changes"]["amount"] == 120000.0


# ---------------------------------------------------------------- can wait: the order tool compares like with like
def test_the_order_tool_refuses_a_budget_in_another_currency(alpha):
    from app.tools.procurement import issue_purchase_order

    s, pid = alpha
    with pytest.raises(ValueError, match="currency"):
        issue_purchase_order(s, pid, vendor_id=_vendor(s, pid).id, description="Pkg", amount=400_000,
                             currency="EUR", budget=420_000, budget_currency="USD", reference="R1")


def test_the_order_tool_still_checks_the_amount_against_a_budget_in_the_same_currency(alpha):
    from app.tools.procurement import issue_purchase_order

    s, pid = alpha
    with pytest.raises(ValueError, match="over the budget"):
        issue_purchase_order(s, pid, vendor_id=_vendor(s, pid).id, description="Pkg", amount=455_000,
                             currency="USD", budget=400_000, budget_currency="USD", reference="R1")

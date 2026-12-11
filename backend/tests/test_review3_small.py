"""Small findings of the third review: analyst emails, replacement headings, unknown currency in the ranking,
and an exchange rate that only the recommended bid states."""
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from test_review_inbox import _approved_email, _job_with_step, alpha  # noqa: F401

from app.models import ApprovalRequest


def test_the_email_sender_leaves_the_analysts_own_emails_alone(alpha):  # noqa: F811
    from app.agents.specialists.communication import CommunicationAgent

    s, pid = alpha
    job, step = _job_with_step(s, pid, "mixed job")
    a = _approved_email(s, job, step, "k_mixed", "Text")
    a.proposed_changes = {"tool": "send_email", "args": dict(a.proposed_changes)}
    s.flush()

    class NoTools:
        def run(self, *a, **k):
            pytest.fail("the analyst's email must not be sent by this step")

    CommunicationAgent.__new__(CommunicationAgent).skill_send_approved_emails(
        SimpleNamespace(db=s, job=job, step=step, tools=NoTools(), project_id=pid, prior={}, params={}))
    assert a.status == "approved"


def test_the_loops_replacement_request_names_the_new_recipient(alpha):  # noqa: F811
    from app.agents.loop import _resolve_approval
    from app.models import AgentTurn
    from app.services.approvals import payload_digest

    s, pid = alpha
    job, step = _job_with_step(s, pid, "loop heading")
    a = _approved_email(s, job, step, "k_heading", "Text")
    a.title = "Send an email to A@x.test: Hello"
    a.proposed_changes = {"tool": "send_email", "args": {"to": "A@x.test", "subject": "Hello", "body": "Text"}}
    a.payload_digest = payload_digest("send_email", a.proposed_changes)
    s.flush()
    turn = AgentTurn(job_id=job.id, step_id=step.id, index=0, kind="approval", tool_name="send_email",
                     args={"to": "b@x.test", "subject": "Hello", "body": "Text"}, approval_key=a.idempotency_key)
    assert _resolve_approval(SimpleNamespace(db=s, job=job, step=step, tools=None), turn).status == "waiting_approval"
    fresh = s.scalar(select(ApprovalRequest).where(ApprovalRequest.idempotency_key == "k_heading:r1"))
    assert fresh.target == "b@x.test" and "b@x.test" in fresh.title and "A@x.test" not in fresh.title
    assert fresh.proposed_changes["args"]["to"] == "b@x.test"


def test_a_bid_with_no_currency_is_not_labelled_with_the_budget_currency():
    from app.extraction.bid_review import _figure_for_ranking

    row = {"review": {"normalised": {"compliant_total": 900000.0, "compliant_currency": None,
                                     "in_budget_currency": 900000.0, "in_currency": None}}}
    assert _figure_for_ranking(row, "USD", []) == (900000.0, None)


def test_a_rate_only_the_bid_states_reaches_the_purchase_order(alpha):  # noqa: F811
    import test_review2_actions as t2

    from app.agents.specialists.procurement import ProcurementAgent
    from app.tools.runner import ToolRunner

    s, pid = alpha
    rec = t2._recommend(s, [("B", 90_000, "EUR")], [], {"budget": 120_000, "currency": "USD"}, "EUR",
                        terms={"fx_rates": t2.FX})
    assert rec.data["recommended"]["terms"]["fx_rates"] == t2.FX and rec.data["budget_checked"] is True
    job, step = _job_with_step(s, pid, "po rate")
    ctx = SimpleNamespace(db=s, job=job, step=step, project_id=pid, params={}, llm=None,
                          tools=ToolRunner(s, job.id, pid, step.id),
                          prior={"purchase_recommendation": rec.data, "compare_quotations": {"comparison": [{"id": "B"}]}})
    ask = ProcurementAgent().skill_draft_purchase_order(ctx).data["approval_requests"][0]
    assert "and the budget" in ask["reason"] and "was not checked" not in str(ask)
    assert ask["proposed_changes"]["budget"] == pytest.approx(120_000 / 1.10, abs=1)

"""Two jobs, one request: do not ask the world for the same thing twice.

Idempotency keys stop ONE job repeating its own action. They cannot see that another job already asked a vendor
about the same late item, or already has an order waiting for the same quotation. These checks run when a job is
about to PROPOSE such an action (never when it executes), so the person is not asked twice, and the step result
says in plain words what was left out and why. All dates are the business clock (simulated days included).
"""
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.models import ApprovalRequest, Job, PurchaseOrder
from app.simulation.clock import current_day

OPEN = ("pending", "approved")  # a request nobody has finished with: still going to happen
CLOSED_PO = ("cancelled", "canceled", "void", "voided", "rejected")  # an order that no longer stands


def _when(db: Session, a: ApprovalRequest) -> date:
    return clock.today(db) - timedelta(days=max(0, current_day(db) - (a.created_sim_day or 0)))


def _by(db: Session, a: ApprovalRequest) -> str:
    job = db.get(Job, a.job_id)
    return f"{job.title[:50]} ({a.job_id})" if job else a.job_id


def already_chased(db: Session, project_id: str, job_id: str, vendor_id: str, items: list[dict]) -> dict[tuple, str]:
    """{(kind, id): 'already chased by <job> on <date>, not sent again'} for the items of this vendor that another job
    already emailed about today (business day) or still has waiting for approval."""
    today_no = current_day(db)
    wanted = {(i["kind"], i["id"]) for i in items}
    out: dict[tuple, str] = {}
    for a in db.scalars(select(ApprovalRequest).where(
            ApprovalRequest.project_id == project_id, ApprovalRequest.action_type == "send_email",
            ApprovalRequest.job_id != job_id, ApprovalRequest.status.in_((*OPEN, "executed")))):
        pc = a.proposed_changes or {}
        if pc.get("vendor_id") != vendor_id:
            continue
        if a.status == "executed" and (a.created_sim_day or 0) != today_no:
            continue  # sent on an earlier business day: a new reminder is a new action
        for it in pc.get("items") or []:
            key = (it.get("kind"), it.get("id"))
            if key in wanted and key not in out:
                verb = "sent" if a.status == "executed" else "waiting for approval"
                out[key] = f"already chased by {_by(db, a)} on {_when(db, a).isoformat()} ({verb}), not sent again"
    return out


def already_ordered(db: Session, project_id: str, job_id: str, quotation_id: str, reference: str) -> str | None:
    """Why this quotation must not be ordered again: an open purchase order for it, or another job's order request
    for it that is waiting or done. A cancelled or voided order does not count, so a person can re-order."""
    for po in db.scalars(select(PurchaseOrder).where(PurchaseOrder.project_id == project_id)):
        if f"(quotation {reference})" in (po.description or "") and (po.status or "").lower() not in CLOSED_PO:
            return f"quotation {reference} was already ordered as {po.po_number} (status {po.status}), not ordered again"
    for a in db.scalars(select(ApprovalRequest).where(
            ApprovalRequest.project_id == project_id, ApprovalRequest.action_type == "place_purchase_order",
            ApprovalRequest.job_id != job_id, ApprovalRequest.status.in_((*OPEN, "executed")))):
        if (a.proposed_changes or {}).get("quotation_id") == quotation_id:
            return (f"an order for quotation {reference} was already requested by {_by(db, a)} on "
                    f"{_when(db, a).isoformat()}, not requested again")
    return None

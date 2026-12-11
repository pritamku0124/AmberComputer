"""Approval requests: creating them, who may decide them, and keeping them honest.

* Idempotent: the same proposal (same idempotency key) never creates two requests,
  so re-running a step after a restart cannot duplicate approvals.
* Named approver: the SERVER decides who approves (AMBER_APPROVER, AMBER_APPROVER_TOKEN). Once a token is
  set, both doors need it (MCP: approver_token, web: X-Approver-Token), so the client that submitted a job cannot
  approve its own email. With no token set, MCP cannot decide and the web UI acts as the local user.
* Payload digest: a sha256 of the exact action (recipients, subject, body, amounts) is stored when approval is
  requested and re-computed before the action runs. A different digest voids the approval; a person is asked again.
"""
import hashlib
import hmac
import json
import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import ApprovalRequest, Job, JobStep, ToolExecution
from app.models.common import utcnow
from app.services.journal import add_event, log_activity
from app.services.notify import notify
from app.services.approvers import view as approvers_view
from app.simulation.clock import current_day

# ---------------------------------------------------------------- payload digest
def canonical_payload(action_type: str, pc: dict | None) -> dict:
    """The part of an action a person actually approves: who it goes to, what it says, what it costs.
    Only these fields are hashed, so harmless notes (warnings, summaries) can change without voiding anything.
    Works on a proposal (`proposed_changes`) and on the arguments of the tool that will execute it."""
    pc = pc or {}
    if isinstance(pc.get("args"), dict) and pc.get("tool"):  # an action the analyst asked for: its arguments
        pc = {**pc["args"]}
    if action_type == "send_email":
        return {"to": ",".join(sorted(a.strip().lower() for a in str(pc.get("to") or "").replace(";", ",").split(",")
                                      if a.strip())),
                "subject": pc.get("subject") or "", "body": pc.get("body") or "", "vendor_id": pc.get("vendor_id")}
    if action_type == "place_purchase_order":
        return {"vendor_id": pc.get("vendor_id"), "reference": pc.get("reference"),
                "description": pc.get("description"), "amount": _num(pc.get("amount")),
                "currency": pc.get("currency")}
    if action_type == "update_record":
        changes = pc.get("changes") if "changes" in pc else [
            {"record_type": pc.get("record_type"), "record_id": pc.get("record_id"), "field": pc.get("field"),
             "new": pc.get("value")}]
        return {"changes": sorted(({"record_type": c.get("record_type"), "record_id": c.get("record_id"),
                                    "field": c.get("field"), "new": c.get("new")} for c in changes or []),
                                  key=lambda c: json.dumps(c, sort_keys=True, default=str))}
    return {k: v for k, v in pc.items() if k not in ("summary", "warnings", "flagged")}


def _num(v):
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return v


def payload_digest(action_type: str, pc: dict | None) -> str:
    raw = json.dumps(canonical_payload(action_type, pc), sort_keys=True, default=str, ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _base_key(key: str) -> str:
    return re.sub(r":r\d+$", "", key)


def _revision(key: str) -> int:
    m = re.search(r":r(\d+)$", key)
    return int(m.group(1)) if m else 0


def latest_revision(db: Session, key: str) -> ApprovalRequest | None:
    """The newest approval for an action: the original, or its replacement (key:r1, key:r2...) after a void.
    Specialists look the approval up through this, so a voided request is followed by the one that replaced it."""
    base = _base_key(key)
    rows = list(db.scalars(select(ApprovalRequest).where(
        (ApprovalRequest.idempotency_key == base) | ApprovalRequest.idempotency_key.like(f"{base}:r%"))))
    return max(rows, key=lambda r: _revision(r.idempotency_key), default=None)


def void_reason(a: ApprovalRequest, pc: dict | None = None) -> str | None:
    """Why this approved action must NOT run (None = it may). `pc`: the payload about to be executed
    (defaults to what is stored on the approval)."""
    if a.status not in ("approved", "executed"):
        return f"the approval is {a.status}, not approved"
    if a.status == "approved" and a.payload_digest and payload_digest(a.action_type, pc or a.proposed_changes) != a.payload_digest:
        return "the action changed after it was approved (its content no longer matches what the person saw)"
    return None


def _with_payload(pc: dict | None, payload: dict | None) -> dict | None:
    """The proposal's changes with the content that was ACTUALLY about to run laid over them, so a person is
    asked about what would really happen. Handles the tool form ({"tool", "args"}) and the flat form."""
    if not payload:
        return pc
    pc = dict(pc or {})
    if isinstance(pc.get("args"), dict) and pc.get("tool"):
        return {**pc, "args": {**pc["args"], **payload}}
    return {**pc, **payload}


def _amount_forms(v) -> list[str]:
    n = _num(v)
    if not isinstance(n, float):
        return []
    return [f"{n:,.2f}", f"{n:,.0f}"] if abs(n - round(n)) > 1e-9 else [f"{n:,.0f}", f"{n:,.2f}"]


def _swaps_and_changes(action_type: str, old_pc: dict | None, new_pc: dict | None) -> tuple[list[tuple[str, str]], list[str]]:
    """(text to swap in the old request's wording, plain sentences about what is different). Built only from the
    canonical fields a person approves, so a harmless note never shows up as a change."""
    old, new = canonical_payload(action_type, old_pc), canonical_payload(action_type, new_pc)
    old_pc, new_pc = ((pc.get("args") if (pc or {}).get("tool") and isinstance(pc.get("args"), dict) else pc)
                      for pc in (old_pc, new_pc))  # the tool form keeps its content under "args"
    swaps: list[tuple[str, str]] = []
    changes: list[str] = []
    if action_type == "send_email":
        for key, label in (("to", "recipient"), ("subject", "subject")):
            if old.get(key) != new.get(key):
                raw_old = str((old_pc or {}).get(key) or old.get(key) or "")
                raw_new = str((new_pc or {}).get(key) or new.get(key) or "")
                if raw_old and raw_new:
                    swaps.append((raw_old, raw_new))
                changes.append(f"{label}: {old.get(key) or '(none)'} -> {new.get(key) or '(none)'}")
        if old.get("body") != new.get("body"):
            changes.append("the message text was edited")
    elif action_type == "place_purchase_order":
        if old.get("amount") != new.get("amount") or old.get("currency") != new.get("currency"):
            for o, n in zip(_amount_forms(old.get("amount")), _amount_forms(new.get("amount"))):
                if old.get("currency") != new.get("currency") and old.get("currency") and new.get("currency"):
                    swaps.append((f"{old['currency']} {o}", f"{new['currency']} {n}"))
                swaps.append((o, n))
            changes.append(f"price: {old.get('currency') or ''} {old.get('amount')} -> "
                           f"{new.get('currency') or ''} {new.get('amount')}".replace("  ", " "))
        for key, label in (("reference", "quotation"), ("vendor_id", "supplier"), ("description", "description")):
            if old.get(key) != new.get(key):
                if key == "reference" and old.get(key) and new.get(key):
                    swaps.append((str(old[key]), str(new[key])))
                changes.append(f"{label}: {old.get(key)} -> {new.get(key)}")
    elif old != new:
        changes.append("the details of the action changed")
    return swaps, changes


def _swap(text, swaps: list[tuple[str, str]]):
    if not isinstance(text, str):
        return text
    for o, n in swaps:
        text = text.replace(o, n)
    return text


def _refreshed(a: ApprovalRequest, pc: dict | None, payload: dict | None) -> dict:
    """The replacement's heading, target, description and summary lines, rebuilt for the content that will run:
    a person must never see the old recipient or amount in the title and the new one only in the details."""
    new_pc = _with_payload(pc, payload)
    swaps, changes = _swaps_and_changes(a.action_type, pc, new_pc)
    title, target, description = _swap(a.title, swaps), _swap(a.target, swaps), _swap(a.description, swaps)
    if a.action_type == "send_email" and payload and payload.get("to"):
        target = str(payload["to"])
    if isinstance(new_pc, dict) and isinstance(new_pc.get("summary"), list):
        new_pc = {**new_pc, "summary": [_swap(x, swaps) for x in new_pc["summary"]]}
    if changes:
        description = f"{description}\n\nWhat changed since the earlier request: " + "; ".join(changes) + "."
    return {"title": title, "target": target, "description": description, "proposed_changes": new_pc}


def void_for_changed_payload(db: Session, a: ApprovalRequest, reason: str, payload: dict | None = None) -> dict:
    """The approved action no longer matches what was approved: void it and return a replacement proposal
    for a person to look at again. Nothing is executed. (A price change after approval is handled the same
    way by the procurement agent: status 'superseded', then a new request.)
    `payload`: the content that was about to run, when it differs from what is stored on the approval (the
    replacement then carries THAT content, and its title, target and summary lines are rebuilt to match;
    copying the old content would give a request that can never match)."""
    a.status = "superseded"
    a.decision_note = f"Voided: {reason}. A new approval is needed."
    add_event(db, a.job_id, "approval_void", f"'{a.title}' was voided: {reason}. Nothing was done. "
              "Amber asks again with the current content.", a.step_id, {"approval_id": a.id})
    log_activity(db, job_id=a.job_id, step_id=a.step_id, action_id=a.id, category="approval", status="info",
                 action=f"Approval voided (payload changed): {a.title}", error_details=reason)
    base = _base_key(a.idempotency_key)
    revision = 1 + max((_revision(x) for x in db.scalars(select(ApprovalRequest.idempotency_key).where(
        ApprovalRequest.idempotency_key.like(f"{base}:r%")))), default=0)
    fresh = _refreshed(a, a.proposed_changes, payload)
    return {"action_type": a.action_type, "title": fresh["title"], "description": fresh["description"],
            "reason": f"The earlier approval was voided: {reason}. Please read it again.",
            "target": fresh["target"], "proposed_changes": fresh["proposed_changes"], "evidence": a.evidence,
            "is_irreversible": a.is_irreversible,
            "idempotency_key": f"{base}:r{revision}"}


def _running_execution(db: Session, tool_name: str) -> ToolExecution | None:
    """The tool call that is running this very action, found by IDENTITY: the runner records the id of the
    ToolExecution row it is executing, and nothing about the arguments is compared. (Matching on content let a
    retry with changed arguments match nothing, and so slip through.) None = no runner is executing."""
    from app.tools.runner import CURRENT_EXECUTION

    execution_id = db.info.get(CURRENT_EXECUTION)
    if not execution_id:
        return None
    ex = db.get(ToolExecution, execution_id)
    if ex is None or ex.tool_name != tool_name:
        raise ValueError("Refused: this action is not the tool call the runner is executing, so no approval can "
                         "be tied to it.")
    return ex


def guard_tool_execution(db: Session, tool_name: str, action_type: str, payload: dict) -> None:
    """Called by an external tool just before it acts. Inside the tool runner this FAILS CLOSED: the running call
    must be tied to an approval (its idempotency key), that approval must be for this kind of action, be approved
    (or already executed), and its digest must still match the payload the tool is about to execute. A first
    attempt and a retry are judged the same way, whatever the earlier attempt did.
    A direct call with no runner at all (a script, a unit test) has no execution to tie to an approval: it is not
    covered here, and the provenance rules in app/safety.py still apply to it.

    When the content changed after approval, the approval is voided AND a replacement request holding the
    content that was about to run is raised for a person, so the refusal is never silent."""
    ex = _running_execution(db, tool_name)
    if ex is None:
        return
    if not ex.idempotency_key:
        raise ValueError("Refused: an external action must carry an idempotency key tied to an approval.")
    a = db.scalar(select(ApprovalRequest).where(ApprovalRequest.idempotency_key == ex.idempotency_key))
    if a is None:
        raise ValueError("Refused: there is no approval on record for this action.")
    if a.action_type != action_type:
        raise ValueError(f"Refused: the approval on record is not an approval for this kind of action "
                         f"(it is for '{a.action_type}', this is '{action_type}').")
    reason = void_reason(a, payload)
    if reason:
        asked = ""
        if a.status == "approved":
            proposal = void_for_changed_payload(db, a, reason, payload=payload)
            job = db.get(Job, ex.job_id)
            step = db.get(JobStep, ex.step_id) if ex.step_id else None
            if job and step:
                request_approval(db, job, step, proposal)
                asked = " A new approval request with the current content was raised for a person to decide."
            db.flush()
        raise ValueError(f"Refused: {reason}.{asked}")


# ---------------------------------------------------------------- who may decide
class ApproverError(Exception):
    """A decision refused because the caller is not the configured approver. `code` is stable for clients."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def approver_name() -> str:
    return (get_settings().amber_approver or "").strip() or "Local user"


def authorize_approver(via: str, token: str | None = None) -> str:
    """The approver's name, decided by the SERVER from its own configuration.
    web: with AMBER_APPROVER_TOKEN set, the browser must send it too (X-Approver-Token), so a page or script that
         can reach the API cannot approve on its own. With no token set (local demo) the local user is the approver.
    mcp: the client must present AMBER_APPROVER_TOKEN. A client's own claim about who it is counts for nothing."""
    expected = (get_settings().amber_approver_token or "").strip()
    if via == "web" and not expected:
        return approver_name()
    if not expected:
        raise ApproverError(
            "approver_not_configured",
            "MCP clients cannot approve or reject because no approver token is configured on the server. "
            "Approve in the web UI, or set AMBER_APPROVER_TOKEN in backend/.env, restart, and pass it as "
            "approver_token.")
    if not token and via == "web":
        raise ApproverError("approver_token_required", "Enter the approver token to approve or reject.")
    if not token:
        raise ApproverError("approver_token_required",
                            "Approving or rejecting needs the approver token (approver_token). Ask the approver "
                            "for it. A client that submitted a job cannot approve it without it.")
    if not hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
        raise ApproverError("approver_token_invalid", "The approver token is not correct.")
    return approver_name()


def provenance_note(db: Session, project_id: str, action_type: str, pc: dict) -> str | None:
    """A warning for the person if an action's recipient or amount is not backed by a trusted record."""
    from app.safety import ProvenanceError, check_order_terms, check_recipients

    c = canonical_payload(action_type, pc)
    try:
        if action_type == "send_email":
            check_recipients(db, project_id, c["to"], c.get("vendor_id"))
        elif action_type == "place_purchase_order" and c.get("vendor_id") and c.get("reference"):
            check_order_terms(db, project_id, c["vendor_id"], c["reference"], c["amount"], c.get("currency"))
    except ProvenanceError as e:
        return str(e).replace("Refused: ", "") + " Amber will not carry this out."
    return None


def request_approval(db: Session, job: Job, step: JobStep, proposal: dict) -> tuple[ApprovalRequest, bool]:
    """Returns (approval, created_now)."""
    existing = db.scalar(select(ApprovalRequest).where(ApprovalRequest.idempotency_key == proposal["idempotency_key"]))
    if existing:
        return existing, False
    a = ApprovalRequest(job_id=job.id, step_id=step.id, project_id=job.project_id,
                        created_sim_day=current_day(db), **proposal)
    a.payload_digest = payload_digest(a.action_type, a.proposed_changes)
    if (warning := provenance_note(db, job.project_id, a.action_type, a.proposed_changes or {})):
        a.description = f"{a.description}\n\nProvenance check: {warning}"
    db.add(a)
    db.flush()
    from app.services.approvers import assign  # the PM, or the delegate while the PM is on leave
    assign(db, a)
    add_event(db, job.id, "approval_requested", f"Amber needs your approval: {a.title}.", step.id, {"approval_id": a.id})
    log_activity(db, job_id=job.id, step_id=step.id, action_id=a.id, action=f"Requested approval: {a.title}",
                 category="approval", specialist=step.specialist, approval_status="pending", status="waiting")
    notify(db, kind="approval", title="Approval needed", body=a.title, job_id=job.id, user_id=job.created_by)
    return a, True


class DecisionError(Exception):
    """A decision the server refuses (already decided, missing confirmation, ...)."""


def decide(db: Session, approval_id: str, decision: str, *, note: str | None, confirm_irreversible: bool,
           user_id: str, via: str | None = None) -> tuple[ApprovalRequest, str | None]:
    """Record a human decision. Returns (approval, job_id_to_continue_or_None).

    The server - not the browser - enforces the rules:
      * only a PENDING request can be decided (no double-approve, no flip-flopping)
      * an IRREVERSIBLE action needs confirm_irreversible=True
      * `user_id` is the approver's NAME as the server resolved it (see authorize_approver), recorded as-is
      * approving does not execute anything here: the job's own step re-checks
        the database and performs the action, once, with its idempotency key.
    """
    a = db.get(ApprovalRequest, approval_id)
    if a is None:
        raise LookupError("Approval request not found")
    if decision not in ("approve", "reject"):
        raise DecisionError("Decision must be 'approve' or 'reject'")
    if a.status != "pending":
        raise DecisionError(f"This request was already {a.status}. Decisions cannot be changed.")
    if decision == "approve" and a.is_irreversible and not confirm_irreversible:
        raise DecisionError("This action cannot be undone. Please confirm explicitly that you want Amber to do it.")

    if decision == "approve" and a.payload_digest and payload_digest(a.action_type, a.proposed_changes) != a.payload_digest:
        why = "the action changed after it was requested"
        proposal = void_for_changed_payload(db, a, why)
        job, step = db.get(Job, a.job_id), db.get(JobStep, a.step_id) if a.step_id else None
        if job and step:  # the job keeps waiting: a fresh request with the current content replaces this one
            request_approval(db, job, step, proposal)
        db.commit()
        raise DecisionError(f"This request was voided: {why}. Nothing was approved. Amber will ask again.")
    a.status = "approved" if decision == "approve" else "rejected"
    a.decided_by, a.decided_via, a.decided_at, a.decision_note = user_id, via, utcnow(), (note or None)
    verb = "approved" if decision == "approve" else "rejected"
    add_event(db, a.job_id, f"approval_{verb}", f"{user_id} {verb}: {a.title}." + (f" Note: {note}" if note else ""),
              a.step_id, {"approval_id": a.id})
    log_activity(db, job_id=a.job_id, step_id=a.step_id, action_id=a.id, action=f"{user_id} {verb}: {a.title}",
                 category="approval", approval_status=a.status, input_summary=note)

    job = db.get(Job, a.job_id)
    still_pending = db.scalar(select(func.count()).select_from(ApprovalRequest).where(
        ApprovalRequest.job_id == a.job_id, ApprovalRequest.status == "pending")) or 0
    if still_pending == 0 and job.status == "waiting_approval":
        job.status = "in_progress"
        job.status_message = "All approvals are decided. Amber is continuing."
        return a, job.id
    if still_pending:
        job.status_message = f"Waiting for your decision on {still_pending} more approval(s)."
    return a, None


# ---------------------------------------------------------------- shared by the REST API and the MCP server
def approval_view(db: Session, a: ApprovalRequest) -> dict:
    job = db.get(Job, a.job_id)
    step = db.get(JobStep, a.step_id) if a.step_id else None
    return {
        "id": a.id, "job_id": a.job_id, "job_title": job.title if job else None,
        "project_id": a.project_id, "project_name": job.project.name if job else None,
        "step_title": step.title if step else None, "action_type": a.action_type, "title": a.title,
        "description": a.description, "reason": a.reason, "target": a.target,
        "proposed_changes": a.proposed_changes, "evidence": a.evidence, "is_irreversible": a.is_irreversible,
        "status": a.status, "decided_by": a.decided_by, "decided_via": a.decided_via,
        "payload_digest": a.payload_digest, "decided_at": a.decided_at, "decision_note": a.decision_note,
        "executed_at": a.executed_at, "created_at": a.created_at, "is_demo": job.is_demo if job else False,
        **approvers_view(db, a),
    }


def decide_and_continue(db: Session, approval_id: str, decision: str, *, note: str | None,
                        confirm_irreversible: bool, user_id: str, via: str | None = None) -> tuple[dict, bool]:
    """Record the decision, then let the job continue (the job performs the approved action itself, once).
    Returns (approval view, job_resumed). Raises LookupError / DecisionError like `decide`."""
    from app.workers import worker  # avoid an import cycle

    a, continue_job = decide(db, approval_id, decision, note=note,
                             confirm_irreversible=confirm_irreversible, user_id=user_id, via=via)
    db.commit()
    if continue_job:
        worker.submit(continue_job)
    db.refresh(a)
    return approval_view(db, a), bool(continue_job)

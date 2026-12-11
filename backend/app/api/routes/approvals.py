from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import ApprovalRequest
from app.services.approvals import (ApproverError, DecisionError, approval_view, authorize_approver,
                                    decide_and_continue)

router = APIRouter(prefix="/approvals", tags=["approvals"])

FILTERS = {"pending": ("pending",), "approved": ("approved", "executed"), "rejected": ("rejected",)}


@router.get("")
def list_approvals(status: str = "all", project_id: str | None = None, db: Session = Depends(get_db)) -> list[dict]:
    stmt = select(ApprovalRequest).order_by(ApprovalRequest.created_at.desc())
    if status != "all":
        if status not in FILTERS:
            raise HTTPException(400, f"Unknown filter '{status}'")
        stmt = stmt.where(ApprovalRequest.status.in_(FILTERS[status]))
    if project_id:
        stmt = stmt.where(ApprovalRequest.project_id == project_id)
    return [approval_view(db, a) for a in db.scalars(stmt)]


@router.get("/{approval_id}")
def get_approval(approval_id: str, db: Session = Depends(get_db)) -> dict:
    a = db.get(ApprovalRequest, approval_id)
    if not a:
        raise HTTPException(404, "Approval request not found")
    return approval_view(db, a)


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    note: str | None = Field(default=None, max_length=1000)
    confirm_irreversible: bool = False


@router.post("/{approval_id}/decision")
def decide_approval(approval_id: str, body: Decision, db: Session = Depends(get_db),
                    x_approver_token: str | None = Header(default=None)) -> dict:
    """The web UI. The decision is recorded under the server-configured approver name (AMBER_APPROVER).
    With AMBER_APPROVER_TOKEN set, the request must carry it in X-Approver-Token (401 otherwise, nothing decided).
    With no token set (local demo), the local user is the approver."""
    try:
        approver = authorize_approver("web", x_approver_token)
    except ApproverError as e:
        raise HTTPException(401, str(e), headers={"X-Approver-Error": e.code}) from e
    try:
        view, resumed = decide_and_continue(db, approval_id, body.decision, note=body.note,
                                            confirm_irreversible=body.confirm_irreversible,
                                            user_id=approver, via="web")
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except DecisionError as e:
        raise HTTPException(409, str(e)) from e
    return {**view, "job_resumed": resumed}

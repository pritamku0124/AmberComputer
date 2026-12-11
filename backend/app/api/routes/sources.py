"""Read-only lookups that let the UI show a cited source (the email behind a citation, and the headline demo job)."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import EmailMessage, Project

router = APIRouter(tags=["sources"])


@router.get("/sources/email/{email_id}")
def email_source(email_id: str, project_id: str, db: Session = Depends(get_db)) -> dict:
    """One email, only when it belongs to the given project (a mismatch is a 404, so ids cannot be probed across projects)."""
    e = db.get(EmailMessage, email_id)
    if not e or e.project_id != project_id:
        raise HTTPException(404, "Email not found")
    return {"id": e.id, "subject": e.subject, "from": e.from_addr, "to": e.to_addr, "direction": e.direction,
            "sent_at": e.sent_at.isoformat(), "body": e.body[:4000], "is_simulated": e.is_simulated}


@router.get("/demo/start")
def demo_start(db: Session = Depends(get_db)) -> dict:
    """What the landing page offers for the 3-click demo: the demo projects and the headline job to run."""
    from app.api.routes.simulation import DEMO_JOBS  # the same text the three demo jobs use

    projects = list(db.scalars(select(Project).where(Project.is_demo.is_(True)).order_by(Project.name)))
    return {"enabled": bool(get_settings().demo_mode and projects),
            "projects": [{"id": p.id, "name": p.name} for p in projects],
            "headline": {"title": "Compare the switchgear quotes and recommend a supplier",
                         "instruction": DEMO_JOBS[1]}}

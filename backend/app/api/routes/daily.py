"""Read-only "Since yesterday" view: what changed in each project since the previous business day.

Dates come from the business clock (app/clock.py, simulated days included) and the project's working calendar, so
"yesterday" skips weekends and holidays. Nothing here writes to the database.

The window starts at local midnight (the project's time zone: app setting "timezone:<project id>" or "timezone",
{"name": "Asia/Kolkata"}; else this computer's) at the start of the previous business day. Stored timestamps are real
UTC times and a simulated day does not change them, so the window start is moved back by the simulated days that
have passed (`shift`; 0 outside the simulator) and compared with the full timestamps in SQL.
"""
from datetime import date, datetime, time, timedelta, timezone, tzinfo

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app import clock
from app.briefing import _domain, _from_triage
from app.database import get_db
from app.models import (
    AppSetting, ApprovalRequest, EmailMessage, Job, Project, RecordSource, SpecialistConflict,
)
from app.services.workcal import WorkCalendar, load_calendar

router = APIRouter(prefix="/daily", tags=["daily"])

TOP = 10  # at most this many lines per list; the count says how many there are in all


def previous_business_day(db: Session, project_id: str, today: date, cal: WorkCalendar | None = None) -> date:
    """The last working day strictly before `today` (the project's calendar, else Monday to Friday)."""
    cal = cal or load_calendar(db, project_id, today)
    d = today - timedelta(days=1)
    for _ in range(60):  # a calendar with no working day cannot loop forever
        if cal.is_working(d):
            return d
        d -= timedelta(days=1)
    return today - timedelta(days=1)


def project_tz(db: Session, project_id: str) -> tzinfo:
    """The project's time zone from a setting; this computer's own zone when none is set or the name is unknown."""
    for key in (f"timezone:{project_id}", "timezone"):
        row = db.get(AppSetting, key)
        name = row.value.get("name") if row and isinstance(row.value, dict) else None
        if name:
            try:
                from zoneinfo import ZoneInfo
                return ZoneInfo(str(name))
            except Exception:  # noqa: BLE001 - unknown name or no tz database: fall back, never fail the page
                break
    import time as systime  # the machine's UTC offset only (no business date is read here)

    return timezone(timedelta(seconds=systime.localtime().tm_gmtoff))


def window_start(since: date, shift: int, tz: tzinfo) -> datetime:
    """Local midnight at the start of `since` (minus the simulated-day shift), as an aware UTC time."""
    return datetime.combine(since - timedelta(days=shift), time.min, tzinfo=tz).astimezone(timezone.utc)


def _count(db: Session, stmt) -> int:  # noqa: ANN001
    return db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0


def _flags(e: EmailMessage) -> list[str]:
    """Why an inbound email looks suspicious (the same built-in checks as the briefing)."""
    if e.direction != "inbound":
        return []
    from app.safety import scan_untrusted

    reasons = list(scan_untrusted(f"{e.subject}\n{e.body}")["flags"])
    if e.vendor and e.vendor.contact_email and _domain(e.from_addr) != _domain(e.vendor.contact_email):
        reasons.append(f"sender {e.from_addr} is not the contact on record for {e.vendor.name} "
                       f"({e.vendor.contact_email})")
    return list(dict.fromkeys(reasons))


def build_daily(db: Session, project: Project, today: date, shift: int) -> dict:
    cal = load_calendar(db, project.id, today)  # once per project per request
    since = previous_business_day(db, project.id, today, cal)
    floor = window_start(since, shift, project_tz(db, project.id))
    pid = project.id

    # ---- emails: the window is cut in SQL; flags need the text, so bodies are read for these few rows only
    triage = {str(i["id"]): i["reasons"] for i in _from_triage(db, pid) if i.get("id")}
    emails = []
    for e in db.scalars(select(EmailMessage).where(EmailMessage.project_id == pid, EmailMessage.sent_at >= floor)
                        .order_by(EmailMessage.sent_at.desc())):
        reasons = list(dict.fromkeys(_flags(e) + triage.get(e.id, [])))
        emails.append({"id": e.id, "subject": e.subject, "from": e.from_addr, "to": e.to_addr,
                       "direction": e.direction, "sent_at": e.sent_at.isoformat(), "flagged": bool(reasons),
                       "reasons": reasons})
    emails.sort(key=lambda m: not m["flagged"])  # flagged first; the sort is stable, so newest stays first

    # ---- records: imports, plus executed update_record approvals that no import row already accounts for
    imported = select(RecordSource).where(RecordSource.project_id == pid, RecordSource.imported_at >= floor)
    covered = select(RecordSource.approval_id).where(RecordSource.approval_id.is_not(None))
    updates = select(ApprovalRequest).where(
        ApprovalRequest.project_id == pid, ApprovalRequest.action_type == "update_record",
        ApprovalRequest.status == "executed", ApprovalRequest.executed_at >= floor,
        ApprovalRequest.id.not_in(covered))
    records = [{"kind": r.record_type, "id": r.record_id, "what": r.action, "source": r.source, "quote": r.quote,
                "at": r.imported_at.isoformat()}
               for r in db.scalars(imported.order_by(RecordSource.imported_at.desc()).limit(TOP))]
    records += [{"kind": "update", "id": a.id, "what": "updated", "source": a.title, "quote": None,
                 "at": a.executed_at.isoformat()}
                for a in db.scalars(updates.order_by(ApprovalRequest.executed_at.desc()).limit(TOP))]
    records.sort(key=lambda r: r["at"], reverse=True)
    records_total = _count(db, imported) + _count(db, updates)

    # ---- approvals waiting (all of them; "new" = asked inside the window)
    waiting = select(ApprovalRequest).where(ApprovalRequest.project_id == pid, ApprovalRequest.status == "pending")
    pending = [{"id": a.id, "title": a.title, "job_id": a.job_id, "irreversible": a.is_irreversible,
                "since": a.created_at.isoformat(), "new": a.created_at >= floor}
               for a in db.scalars(waiting.order_by(ApprovalRequest.created_at).limit(TOP))]

    # ---- jobs finished or failed: completed_at, else the last update
    done = select(Job).where(Job.project_id == pid, Job.status.in_(("completed", "failed")),
                             or_(Job.completed_at >= floor, and_(Job.completed_at.is_(None), Job.updated_at >= floor)))
    jobs = [{"id": j.id, "title": j.title, "status": j.status, "at": (j.completed_at or j.updated_at).isoformat(),
             "message": j.status_message}
            for j in db.scalars(done.order_by(func.coalesce(Job.completed_at, Job.updated_at).desc()).limit(TOP))]

    # ---- conflicts: the ones that need a person first
    fresh = (select(SpecialistConflict).join(Job, Job.id == SpecialistConflict.job_id)
             .where(Job.project_id == pid, SpecialistConflict.created_at >= floor))
    conflicts = [{"id": c.id, "job_id": c.job_id, "topic": c.topic, "subject": c.subject,
                  "needs_person": c.resolution == "escalated", "outcome": c.outcome, "at": c.created_at.isoformat()}
                 for c in db.scalars(fresh.order_by((SpecialistConflict.resolution == "escalated").desc(),
                                                    SpecialistConflict.created_at.desc()).limit(TOP))]

    return {
        "project_id": pid, "project_name": project.name, "since": since.isoformat(),
        "emails": {"count": len(emails), "flagged": sum(1 for e in emails if e["flagged"]), "items": emails[:TOP]},
        "records": {"count": records_total, "items": records[:TOP]},
        "approvals_waiting": {"count": _count(db, waiting), "new": _count(db, waiting.where(ApprovalRequest.created_at >= floor)),
                              "items": pending},
        "jobs": {"count": _count(db, done), "completed": _count(db, done.where(Job.status == "completed")),
                 "failed": _count(db, done.where(Job.status == "failed")), "items": jobs},
        "conflicts": {"count": _count(db, fresh),
                      "needs_person": _count(db, fresh.where(SpecialistConflict.resolution == "escalated")),
                      "items": conflicts},
    }


@router.get("")
def daily(project_id: str | None = None, db: Session = Depends(get_db)) -> dict:
    """Changes per project since the previous business day. `project_id` limits it to one project."""
    stmt = select(Project).order_by(Project.name)
    if project_id:
        if not db.get(Project, project_id):
            raise HTTPException(404, "Project not found")
        stmt = stmt.where(Project.id == project_id)
    today, shift = clock.today(db), clock.days_passed(db)
    return {"business_date": today.isoformat(), "simulated_days": shift,
            "projects": [build_daily(db, p, today, shift) for p in db.scalars(stmt)]}

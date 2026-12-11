"""General read tools for the agent loop (Phase 2).

The fixed skills each answer one kind of question. These tools let the model
answer questions nobody wrote a skill for ("which POs have no delivery record?")
by reading the project's tables itself and doing the reasoning.

All of them are READ-ONLY, so the loop may call them freely. Every row carries
its `id`, so the model can cite exactly which records its answer rests on.
"""
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.models import (
    DeliveryRecord, EmailMessage, ProjectDocument, PurchaseOrder, Quotation, ScheduleActivity, Submittal, Vendor,
)
from app.tools.runner import tool

# table name the model uses -> (model, columns it may see)
TABLES = {
    "submittals": (Submittal, ["id", "number", "title", "spec_section", "status", "required_by", "submitted_on",
                               "committed_date", "vendor_id", "document_id", "notes"]),
    "purchase_orders": (PurchaseOrder, ["id", "po_number", "description", "vendor_id", "amount", "currency",
                                        "status", "issued_on"]),
    "deliveries": (DeliveryRecord, ["id", "purchase_order_id", "item", "planned_date", "revised_date",
                                    "actual_date", "status", "notes"]),
    "schedule": (ScheduleActivity, ["id", "activity_code", "name", "start_date", "finish_date", "predecessors",
                                    "depends_on_delivery_id", "is_critical", "total_float_days",
                                    "percent_complete"]),
    "vendors": (Vendor, ["id", "name", "trade", "contact_name", "contact_email", "phone"]),
    "quotations": (Quotation, ["id", "vendor_id", "package", "reference", "amount", "currency", "lead_time_weeks",
                               "valid_until"]),
    "documents": (ProjectDocument, ["id", "title", "filename", "doc_type", "file_format", "uploaded_at"]),
    "emails": (EmailMessage, ["id", "vendor_id", "thread_id", "direction", "from_addr", "to_addr", "subject",
                              "sent_at"]),
}
OPS = ("eq", "ne", "lt", "lte", "gt", "gte", "contains", "is_empty", "not_empty")
MAX_ROWS = 200


def _plain(v):  # noqa: ANN001, ANN202 - JSON-friendly value
    return v.isoformat() if isinstance(v, (date, datetime)) else v


def _matches(value, op: str, target: str) -> bool:  # noqa: ANN001
    if op == "is_empty":
        return value in (None, "", [])
    if op == "not_empty":
        return value not in (None, "", [])
    if value is None:
        return False
    if op == "contains":
        return str(target).lower() in str(value).lower()
    a, b = value, target
    if isinstance(value, bool):
        b = str(target).lower() in ("true", "1", "yes")
    elif isinstance(value, (int, float)):
        try:
            b = float(target)
        except (TypeError, ValueError):
            raise ValueError(f"'{target}' is not a number") from None
    else:  # strings and ISO dates compare correctly as text
        a, b = str(value), str(target)
    return {"eq": a == b, "ne": a != b, "lt": a < b, "lte": a <= b, "gt": a > b, "gte": a >= b}[op]


@tool("query_records", "Read rows from one project table, optionally filtered. Tables: "
      + ", ".join(TABLES) + ". Each filter is {field, op, value}; op is one of " + ", ".join(OPS)
      + ". Dates are YYYY-MM-DD. Returns at most 200 rows.", "project")
def query_records(db: Session, project_id: str, table: str, filters: list[dict] | None = None,
                  fields: list[str] | None = None) -> dict:
    if table not in TABLES:
        raise ValueError(f"Unknown table '{table}'. Use one of: {', '.join(TABLES)}")
    model, columns = TABLES[table]
    for f in filters or []:
        if not isinstance(f, dict) or f.get("field") not in columns:
            raise ValueError(f"Bad filter {f!r}: field must be one of {', '.join(columns)}")
        if f.get("op", "eq") not in OPS:
            raise ValueError(f"Bad filter op '{f.get('op')}': use one of {', '.join(OPS)}")
    shown = [c for c in (fields or columns) if c in columns]
    if "id" not in shown:
        shown.insert(0, "id")  # always keep the id, so the answer can cite the record

    rows = []
    for r in db.scalars(select(model).where(model.project_id == project_id)):
        if all(_matches(getattr(r, f["field"]), f.get("op", "eq"), f.get("value")) for f in filters or []):
            rows.append({c: _plain(getattr(r, c)) for c in shown})
    truncated = len(rows) > MAX_ROWS
    return {"table": table, "rows": rows[:MAX_ROWS], "row_count": len(rows), "truncated": truncated,
            "_summary": f"{len(rows)} row(s) from {table}",
            "_message": f"Read {len(rows)} row(s) from the {table.replace('_', ' ')} table"}


@tool("get_today", "Today's date (the project's 'now'), as YYYY-MM-DD", "project")
def get_today(db: Session, project_id: str) -> dict:
    today = clock.today(db).isoformat()
    return {"today": today, "_summary": today, "_message": f"Checked today's date ({today})"}


@tool("days_between", "Number of calendar days from `start` to `end` (both YYYY-MM-DD); negative if end is earlier. "
      "Also the working days on the project calendar (its working week and holidays; Monday to Friday when the "
      "project holds none) and which calendar was used", "project")
def days_between(db: Session, project_id: str, start: str, end: str) -> dict:
    from app.services.workcal import load_calendar

    try:
        a, b = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError as e:
        raise ValueError(f"Dates must look like 2027-03-15 ({e})") from None
    days = (b - a).days
    cal = load_calendar(db, project_id)
    working = cal.working_between(a, b) if b >= a else -cal.working_between(b, a)
    return {"start": start, "end": end, "days": days, "working_days": working, "calendar": cal.statement(),
            "_summary": f"{days} day(s), {working} working day(s)",
            "_message": f"Counted {days} day(s) ({working} working) from {start} to {end}"}


# ---------------------------------------------------------------- general skills as read tools
# Each is read-only, takes plain arguments, returns structured data (rows carry their `id` for citation) and
# raises ValueError("code: reason") with a stable code when it cannot answer.
@tool("link_late_items", "Tie every late submittal and late or revised delivery to the schedule activities it feeds: "
      "activity code, start date, float, critical or not, the gap in days and the effect, ranked by impact. Also reports "
      "part deliveries and promised balance dates, and says what cannot be computed (no logic links, no date).",
      "schedule")
def link_late_items(db: Session, project_id: str) -> dict:
    from app import schedule_link

    out = schedule_link.analyse(db, project_id)
    items = [{k: v for k, v in i.items() if k not in ("details", "notes")} | {
        "partial_delivery": i["details"] if i["partial"] else None} for i in out["items"]]
    return {"items": items, "unlinked": out["unlinked"], "has_logic": out["has_logic"], "limits": out["limits"],
            "today": out["today"], "n_activities": out["n_activities"], "assumptions": out["assumptions"],
            "calendar": out["calendar"], "calendar_statement": out["calendar"]["statement"],
            "_summary": f"{len(items)} late item(s), {len(out['unlinked'])} not tied to an activity",
            "_message": f"Tied {len(items)} late items to the schedule activities they feed"}


@tool("committed_totals", "Sum committed purchase order value by vendor and overall, one currency at a time (currencies "
      "are never added together). Cancelled, void and draft orders are left out and listed.", "project")
def committed_totals(db: Session, project_id: str) -> dict:
    from app import project_checks

    out = project_checks.po_totals(db, project_id)
    out["lines"] = project_checks.totals_lines(out)
    out["_summary"] = f"{out['committed_count']} committed PO(s) in {', '.join(out['currencies']) or 'no currency'}"
    out["_message"] = "Totalled committed purchase order values by vendor and currency"
    return out


@tool("cross_check_records", "List what has no matching record: purchase orders with no delivery record, sent submittals "
      "with no file, open submittals with no vendor, open deliveries no activity depends on, status mismatches.",
      "project")
def cross_check_records(db: Session, project_id: str) -> dict:
    from app import project_checks

    out = project_checks.coverage(db, project_id)
    n = sum(len(v) for k, v in out.items() if k != "counts")
    out["_summary"] = f"{n} gap(s) between records"
    out["_message"] = "Checked which records have no matching record"
    return out


@tool("find_named_records", "Find the records a piece of wording points at (PO-2041, SUB-007, A1040, a vendor or file "
      "name) and list the references it names that do not exist in the project.", "project")
def find_named_records(db: Session, project_id: str, text: str) -> dict:
    from app import project_checks

    out = project_checks.named_records(db, project_id, text or "")
    out["_summary"] = f"{len(out['found'])} found, {len(out['not_found'])} not found"
    out["_message"] = "Looked up the records named in the job"
    return out


@tool("list_data_gaps", "Say what the stored records cannot answer for a question: no schedule logic links, no budget "
      "figure, no specification for a package. Returns what a person must supply.", "project")
def list_data_gaps(db: Session, project_id: str, question: str = "") -> dict:
    from app import project_checks

    gaps = project_checks.data_gaps(db, project_id, question)
    return {"gaps": gaps, "_summary": f"{len(gaps)} gap(s)", "_message": "Checked what the records cannot answer"}


@tool("read_meeting_actions", "Read the action items in meeting minutes or an action log (DOCX, PDF, XLSX tables or "
      "numbered lines): number, owner, action, due date (any common format), and whether each is done (with evidence), "
      "due today, overdue or in the future. Optionally name the document file.", "document")
def read_meeting_actions(db: Session, project_id: str, document: str = "") -> dict:
    from app import meeting_actions

    out = meeting_actions.actions_report(db, project_id, document or "")
    out["table"] = meeting_actions.table_of(out["rows"])
    out["documents"] = [{"id": d["id"], "title": d["title"]} for d in out["documents"]]
    out["_summary"] = f"{len(out['rows'])} action(s): " + ", ".join(f"{v} {k}" for k, v in out["counts"].items() if v)
    out["_message"] = f"Read {len(out['rows'])} action item(s) from the meeting documents"
    return out


@tool("project_briefing", "A short briefing ordered by what needs the person's decision first: pending approvals, "
      "suspicious emails, decisions with dates, deadlines, late submittals (who is waiting on whom) and deliveries "
      "threatening activities. `days` is the look-ahead window.", "project")
def project_briefing(db: Session, project_id: str, days: int = 7) -> dict:
    from app import briefing

    if not 1 <= int(days) <= 60:
        raise ValueError("bad_window: days must be between 1 and 60")
    out = briefing.briefing(db, project_id, days=int(days))
    out.pop("link", None)  # the detail is in link_late_items
    out["_summary"] = f"{len(out['sections'])} section(s), {out['needs_decision']} needing a decision"
    out["_message"] = "Prepared the project briefing"
    return out

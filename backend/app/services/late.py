"""The late-items ledger: what is late, who owes it, was a reminder sent, did they answer.

    late_items(db, project_id, today, scope=..., measure=...)   every late submittal and delivery, with its days late
    select(items, rule)                                         apply a plain-English threshold EXACTLY
    ledger(db, project_id, items, today)                        add the vendor's side: reminder, reply, what to do

Days late (stated in every report that uses them):
  * a submittal: today minus its required-by date, while it is still not submitted (or sent back for resubmission)
  * a delivery that is delayed and not yet delivered:
        measure "slip"  how far the vendor pushed the date (revised date minus planned date)
        measure "late"  the larger of that push and the days since the planned date passed
    The measure is "slip" when the request says slipped, pushed or moved, and "late" for everything else.

Working days follow the project working calendar (app/services/workcal.py): the days the project works, minus its
holidays. With no calendar in the project records the count is Monday to Friday with no holidays, and every report
that uses it says "assumed Monday to Friday, no holidays". Each row carries both counts: `days_late` (calendar) and
`working_days_late`.

Nothing here changes a record or sends anything.
"""
import re
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DeliveryRecord, Submittal, Vendor
from app.services import replies
from app.services.thresholds import Threshold, working_days_between
from app.services.workcal import WorkCalendar, load_calendar
from app.textdates import fmt

OUTSTANDING = ("not_submitted", "revise_resubmit")  # the vendor still owes this submittal
_SLIP_WORDS = re.compile(r"\b(?:slip(?:ped|s|page)?|push(?:ed)?\s+(?:back|out)|pushed|moved?\s+(?:back|out)|"
                         r"delayed\s+by|slid)\b", re.I)


def measure_for(instruction: str) -> str:
    return "slip" if _SLIP_WORDS.search(instruction or "") else "late"


def _row(kind: str, id_: str, ref: str, label: str, vendor: str | None, vendor_id: str | None, due: date,
         days_late: int, cal: WorkCalendar | None = None, **extra) -> dict:
    working = working_days_between(due, due + timedelta(days=max(days_late, 0)), cal)
    return {"kind": kind, "id": id_, "ref": ref, "label": label, "vendor_id": vendor_id,
            "vendor": vendor, "due": due.isoformat(), "days_late": days_late,
            "working_days_late": working, **extra}


def late_items(db: Session, project_id: str, today: date, *, scope: str = "both", measure: str = "late",
               cal: WorkCalendar | None = None) -> list[dict]:
    """Late submittals and delayed deliveries, most late first. `scope`: submittals | deliveries | both.
    `cal`: the working calendar for the working-day counts (loaded from the project when not given)."""
    cal = cal or load_calendar(db, project_id, today)
    rows: list[dict] = []
    if scope in ("submittals", "both"):
        for s in db.scalars(select(Submittal).where(Submittal.project_id == project_id).order_by(Submittal.number)):
            days = (today - s.required_by).days
            if s.status in OUTSTANDING and days > 0:
                rows.append(_row("submittal", s.id, s.number, s.title, s.vendor.name if s.vendor else None, s.vendor_id,
                                 s.required_by, days, cal,
                                 status=s.status))
    if scope in ("deliveries", "both"):
        for d in db.scalars(select(DeliveryRecord).where(DeliveryRecord.project_id == project_id)):
            slip = (d.revised_date - d.planned_date).days if d.revised_date else 0
            past = max(0, (today - d.planned_date).days)  # an overdue delivery needs no revised date to be late
            if d.status == "delivered" or max(slip, past) <= 0 or (measure == "slip" and slip <= 0):
                continue
            days = slip if measure == "slip" else max(slip, past)
            po = d.purchase_order
            rows.append(_row("delivery", d.id, po.po_number, d.item, po.vendor.name if po.vendor else None, po.vendor_id,
                             d.planned_date, days, cal,
                             status=d.status, slip_days=slip,
                             revised_date=d.revised_date.isoformat() if d.revised_date else None))
    rows.sort(key=lambda r: (-r["days_late"], r["ref"]))
    return rows


def _edge_phrase(rule: Threshold, days: float, kind: str) -> str:
    """"exactly 10 working days late, not over 10": what an item sitting on the boundary of the rule says."""
    d = f"{days:g}"
    if rule.op == ">" and days == rule.days:
        return f"exactly {d} {kind} late, not over {d}"
    if rule.op2 == "<" and days == rule.days2:
        return f"exactly {d} {kind} late, not under {d}"
    if rule.op == "<" and days == rule.days:
        return f"exactly {d} {kind} late, not under {d}"
    return f"exactly {d} {kind} late"


def select_by_rule(items: list[dict], rule: Threshold | None) -> tuple[list[dict], list[dict]]:
    """(kept, left out). No rule keeps everything. A left-out item says why, so the edge is visible: an item on the
    boundary reads "exactly 10 working days late, not over 10"."""
    if rule is None:
        return list(items), []
    kept, out = [], []
    for it in items:
        if rule.qualifies(it["days_late"], it["working_days_late"]):
            kept.append(it)
            continue
        days = it["working_days_late"] if rule.working else it["days_late"]
        kind = "working days" if rule.working else "days"
        edge = days in rule.edges
        out.append({**it, "why_left_out": (
            f"{it['ref']} is {_edge_phrase(rule, days, kind)}; the rule is {rule.rule_text}, so it is not included"
            if edge else f"{it['ref']} is {days} {kind} late, which is not {rule.rule_text}"), "edge": edge})
    return kept, out


def excluded_items(db: Session, project_id: str, today: date, *, scope: str = "both",
                   cal: WorkCalendar | None = None, limit: int = 12) -> list[dict]:
    """Items that look overdue or due soon but are NOT owed by the vendor now, each with the reason, so a reader sees
    why they are missing from a late list: a submittal already sent or with the reviewer, one not yet due, a delivery
    not yet due. Delivered and approved items are left out of this list on purpose (nothing to explain)."""
    cal = cal or load_calendar(db, project_id, today)
    out: list[dict] = []
    if scope in ("submittals", "both"):
        for s in db.scalars(select(Submittal).where(Submittal.project_id == project_id).order_by(Submittal.number)):
            who = s.vendor.name if s.vendor else None
            if s.status in ("submitted", "under_review") and s.required_by < today:
                sent = f" on {fmt(s.submitted_on)}" if s.submitted_on else ""
                where = "is with the reviewer" if s.status == "under_review" else "has been submitted"
                out.append({"kind": "submittal", "id": s.id, "ref": s.number, "label": s.title, "vendor": who,
                            "reason": f"{where}{sent}, so the vendor does not owe it (it was required by "
                                      f"{fmt(s.required_by)})", "state": s.status})
            elif s.status in OUTSTANDING and s.required_by >= today:
                ahead = cal.working_between(today, s.required_by)
                out.append({"kind": "submittal", "id": s.id, "ref": s.number, "label": s.title, "vendor": who,
                            "reason": f"not yet due: required by {fmt(s.required_by)}, {ahead} working day"
                                      f"{'' if ahead == 1 else 's'} from today", "state": "not_yet_due"})
    if scope in ("deliveries", "both"):
        for d in db.scalars(select(DeliveryRecord).where(DeliveryRecord.project_id == project_id)):
            if d.status == "delivered":
                continue
            current = d.revised_date or d.planned_date
            if current >= today and (not d.revised_date or d.revised_date <= d.planned_date):
                po = d.purchase_order
                ahead = cal.working_between(today, current)
                out.append({"kind": "delivery", "id": d.id, "ref": po.po_number, "label": d.item,
                            "vendor": po.vendor.name if po and po.vendor else None,
                            "reason": f"not yet due: planned {fmt(current)}, {ahead} working day"
                                      f"{'' if ahead == 1 else 's'} from today", "state": "not_yet_due"})
    return out[:limit] if limit else out


def ledger(db: Session, project_id: str, items: list[dict], today: date) -> tuple[list[dict], dict[str, dict]]:
    """(rows, vendor states). Each row is the item plus what the mailbox says about it:
    {state, state_text, reminder, reply, chase}. One mailbox read per vendor; the states are returned too
    (`silent`: nothing trusted received since our last email). Items without a vendor: state 'no_vendor'."""
    by_vendor: dict[str, list[dict]] = {}
    for it in items:
        if it.get("vendor_id"):
            by_vendor.setdefault(it["vendor_id"], []).append(it)
    states: dict[str, dict] = {}
    for vid, owed in by_vendor.items():
        vendor = db.get(Vendor, vid)
        if vendor is None:
            continue
        other = _other_records(db, project_id, vid, {o["id"] for o in owed})
        states[vid] = replies.vendor_inbox_state(
            db, project_id, vendor,
            [{"kind": o["kind"], "id": o["id"], "ref": o["ref"], "label": o["label"]} for o in owed],
            today=today, other_items=other)
    out = []
    for it in items:
        st = (states.get(it.get("vendor_id") or "") or {}).get("items", {}).get(it["id"])
        if st is None:
            st = {"state": "no_vendor", "reminder": None, "reply": None, "chase": False, "earlier": [],
                  "text": "No vendor is recorded for this item, so there is nobody to contact."}
        out.append({**it, "state": st["state"], "state_text": st["text"], "reminder": st["reminder"],
                    "reply": st["reply"], "chase": st["chase"], "earlier": st.get("earlier", [])})
    return out, states


def _other_records(db: Session, project_id: str, vendor_id: str, exclude: set[str]) -> list[dict]:
    """The vendor's other submittals and deliveries, so a reply about one of those is not taken as an answer."""
    out = []
    for s in db.scalars(select(Submittal).where(Submittal.project_id == project_id, Submittal.vendor_id == vendor_id)):
        if s.id not in exclude:
            out.append({"id": s.id, "ref": s.number, "label": s.title})
    for d in db.scalars(select(DeliveryRecord).where(DeliveryRecord.project_id == project_id)):
        if d.purchase_order.vendor_id == vendor_id and d.id not in exclude:
            out.append({"id": d.id, "ref": d.purchase_order.po_number, "label": d.item})
    return out


def row_sentence(r: dict) -> str:
    """One report sentence per late item: the vendor who owes it, the id, working days and calendar days late, the
    date it was due, and what the mailbox says (reminder, reply)."""
    who = r.get("vendor") or "no vendor on record"
    wd = r["working_days_late"]
    check = f" Schedule check: {r['schedule_check']}" if r.get("schedule_check") else ""
    return (f"{r['ref']} {r['label']}, owed by {who}: {r['days_late']} days late "
            f"({wd} working day{'' if wd == 1 else 's'}), due {fmt(r['due'])}. {r['state_text']}{check}")

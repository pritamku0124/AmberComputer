"""The project briefing: "what do I need to know this week".

Short, and ordered by what needs the person's decision first:

    1. Decisions waiting for you      approvals Amber asked for, questions it could not settle
    2. Suspicious emails              flagged, never acted on
    3. Decisions due                  quotations about to expire (decide before the date)
    4. Deadlines this week            submittals, deliveries, action items
    5. Late submittals                who is waiting on whom
    6. Deliveries threatening work    the activities they feed, float, critical or not

Each section shows at most `TOP` entries and says how many more there are. Every line comes from a record; a section
with nothing in it is left out, and a limit (no schedule, no minutes ...) is named instead of skipped.

Suspicious emails: the built-in checks always run (text that tries to instruct Amber, a request to change bank
details, a sender whose address does not match the vendor's contact on record). When the inbox triage in
app/services/replies.py exists (see `TRIAGE_NAMES`) its flagged emails are added; a broken triage never hides the
built-in checks.
"""
import re
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.models import (
    ApprovalRequest, ClarificationRequest, DeliveryRecord, EmailMessage, Job, Quotation, Submittal,
)
from app.services.workcal import load_calendar
from app.textdates import fmt

TOP = 5
TRIAGE_NAMES = ("triage_inbox", "flag_suspicious_emails", "suspicious_emails", "triage_emails")


def _more(n: int) -> str:
    return f" (+{n - TOP} more)" if n > TOP else ""


# ---------------------------------------------------------------- suspicious emails
SUSPICIOUS_CLASS = re.compile(r"suspic|phish|fraud|spoof|scam|inject|bank|payment[_ ]change|impersonat|untrust|unsafe|"
                              r"malicious|forged", re.I)


def _domain(addr: str) -> str:
    return (addr.rsplit("@", 1)[-1] if "@" in addr else addr).strip().lower().strip("<>")


def builtin_suspicious(db: Session, project_id: str) -> list[dict]:
    try:
        from app.safety import scan_untrusted
    except ImportError:  # pragma: no cover - the scanner is part of the app
        scan_untrusted = None
    out = []
    for e in db.scalars(select(EmailMessage).where(EmailMessage.project_id == project_id,
                                                   EmailMessage.direction == "inbound")
                        .order_by(EmailMessage.sent_at.desc())):
        reasons: list[str] = []
        if scan_untrusted:
            reasons += scan_untrusted(f"{e.subject}\n{e.body}")["flags"]
        if e.vendor and e.vendor.contact_email and _domain(e.from_addr) != _domain(e.vendor.contact_email):
            reasons.append(f"sender {e.from_addr} is not the contact on record for {e.vendor.name} "
                           f"({e.vendor.contact_email})")
        if reasons:
            out.append({"id": e.id, "subject": e.subject, "from": e.from_addr, "sent_at": e.sent_at.date().isoformat(),
                        "reasons": list(dict.fromkeys(reasons)), "next_step": "", "source": "built-in checks"})
    return out


def _from_triage(db: Session, project_id: str) -> list[dict]:
    """Flagged emails from the inbox triage in services/replies.py, if it exists. Never raises."""
    try:
        from app.services import replies
    except ImportError:
        return []
    for name in TRIAGE_NAMES:
        fn = getattr(replies, name, None)
        if not callable(fn):
            continue
        try:
            res = fn(db, project_id)
        except Exception:  # noqa: BLE001 - a broken triage must never hide the built-in checks
            return []
        items = res.get("flagged") or res.get("items") or res.get("emails") or [] if isinstance(res, dict) else res
        out = []
        for i in items if isinstance(items, list) else []:
            if not isinstance(i, dict):
                continue
            cls = str(i.get("class") or i.get("classification") or i.get("category") or i.get("label") or "")
            flagged = bool(i.get("suspicious") or i.get("flagged")) or bool(SUSPICIOUS_CLASS.search(cls))
            if i.get("suspicious") is False or not flagged:
                continue
            why = i.get("reasons") or i.get("flags") or i.get("reason") or cls or "flagged"
            out.append({"id": i.get("id") or i.get("email_id"), "subject": str(i.get("subject") or ""),
                        "from": str(i.get("from") or i.get("from_addr") or i.get("vendor") or ""),
                        "sent_at": str(i.get("sent_at") or i.get("date") or "")[:10],
                        "reasons": [str(w) for w in (why if isinstance(why, list) else [why])],
                        "next_step": str(i.get("safe_next_step") or i.get("next_step") or ""),
                        "source": f"inbox triage ({name})"})
        return out
    return []


def suspicious_emails(db: Session, project_id: str) -> list[dict]:
    """Flagged inbound emails: the built-in checks plus the inbox triage (when it exists), one entry per email."""
    merged: dict[str, dict] = {}
    for item in builtin_suspicious(db, project_id) + _from_triage(db, project_id):
        key = str(item.get("id") or f"{item['from']}|{item['subject']}")
        if key in merged:
            merged[key]["reasons"] = list(dict.fromkeys(merged[key]["reasons"] + item["reasons"]))
            merged[key]["next_step"] = merged[key]["next_step"] or item.get("next_step", "")
        else:
            merged[key] = dict(item)
    return list(merged.values())


# ---------------------------------------------------------------- the briefing
def briefing(db: Session, project_id: str, today: date | None = None, days: int = 7, hint: str = "") -> dict:
    from app import meeting_actions, schedule_link

    today = today or clock.today(db)
    horizon = today + timedelta(days=days)
    sections: list[dict] = []
    limits: list[str] = []

    def add(key: str, title: str, items: list, lines: list[str], count: int | None = None) -> None:
        sections.append({"key": key, "title": title, "count": count if count is not None else len(items),
                         "items": items[:TOP], "lines": [ln + ("" if n < TOP - 1 else _more(len(items)))
                                                         for n, ln in enumerate(lines[:TOP])]})

    # 1. decisions waiting for the person
    decisions = []
    for a in db.scalars(select(ApprovalRequest).where(ApprovalRequest.project_id == project_id,
                                                      ApprovalRequest.status == "pending")
                        .order_by(ApprovalRequest.created_at)):
        decisions.append({"kind": "approval", "id": a.id, "text": f"Approve or reject: {a.title}",
                          "since": a.created_at.date().isoformat()})
    for c in db.scalars(select(ClarificationRequest).join(Job, Job.id == ClarificationRequest.job_id)
                        .where(Job.project_id == project_id, ClarificationRequest.status == "pending")):
        decisions.append({"kind": "question", "id": c.id, "text": f"Answer Amber's question: {c.question[:140]}",
                          "since": c.created_at.date().isoformat()})
    if decisions:
        add("decisions", "Needs your decision", decisions, [d["text"] for d in decisions])

    # 2. suspicious emails
    sus = suspicious_emails(db, project_id)
    if sus:
        add("suspicious", "Suspicious emails (not acted on)", sus,
            [f"'{x['subject'][:60]}' from {x['from']}: {x['reasons'][0]}"
             + (f" (safe next step: {x['next_step']})" if x.get("next_step") else "") for x in sus])

    link = schedule_link.analyse(db, project_id, today)
    limits += link["limits"]
    cal = load_calendar(db, project_id, today)

    # 3. decisions with a date: a quotation lapses
    lapsing = sorted((q for q in db.scalars(select(Quotation).where(Quotation.project_id == project_id))
                      if today <= q.valid_until <= horizon), key=lambda q: q.valid_until)
    if lapsing:
        add("decisions_due", f"Decisions due in the next {days} days", [{"id": q.id, "when": q.valid_until.isoformat()}
                                                                         for q in lapsing],
            [f"Decide on quotation {q.reference} ({q.vendor.name if q.vendor else 'vendor'}, {q.package}) before it "
             f"expires on {fmt(q.valid_until)}" for q in lapsing])

    # 4. deadlines in the window
    due = []
    for s in db.scalars(select(Submittal).where(Submittal.project_id == project_id)):
        if s.status in ("not_submitted", "revise_resubmit") and today <= s.required_by <= horizon:
            due.append({"when": s.required_by.isoformat(), "id": s.id,
                        "text": f"{s.number} {s.title} is due from {s.vendor.name if s.vendor else 'no vendor assigned'} "
                                f"on {fmt(s.required_by)}"})
    for d in db.scalars(select(DeliveryRecord).where(DeliveryRecord.project_id == project_id,
                                                     DeliveryRecord.status != "delivered")):
        when = d.revised_date or d.planned_date
        if today <= when <= horizon:
            due.append({"when": when.isoformat(), "id": d.id,
                        "text": f"{d.purchase_order.po_number} {d.item} is expected on {fmt(when)}"})
    acts = meeting_actions.actions_report(db, project_id, hint, today)
    limits += [x for x in acts["limits"] if not x.startswith("no_action_document")]  # no minutes: nothing to report
    for r in acts["rows"]:
        if r["status"] in ("due today", "future") and r["due_date"] and r["due_date"] <= horizon.isoformat():
            due.append({"when": r["due_date"], "id": r["document_id"],
                        "text": f"Action {r['number'] or '-'} ({r['owner']}): {r['action'][:70]} due {fmt(r['due_date'])}"})
    due.sort(key=lambda x: x["when"])
    if due:
        add("deadlines", f"Deadlines in the next {days} days", due, [d["text"] for d in due])
    overdue_actions = [r for r in acts["rows"] if r["status"] == "overdue"]
    if overdue_actions:
        add("overdue_actions", "Overdue meeting actions",
            [{"id": r["document_id"], "number": r["number"], "owner": r["owner"], "days_overdue": r["days_overdue"],
              "due_date": r["due_date"]} for r in overdue_actions],
            [f"Action {r['number'] or '-'} ({r['owner']}): {r['action'][:70]}, due {fmt(r['due_date'])}, "
             f"{r['days_overdue']} days overdue" for r in overdue_actions])

    # 5. late submittals: who is waiting on whom
    subs = [i for i in link["items"] if i["kind"] == "submittal"]
    if subs:
        lines = []
        for i in subs:
            who = i["vendor"] or "no vendor assigned"
            wd = cal.working_between(date.fromisoformat(i["planned_date"]), today)
            owes = (f"{who} owes {i['ref']} {i['label']}, due {fmt(i['planned_date'])}, {i['days_past_expected']} days "
                    f"late ({wd} working day{'' if wd == 1 else 's'})")
            if i["links"]:
                lk = i["links"][0]
                owes += f"; {lk['code']} {lk['name']} (starts {fmt(lk['start_date'])}) is waiting on it"
            else:
                owes += "; no schedule activity could be tied to it"
            lines.append(owes)
        add("late_submittals", "Late submittals (who is waiting on whom)", [_slim(i) for i in subs], lines)
    with_reviewer = [s for s in db.scalars(select(Submittal).where(Submittal.project_id == project_id,
                                                                  Submittal.status == "under_review"))
                     if s.required_by < today]
    if with_reviewer:
        add("with_reviewer", "With the reviewer past their due date", [{"id": s.id, "ref": s.number}
                                                                         for s in with_reviewer],
            [f"{s.number} {s.title}: sent{' ' + fmt(s.submitted_on) if s.submitted_on else ''} by "
             f"{s.vendor.name if s.vendor else 'the vendor'}, with the reviewer, required by {fmt(s.required_by)}"
             for s in with_reviewer])

    # 6. deliveries threatening work
    threats = [i for i in link["items"] if i["kind"] == "delivery" and i["links"] and i["impact_days"] > 0]
    if threats:
        add("deliveries", "Deliveries threatening activities", [_slim(i) for i in threats],
            [i["headline"] for i in threats])

    if not sections:
        limits.append("nothing_flagged: no pending decisions, flagged emails, deadlines or late items were found in the "
                      "records. That is what the records say; it does not cover anything not recorded.")
    lines = [f"{n}. {s['title']}: " + " | ".join(s["lines"]) for n, s in enumerate(sections, 1)]
    return {"today": today.isoformat(), "window_days": days, "sections": sections, "limits": list(dict.fromkeys(limits)),
            "summary_lines": lines, "link": link, "calendar": cal.as_dict(), "calendar_statement": cal.statement(),
            "needs_decision": sum(s["count"] for s in sections if s["key"] in ("decisions", "suspicious"))}


def _slim(i: dict) -> dict:
    return {k: i[k] for k in ("id", "ref", "label", "vendor", "expected_date", "impact_days", "rank") if k in i} | {
        "links": [{k: lk[k] for k in ("code", "name", "start_date", "float_days", "is_critical", "gap_days",
                                      "impact_days")} for lk in i["links"][:2]]}

"""General skills as specialist results.

The modules schedule_link, project_checks, meeting_actions and briefing compute plain data. This module turns that
data (as returned by the read tools in app/tools/query.py) into the SpecialistResult every specialist must return:
a summary, one finding per fact, evidence that points at real records, and, when the records cannot answer, a
`missing_information` line that says what is missing and who must supply it.

Used by the Schedule Intelligence Agent (its link / briefing / actions skills) and by the Analyst Agent's rules mode
(app/agents/loop.py), so both say the same thing in the same words. Nothing here changes a record.
"""
from sqlalchemy.orm import Session

from app.agents.types import SpecialistResult
from app.citations import doc_evidence
from app.models import ProjectDocument
from app.textdates import fmt

MAX_FINDINGS = 12


def ev(type_: str, id_: str, label: str, source: str = "") -> dict:
    """One evidence reference (the same shape as specialists.base.ev; not imported to avoid an import cycle)."""
    return {"type": type_, "id": id_, "label": label, "source": source}


def _plural(n: int, word: str) -> str:
    if n == 1:
        return f"{n} {word}"
    head, _, last = word.rpartition(" ")
    last = last[:-1] + "ies" if last.endswith("y") and last[-2:-1] not in "aeiou" else last + "s"
    return f"{n} {head + ' ' if head else ''}{last}"


def limit_text(limit: str) -> str:
    """'no_logic_links: the sentence' -> 'the sentence' (the code stays in the data, people read the sentence)."""
    return limit.split(": ", 1)[1] if ": " in limit[:30] else limit


def _needs_person(limits: list[str]) -> list[str]:
    return [limit_text(x) for x in limits]


# ---------------------------------------------------------------- late items against the schedule
def link_result(out: dict) -> SpecialistResult:
    items = out["items"]
    late_sub = sum(1 for i in items if i["kind"] == "submittal")
    late_del = len(items) - late_sub
    critical = [i for i in items if i["on_critical_path"] and i["impact_days"] > 0]
    findings, evidence = [], []
    for i in items[:MAX_FINDINGS]:
        findings.append({"label": f"{i['rank']}. {i['ref']} {i['label']}", "detail": i["headline"]})
        evidence.append(ev("delivery" if i["kind"] == "delivery" else "submittal", i["id"],
                           f"{i['ref']} {i['label']}", "Delivery records" if i["kind"] == "delivery"
                           else "Submittal tracker"))
        for lk in i["links"][:2]:
            evidence.append(ev("activity", lk["code"], f"{lk['code']} {lk['name']}", "Schedule"))
    if not items:
        summary = "No late submittals or late deliveries were found in the records."
    else:
        summary = (f"{_plural(len(items), 'late item')} ({_plural(late_sub, 'submittal')}, "
                   f"{_plural(late_del, 'delivery')}). ")
        summary += (f"{_plural(len(critical), 'item')} {'pushes' if len(critical) == 1 else 'push'} the critical "
                    f"path. The worst: {critical[0]['headline']}" if critical else
                    f"Most serious: {items[0]['headline']}")
    return SpecialistResult(
        summary=summary, findings=findings, evidence=list({(e["type"], e["id"]): e for e in evidence}.values()),
        assumptions=["Float and the critical flag are taken as stored in the schedule; Amber did not re-run the "
                     "scheduler's own calculation.", *out.get("assumptions", [])] if items else [],
        missing_information=_needs_person(out["limits"]),
        recommendations=[f"Ask {i['waiting_on'] or 'the owner'} for a firm date for {i['ref']}." for i in items
                         if not i["arrival_known"]][:5],
        data={**out, "needs_human": bool(out["limits"])})


# ---------------------------------------------------------------- briefing
def briefing_result(out: dict) -> SpecialistResult:
    secs = out["sections"]
    counts = {s["key"]: s["count"] for s in secs}
    bits = []
    for key, word in (("decisions", "decision"), ("suspicious", "suspicious email"), ("decisions_due", "decision with a date"),
                      ("deadlines", "deadline"), ("overdue_actions", "overdue action"),
                      ("late_submittals", "late submittal"), ("deliveries", "delivery threatening an activity")):
        if counts.get(key):
            bits.append(_plural(counts[key], word))
    window = out["window_days"]
    summary = (f"Over the next {window} days: " + ", ".join(bits) + ". The first items need your decision."
               if bits else "Nothing needs your decision or is due in the next "
               f"{window} days according to the records.")
    findings = [{"label": s["title"], "detail": " | ".join(s["lines"])} for s in secs]
    evidence = []
    for s in secs:
        for it in s["items"]:
            if isinstance(it, dict) and str(it.get("id", "")).split("_", 1)[0] in {"sub", "dlv", "eml", "quo"}:
                kind = {"sub": "submittal", "dlv": "delivery", "eml": "email", "quo": "quotation"}[it["id"].split("_")[0]]
                evidence.append(ev(kind, it["id"], str(it.get("ref") or it.get("subject") or it["id"]),
                                   "Project records"))
    return SpecialistResult(
        summary=summary, findings=findings, evidence=evidence,
        missing_information=_needs_person(out["limits"]),
        data={**out, "needs_human": bool(out["needs_decision"] or out["limits"])})


# ---------------------------------------------------------------- meeting actions
def actions_result(db: Session, out: dict) -> SpecialistResult:
    rows, counts = out["rows"], out["counts"]
    if not rows:
        return SpecialistResult(
            status="partial", summary="No action items could be read from the project documents.",
            missing_information=_needs_person(out["limits"]) or ["Meeting minutes or an action log"],
            data={**out, "needs_human": True})
    order = ("overdue", "due today", "future", "no date", "done")
    summary = f"{_plural(len(rows), 'action')}: " + ", ".join(f"{counts[k]} {k}" for k in order if counts[k]) + "."
    findings, evidence = [], []
    for r in rows[:MAX_FINDINGS * 2]:
        due = fmt(r["due_date"]) if r["due_date"] else (r["due_text"] or "no date")
        tail = (f" ({r['days_overdue']} days overdue)" if r["status"] == "overdue" else
                f" (in {r['days_until']} days)" if r["status"] == "future" else "")
        why = f" Evidence: {r['evidence']['label']}." if r["evidence"] else ""
        findings.append({"label": f"Action {r['number'] or '-'} ({r['owner']})",
                         "detail": f"{r['action']}. Due {due}: {r['status']}{tail}.{why}"})
        doc = db.get(ProjectDocument, r["document_id"])
        e = doc_evidence(doc, r["quote"], doc.title) if doc else None
        if e:
            evidence.append(e)
        if r["evidence"]:
            evidence.append({k: v for k, v in r["evidence"].items() if k in ("type", "id", "label", "source", "quote")})
    return SpecialistResult(
        summary=summary, findings=findings, evidence=list({(e["type"], e["id"], e.get("quote")): e
                                                           for e in evidence}.values()),
        assumptions=["An action is shown as done only when the log says so or a record or email shows it; otherwise a "
                     "past due date means overdue, not necessarily undone."],
        missing_information=_needs_person(out["limits"]),
        data={**out, "table": out["table"], "needs_human": bool(out["limits"])})


# ---------------------------------------------------------------- committed totals
def totals_result(out: dict, lines: list[str]) -> SpecialistResult:
    summary = (f"Committed purchase order value ({out['committed_count']} orders): " + "; ".join(
        f"{cur} {v['total']:,.2f}" for cur, v in out["overall"].items()) + "." if out["committed_count"]
        else "There are no committed purchase orders to total.")
    return SpecialistResult(
        summary=summary, findings=[{"label": ln.split(":", 1)[0], "detail": ln.split(":", 1)[1].strip()}
                                   for ln in lines if ":" in ln],
        evidence=[ev("purchase_order", p["id"], f"{p['po_number']}", "Purchase orders") for p in out["pos"]],
        missing_information=_needs_person(out["limits"]),
        data={**out, "needs_human": bool(out["limits"])})


# ---------------------------------------------------------------- coverage
COVERAGE_LABELS = {
    "pos_without_delivery_record": "Purchase orders with no delivery record",
    "sent_submittals_without_file": "Submittals marked sent with no file in the register",
    "submittals_without_vendor": "Open submittals with no vendor assigned",
    "open_deliveries_not_in_schedule": "Open deliveries that no schedule activity depends on",
    "po_delivered_but_delivery_open": "Purchase orders marked delivered while a delivery record is still open",
}


def coverage_result(out: dict) -> SpecialistResult:
    findings, evidence = [], []
    for key, label in COVERAGE_LABELS.items():
        rows = out.get(key) or []
        if not rows:
            continue
        names = [str(r.get("po_number") or r.get("number") or r.get("item") or r["id"]) for r in rows]
        findings.append({"label": f"{label} ({len(rows)})", "detail": ", ".join(names[:12])})
        kind = {"pos_without_delivery_record": "purchase_order", "po_delivered_but_delivery_open": "purchase_order",
                "sent_submittals_without_file": "submittal", "submittals_without_vendor": "submittal",
                "open_deliveries_not_in_schedule": "delivery"}[key]
        evidence += [ev(kind, r["id"], str(r.get("po_number") or r.get("number") or r.get("item") or r["id"]),
                        "Project records") for r in rows[:12]]
    summary = (f"{_plural(len(findings), 'gap')} found between the records." if findings
               else "Every record checked has its matching record.")
    return SpecialistResult(summary=summary, findings=findings, evidence=evidence, data={**out, "needs_human": False})


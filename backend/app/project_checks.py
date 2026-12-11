"""General checks over the project's records, usable for any question (no project-specific names or numbers):

    po_totals      committed purchase order value by vendor and overall, one currency at a time
    coverage       what has no matching record (a PO with no delivery record, a sent submittal with no file ...)
    named_records  the records a job's wording points at (PO-2041, SUB-007, A1040, a vendor name, a file name),
                   and the references it names that do not exist
"""
import re
from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    DeliveryRecord, ProjectDocument, PurchaseOrder, Quotation, ScheduleActivity, Submittal, Vendor,
)

NOT_COMMITTED = frozenset({"cancelled", "canceled", "void", "voided", "draft", "rejected", "withdrawn", "superseded"})


def _cur(raw: str | None) -> str:
    c = (raw or "").strip().upper()
    return c or "UNSPECIFIED"


def po_totals(db: Session, project_id: str) -> dict:
    """Committed PO value per vendor and overall, split by currency. Currencies are NEVER added together: with more than
    one currency there is no combined figure, because no exchange rate is held in the records."""
    pos = list(db.scalars(select(PurchaseOrder).where(PurchaseOrder.project_id == project_id)
                          .order_by(PurchaseOrder.po_number)))
    committed = [p for p in pos if (p.status or "").lower() not in NOT_COMMITTED]
    excluded = [p for p in pos if p not in committed]
    by_vendor: dict[tuple[str, str], dict] = {}
    overall: dict[str, dict] = defaultdict(lambda: {"total": 0.0, "po_count": 0})
    for p in committed:
        cur = _cur(p.currency)
        row = by_vendor.setdefault((p.vendor_id, cur), {
            "vendor": p.vendor.name if p.vendor else p.vendor_id, "vendor_id": p.vendor_id, "currency": cur,
            "total": 0.0, "po_count": 0, "po_numbers": []})
        row["total"] += p.amount
        row["po_count"] += 1
        row["po_numbers"].append(p.po_number)
        overall[cur]["total"] += p.amount
        overall[cur]["po_count"] += 1
    rows = sorted(by_vendor.values(), key=lambda r: (r["currency"], -r["total"]))
    for r in rows:
        r["total"] = round(r["total"], 2)
    totals = {c: {"total": round(v["total"], 2), "po_count": v["po_count"]} for c, v in sorted(overall.items())}
    limits = []
    if "UNSPECIFIED" in totals:
        limits.append("currency_missing: some purchase orders have no currency recorded; they are totalled apart as "
                      "UNSPECIFIED and not assumed to be any currency.")
    if len(totals) > 1:
        limits.append(f"mixed_currencies: the orders are in {', '.join(totals)}; no combined total is given because "
                      "no exchange rate is held in the project records.")
    if not committed:
        limits.append("no_purchase_orders: the project has no committed purchase orders to total.")
    return {"by_vendor": rows, "overall": totals, "currencies": list(totals), "combined_total": None
            if len(totals) != 1 else next(iter(totals.values()))["total"],
            "committed_count": len(committed), "excluded": [{"po_number": p.po_number, "status": p.status,
                                                            "amount": p.amount, "currency": _cur(p.currency)}
                                                           for p in excluded],
            "pos": [{"id": p.id, "po_number": p.po_number, "amount": p.amount, "currency": _cur(p.currency),
                     "vendor": p.vendor.name if p.vendor else None, "status": p.status} for p in committed],
            "limits": limits}


def coverage(db: Session, project_id: str) -> dict:
    """What has no matching record. Each list is a plain fact about the data; none of it is a judgement."""
    pos = list(db.scalars(select(PurchaseOrder).where(PurchaseOrder.project_id == project_id)))
    dlv = list(db.scalars(select(DeliveryRecord).where(DeliveryRecord.project_id == project_id)))
    has_delivery = {d.purchase_order_id for d in dlv}
    no_delivery = [{"id": p.id, "po_number": p.po_number, "description": p.description, "status": p.status}
                   for p in pos if p.id not in has_delivery and (p.status or "").lower() not in NOT_COMMITTED
                   and (p.status or "").lower() != "delivered"]
    no_file = [{"id": s.id, "number": s.number, "title": s.title, "status": s.status}
               for s in db.scalars(select(Submittal).where(Submittal.project_id == project_id))
               if s.status in ("submitted", "under_review", "approved", "revise_resubmit") and not s.document_id]
    no_vendor = [{"id": s.id, "number": s.number, "title": s.title}
                 for s in db.scalars(select(Submittal).where(Submittal.project_id == project_id))
                 if not s.vendor_id and s.status != "approved"]
    acts = list(db.scalars(select(ScheduleActivity).where(ScheduleActivity.project_id == project_id)))
    feeding = {a.depends_on_delivery_id for a in acts if a.depends_on_delivery_id}
    open_not_in_schedule = [{"id": d.id, "item": d.item, "po_number": d.purchase_order.po_number}
                            for d in dlv if d.status != "delivered" and d.id not in feeding]
    status_mismatch = [{"id": p.id, "po_number": p.po_number}
                       for p in pos if (p.status or "").lower() == "delivered" and any(
                           d.purchase_order_id == p.id and d.status != "delivered" for d in dlv)]
    return {"pos_without_delivery_record": no_delivery, "sent_submittals_without_file": no_file,
            "submittals_without_vendor": no_vendor, "open_deliveries_not_in_schedule": open_not_in_schedule,
            "po_delivered_but_delivery_open": status_mismatch,
            "counts": {"purchase_orders": len(pos), "deliveries": len(dlv), "schedule_activities": len(acts)}}


_REF = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,6}-\d{2,6})(?![A-Za-z0-9])")


def named_records(db: Session, project_id: str, text: str) -> dict:
    """The records the wording points at. A reference that looks like a record number but matches none is reported as
    not found - never silently dropped, never replaced by a near match."""
    from app.schedule_link import code_in

    refs: list[tuple[dict, str]] = []  # (record, reference people write)
    names: list[tuple[dict, str]] = []  # (record, a file name or title that may be quoted in full)

    for p in db.scalars(select(PurchaseOrder).where(PurchaseOrder.project_id == project_id)):
        refs.append(({"type": "purchase_order", "id": p.id, "label": f"{p.po_number} {p.description}"}, p.po_number))
    for s in db.scalars(select(Submittal).where(Submittal.project_id == project_id)):
        refs.append(({"type": "submittal", "id": s.id, "label": f"{s.number} {s.title}"}, s.number))
    for q in db.scalars(select(Quotation).where(Quotation.project_id == project_id)):
        refs.append(({"type": "quotation", "id": q.id, "label": f"{q.reference} {q.package}"}, q.reference))
    for a in db.scalars(select(ScheduleActivity).where(ScheduleActivity.project_id == project_id)):
        refs.append(({"type": "activity", "id": a.activity_code, "label": f"{a.activity_code} {a.name}"},
                     a.activity_code))
    for d in db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == project_id)):
        names.append(({"type": "document", "id": d.id, "label": d.title}, d.filename or ""))
        names.append(({"type": "document", "id": d.id, "label": d.title}, d.title or ""))
    for v in db.scalars(select(Vendor).where(Vendor.project_id == project_id)):
        names.append(({"type": "vendor", "id": v.id, "label": v.name}, v.name or ""))
    found: list[dict] = []
    seen: set[str] = set()
    for rec, ref in refs:
        if ref and code_in(text, ref) and rec["id"] not in seen:
            seen.add(rec["id"])
            found.append(rec)
    low = text.lower()
    for rec, name in names:
        if len(name) >= 5 and name.lower() in low and rec["id"] not in seen:
            seen.add(rec["id"])
            found.append(rec)
    squash = lambda r: re.sub(r"[^a-z0-9]", "", r.lower())  # noqa: E731
    known = {squash(ref) for _, ref in refs} | {squash(n) for _, n in names}
    missing: list[str] = []
    for m in _REF.finditer(text):
        if squash(m[1]) not in known and m[1].upper() not in missing:
            missing.append(m[1].upper())
    prefixes = {re.match(r"[A-Za-z]+", r["id"])[0].upper() for r, _ in refs if r["type"] == "activity"
                and re.match(r"[A-Za-z]+", r["id"])}
    for pre in prefixes:  # activity codes without a hyphen (A1040): a code in the same style that does not exist
        for m in re.finditer(rf"(?<![A-Za-z0-9]){pre}\d{{3,5}}(?![A-Za-z0-9])", text):
            if squash(m[0]) not in known and m[0].upper() not in missing:
                missing.append(m[0].upper())
    return {"found": found, "not_found": missing}


# ---------------------------------------------------------------- what the records cannot answer
_BUDGET = re.compile(r"\bbudget\w*\b[^\n]{0,60}?(?:(?:USD|INR|EUR|GBP|AED|SAR|CAD|AUD|SGD|US\$|Rs\.?|\$|\u20b9|\u20ac|"
                     r"\u00a3)\s?\d[\d,]*(?:\.\d+)?|\d[\d,]{3,}(?:\.\d+)?\s?(?:USD|INR|EUR|GBP|AED|SAR|CAD|AUD|SGD))",
                     re.I)


def totals_lines(t: dict) -> list[str]:
    """Plain lines from `po_totals`: one per vendor and currency, then the overall total per currency."""
    lines = [f"{r['vendor']}: {r['currency']} {r['total']:,.2f} ({r['po_count']} PO{'s' if r['po_count'] != 1 else ''}: "
             f"{', '.join(r['po_numbers'][:6])})" for r in t["by_vendor"]]
    for cur, v in t["overall"].items():
        lines.append(f"Overall committed in {cur}: {cur} {v['total']:,.2f} ({v['po_count']} PO"
                     f"{'s' if v['po_count'] != 1 else ''})")
    return lines


def data_gaps(db: Session, project_id: str, text: str = "") -> list[dict]:
    """What the stored records cannot answer, each with the input a person must give. Only the gaps that matter for the
    wording of the job are returned (a question about the programme gets the schedule gaps, one about spend gets the
    budget gap). Each: {"code", "message", "needs"}. Nothing here fills a gap: it only names it."""
    from app.schedule_link import words

    low = (text or "").lower()
    everything = not low.strip()
    out: list[dict] = []
    acts = list(db.scalars(select(ScheduleActivity).where(ScheduleActivity.project_id == project_id)))
    if everything or re.search(r"schedul|programme|critical|complet|end date|finish|delay|late|slip|activit|float", low):
        if not acts:
            out.append({"code": "no_schedule", "message": "The project has no schedule activities.",
                        "needs": "the programme (activity list with dates)"})
        elif not any(a.predecessors for a in acts):
            out.append({"code": "no_logic_links",
                        "message": "No schedule activity lists a predecessor, so the completion date cannot be "
                                   "recomputed from the records. Only the stored dates and float are shown.",
                        "needs": "the programme with its relationships (predecessors) or the scheduler's own forecast"})
    if not everything and re.search(r"working[\s-]*days?|business[\s-]*days?|workdays?|holiday|calendar|lead[\s-]*time|"
                                    r"order[\s-]*by|\bfloat\b", low):
        from app.services.workcal import load_calendar

        if load_calendar(db, project_id).assumed:
            out.append({"code": "no_working_calendar",
                        "message": "The project holds no working calendar, so working days are counted Monday to Friday "
                                   "with no holidays (assumed).",
                        "needs": "the project working week and holiday dates (a calendar document or setting)"})
    if everything or re.search(r"budget|spend|cost|over\s?run|afford|within\s+\w+\s*budget|variance", low):
        docs = list(db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == project_id)))
        if not any(_BUDGET.search(d.content_text or "") for d in docs):
            out.append({"code": "no_budget_figure",
                        "message": "No budget figure is stored in the project records or documents, so spend cannot be "
                                   "compared with a budget. Committed order values are shown instead.",
                        "needs": "the budget for the package or project, with its currency"})
    if everything or re.search(r"spec|compl(?:y|iance)|meets?\b|technical|requirement", low):
        specs = [d for d in db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == project_id))
                 if d.doc_type == "specification" or re.search(r"\bspec", f"{d.title} {d.filename}", re.I)]
        spec_words = set()
        for d in specs:
            spec_words |= words(f"{d.title} {d.filename} {(d.content_text or '')[:4000]}")
        packages = {q.package for q in db.scalars(select(Quotation).where(Quotation.project_id == project_id))}
        for pkg in sorted(packages):
            mine = words(pkg)
            if mine and not (mine & spec_words):
                out.append({"code": "no_spec_for_package",
                            "message": f"No specification document in the records covers '{pkg}', so its quotations "
                                       "cannot be checked against requirements.",
                            "needs": f"the specification section for {pkg}"})
    return out

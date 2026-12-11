"""Record coverage: "which PO has no delivery record", "vendors without a purchase order", "submittals with no file".

One general rule, many questions: entity A WITHOUT (or WITH) a related entity B.

    parse_coverage(text)                       the question -> {"subject", "related", "mode"} or None
    coverage(db, project_id, subject, related, mode)   the answer, counted from the records

The answer lists the records that match AND counts the others, so "1 of 6" is always checkable:
    {"subject_label", "related_label", "mode", "total", "matching": [rows], "others": n, "rows_other": [rows]}
Every number comes from counting rows; the wording never adds a record the data does not have.
Only pairs with a real link in the data are answered (see RELATIONS); anything else returns None, and the
planner then falls back to its other skills instead of guessing.
"""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    DeliveryRecord, EmailMessage, ProjectDocument, PurchaseOrder, Quotation, ScheduleActivity, Submittal, Vendor,
)

# entity -> (words people use, singular label, plural label)
ENTITIES: dict[str, tuple[tuple[str, ...], str, str]] = {
    "purchase_order": ((r"purchase\s+orders?", r"p\.?o\.?s?", r"orders?"), "purchase order", "purchase orders"),
    "delivery": ((r"deliver(?:y|ies)\s+(?:records?|entr(?:y|ies)|dates?)", r"deliver(?:y|ies)", r"shipments?"),
                 "delivery record", "delivery records"),
    "submittal": ((r"submittals?",), "submittal", "submittals"),
    "vendor": ((r"vendors?", r"suppliers?", r"subcontractors?"), "vendor", "vendors"),
    "quotation": ((r"quotations?", r"quotes?", r"bids?", r"offers?"), "quotation", "quotations"),
    "activity": ((r"(?:schedule\s+)?activit(?:y|ies)", r"tasks?"), "schedule activity", "schedule activities"),
    "document": ((r"documents?", r"files?"), "document", "documents"),
    "email": ((r"e-?mails?", r"correspondence", r"messages?"), "email", "emails"),
}
_WITHOUT = (r"(?:(?:has|have|had|with|having|got|there\s+(?:is|are))\s+no|without|lack(?:s|ing)?|missing|"
            r"(?:does|do)(?:\s+not|n'?t)\s+have(?:\s+(?:a|any))?|(?:has|have)(?:\s+not|n'?t)\s+(?:got|had|received)|"
            r"(?:is|are)(?:\s+not|n'?t)\s+(?:yet\s+)?(?:linked|matched|tied|connected|attached|covered|assigned|"
            r"associated|paired)\s*(?:to|with)?|never\s+(?:had|got|received)|(?:is|are)\s+yet\s+to\s+(?:have|get)|"
            r"not\s+(?:yet\s+)?(?:linked|matched|tied|connected|attached|covered)\s*(?:to|with)?|"
            r"no\s+(?:matching|related|linked|corresponding))")
_WITH = r"(?:has|have|had|with|having|(?:is|are)\s+(?:linked|matched|tied|connected|attached)\s*(?:to|with)?)"
_FILL = r"(?:(?:a|an|any|the|one|matching|related|linked|corresponding|single|at\s+least\s+one|yet|record\s+of)\s+)*"


def _alt(key: str) -> str:
    return "|".join(ENTITIES[key][0])


def _entity_of(word: str) -> str | None:
    w = re.sub(r"\s+", " ", word.lower().strip())
    for key in ENTITIES:  # the long delivery/purchase order phrases come first in each tuple
        if any(re.fullmatch(p, w) for p in ENTITIES[key][0]):
            return key
    return None


_ANY = "|".join(f"(?:{_alt(k)})" for k in ENTITIES)
_Q = re.compile(rf"\b(?P<a>{_ANY})\b(?P<mid>[^.?!;]{{0,45}}?)\b(?P<cue>{_WITHOUT}|{_WITH})\b\s*{_FILL}"
                rf"(?P<b>{_ANY})\b", re.I)

# (A, B): how to find A rows that have no B. Each returns {A id: how many B it has}.
RELATIONS: dict[tuple[str, str], str] = {
    ("purchase_order", "delivery"): "A purchase order is linked to a delivery record by the record's purchase order.",
    ("delivery", "activity"): "A delivery is linked to a schedule activity when the activity depends on it.",
    ("activity", "delivery"): "A schedule activity is linked to a delivery when it depends on one.",
    ("submittal", "document"): "A submittal has a document when a file is linked to it in the register.",
    ("submittal", "vendor"): "A submittal has a vendor when a responsible vendor is recorded.",
    ("vendor", "purchase_order"): "A vendor is linked to a purchase order by the order's vendor.",
    ("vendor", "submittal"): "A vendor is linked to a submittal by the submittal's responsible vendor.",
    ("vendor", "quotation"): "A vendor is linked to a quotation by the quotation's vendor.",
    ("vendor", "email"): "A vendor is linked to an email by the email's vendor.",
    ("vendor", "delivery"): "A vendor is linked to a delivery through the delivery's purchase order.",
    ("quotation", "purchase_order"): "A quotation is linked to a purchase order when the same vendor holds an order.",
    ("document", "submittal"): "A document is linked to a submittal when a submittal points at it.",
}


def parse_coverage(text: str) -> dict | None:
    """{"subject", "related", "mode": "without"|"with"} when the text asks that kind of question, else None."""
    for m in _Q.finditer(text or ""):
        a, b = _entity_of(m.group("a")), _entity_of(m.group("b"))
        if not a or not b or a == b or (a, b) not in RELATIONS:
            continue
        cue = m.group("cue").lower()
        mode = "with" if re.fullmatch(_WITH, cue, re.I) else "without"
        return {"subject": a, "related": b, "mode": mode}
    return None


# ---------------------------------------------------------------- counting
def _counts(db: Session, pid: str, a: str, b: str) -> tuple[list[dict], dict[str, int]]:
    """(the A rows, {A id: number of B})."""
    def count_by(rows, key) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in rows:
            k = key(r)
            if k:
                out[k] = out.get(k, 0) + 1
        return out

    def q(model):  # noqa: ANN001, ANN202
        return list(db.scalars(select(model).where(model.project_id == pid)))

    if a == "purchase_order":
        rows = [{"id": p.id, "ref": p.po_number, "label": p.description, "vendor": p.vendor.name if p.vendor else None,
                 "type": "purchase_order"} for p in q(PurchaseOrder)]
        return rows, count_by(q(DeliveryRecord), lambda d: d.purchase_order_id)
    if a == "delivery":
        rows = [{"id": d.id, "ref": d.purchase_order.po_number, "label": d.item,
                 "vendor": d.purchase_order.vendor.name if d.purchase_order.vendor else None, "type": "delivery"}
                for d in q(DeliveryRecord)]
        return rows, count_by(q(ScheduleActivity), lambda s: s.depends_on_delivery_id)
    if a == "activity":
        rows = [{"id": s.id, "ref": s.activity_code, "label": s.name, "vendor": None, "type": "schedule_activity"}
                for s in q(ScheduleActivity)]
        return rows, {s.id: 1 for s in q(ScheduleActivity) if s.depends_on_delivery_id}
    if a == "submittal":
        rows = [{"id": s.id, "ref": s.number, "label": s.title, "vendor": s.vendor.name if s.vendor else None,
                 "type": "submittal"} for s in q(Submittal)]
        have = {s.id: 1 for s in q(Submittal) if (s.document_id if b == "document" else s.vendor_id)}
        return rows, have
    if a == "vendor":
        rows = [{"id": v.id, "ref": v.name, "label": v.trade, "vendor": v.name, "type": "vendor"} for v in q(Vendor)]
        if b == "purchase_order":
            return rows, count_by(q(PurchaseOrder), lambda p: p.vendor_id)
        if b == "submittal":
            return rows, count_by(q(Submittal), lambda s: s.vendor_id)
        if b == "quotation":
            return rows, count_by(q(Quotation), lambda x: x.vendor_id)
        if b == "email":
            return rows, count_by(q(EmailMessage), lambda m: m.vendor_id)
        return rows, count_by(q(DeliveryRecord), lambda d: d.purchase_order.vendor_id)
    if a == "quotation":
        rows = [{"id": x.id, "ref": x.reference, "label": x.package, "vendor": x.vendor.name if x.vendor else None,
                 "type": "quotation"} for x in q(Quotation)]
        orders = count_by(q(PurchaseOrder), lambda p: p.vendor_id)
        return rows, {x.id: orders[x.vendor_id] for x in q(Quotation) if x.vendor_id in orders}
    if a == "document":
        rows = [{"id": d.id, "ref": d.filename, "label": d.title, "vendor": None, "type": "document"}
                for d in q(ProjectDocument)]
        return rows, count_by(q(Submittal), lambda s: s.document_id)
    raise ValueError(f"No coverage rule for {a} without {b}")


def coverage(db: Session, project_id: str, subject: str, related: str, mode: str = "without") -> dict:
    if (subject, related) not in RELATIONS:
        raise ValueError(f"Amber cannot compare {subject} with {related}")
    rows, have = _counts(db, project_id, subject, related)
    for r in rows:
        r["related_count"] = have.get(r["id"], 0)
    without = [r for r in rows if r["related_count"] == 0]
    withs = [r for r in rows if r["related_count"] > 0]
    matching, others = (without, withs) if mode == "without" else (withs, without)
    sing, plur = ENTITIES[subject][1], ENTITIES[subject][2]
    rsing = ENTITIES[related][1]
    noun = plur if len(rows) != 1 else sing
    if mode == "without":
        summary = (f"{len(matching)} of {len(rows)} {noun} {'has' if len(matching) == 1 else 'have'} no {rsing}. "
                   f"The other {len(others)} have at least one.")
    else:
        summary = (f"{len(matching)} of {len(rows)} {noun} {'has' if len(matching) == 1 else 'have'} at least one "
                   f"{rsing}. The other {len(others)} have none.")
    return {"subject": subject, "related": related, "mode": mode, "subject_label": plur, "related_label": rsing,
            "total": len(rows), "matching": matching, "others": len(others), "rows_other": others,
            "rule": RELATIONS[(subject, related)], "summary": summary}

"""What does the request point at? Vague words are counted against the records instead of guessed.

    quiet_request(text)                          "whoever has gone quiet", "who has not replied"
    resolve_item_phrase(db, project_id, text)    "the pumps": how many different records match, and what to ask

Rules:
  * A record number in the request (PO-1004, SUB-002) settles it: nothing is vague.
  * A phrase such as "the pumps" is matched against the words of every purchase order, delivery, submittal and
    quotation package. One match is used and named. Two or more are AMBIGUOUS: Amber stops with one question whose
    options are built from those records (it never picks one for you).
  * A vendor named in the request narrows the matches to that vendor's records first.
  * When the request is about late items, only late items are counted; otherwise every matching record is.
  * Casual wording ("who is ducking us", "who's dragging their feet", "what's stuck") is not a filter Amber can
    apply literally, so `vague_request` says in one sentence how it was read; that sentence opens the report.
"""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DeliveryRecord, PurchaseOrder, Quotation, Submittal, Vendor
from app.services.replies import _words, refs_in

QUIET = re.compile(
    r"\b(?:gone|going|went|been)\s+(?:quiet|silent|dark|cold|missing)\b|\bradio\s+silence\b|\bunresponsive\b|"
    r"\bghost(?:ed|ing)?\b|\b(?:have|has|haven'?t|hasn'?t|did\s*n'?t|didn'?t|not|never|yet\s+to)\s+(?:yet\s+)?"
    r"(?:replied|responded|answered|got\s+back|come\s+back|written\s+back|heard)\b|"
    r"\bno\s+(?:reply|response|answer|word)\b|\b(?:not|n't)\s+heard\s+(?:back|from)\b|\bgone\s+silent\b|"
    r"\bsilent\b|\bquiet\b", re.I)

QUIET_RULE = ("'Gone quiet' was read as: a vendor that owes a late item and has sent no email since our last email "
              "to them (or none in the last 30 days if we have not written to them). A vendor that replied, even "
              "without a date, has not gone quiet.")

_VAGUE: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"\b(?:duck(?:ing|s|ed)?|dodg(?:e|es|ed|ing)|avoid(?:s|ed|ing)\s+(?:us|me|our)|ignor(?:e|es|ed|ing)\s+"
                r"(?:us|me|our)|stonewall\w*|go(?:ne|ing)\s+dark|hid(?:e|es|ing)|not\s+answering|screening\s+(?:our|my))\b(?:\s+(?:us|me))?",
                re.I),
     "ducking us"),
    (re.compile(r"\b(?:drag(?:ging|s|ged)?\s+(?:their|its|his|her|the)\s+(?:feet|heels)|stall(?:ing|s|ed)|"
                r"slack(?:ing|s|ed)|lagg(?:ing|ards?)|sitting\s+on|holding\s+(?:things|us|the\s+job|the\s+project)\s+up|"
                r"fall(?:ing|en)?\s+behind|worst\s+offenders?|trouble\s*makers?|problem\s+(?:vendors?|suppliers?))\b",
                re.I),
     "dragging their feet"),
    (re.compile(r"\b(?:stuck|stalled|blocked|bottlenecks?|hung\s+up|going\s+nowhere|not\s+moving)\b", re.I),
     "stuck"),
)
_READING = {
    "ducking us": ("the vendors that owe a late submittal or delivery and have not answered our last email (or were "
                   "never written to), each with the items they owe and how late they are"),
    "dragging their feet": ("the vendors that owe a submittal or delivery past its due date, each with the item, how "
                            "many working days late it is and who owes it"),
    "stuck": ("items held up, meaning submittals not yet submitted and deliveries not yet delivered past their due "
              "date, with who owes each (items already submitted or with the reviewer are not counted)"),
}


def vague_request(text: str) -> dict | None:
    """None for a precise request. For casual wording: {"phrase": the words found, "reading": one sentence saying how
    Amber read it}. Amber never turns such words into a filter it did not state."""
    for rx, key in _VAGUE:
        m = rx.search(text or "")
        if m:
            phrase = re.sub(r"\s+", " ", m.group(0)).strip()
            return {"phrase": phrase, "kind": key, "reading": f"\"{phrase}\" is casual wording, not a rule Amber can measure, so it was read as: "
                                                  f"{_READING[key]}."}
    return None


# overlapping scan (a zero-width lookahead), so "the vendor about the pumps" yields both "the vendor about the" and
# "the pumps"
_PHRASE = re.compile(r"(?=\b((?:the|our|those|these|all|every|any|that|this)\s+(?:[a-z][a-z-]*\s+){0,2}[a-z][a-z-]*)\b)")
_LATE_WORDS = re.compile(r"\b(?:late|overdue|behind|slipp\w+|delayed?|outstanding)\b", re.I)


def quiet_request(text: str) -> bool:
    return bool(QUIET.search(text or ""))


def named_records(text: str) -> list[str]:
    return refs_in(text)


def _candidates(db: Session, project_id: str) -> list[dict]:
    """One entry per thing a person might mean: a PO (with its deliveries), a submittal, a quotation package."""
    out: list[dict] = []
    deliveries: dict[str, list[tuple[str, str]]] = {}
    for d in db.scalars(select(DeliveryRecord).where(DeliveryRecord.project_id == project_id)):
        deliveries.setdefault(d.purchase_order_id, []).append((d.id, d.item))
    for p in db.scalars(select(PurchaseOrder).where(PurchaseOrder.project_id == project_id)
                        .order_by(PurchaseOrder.po_number)):
        label = p.description
        out.append({"key": f"po:{p.id}", "kind": "purchase_order", "id": p.id, "ref": p.po_number, "label": label,
                    "vendor_id": p.vendor_id, "vendor": p.vendor.name if p.vendor else None,
                    "words": _words(" ".join([label, *(i for _, i in deliveries.get(p.id, []))])),
                    "item_ids": [p.id, *(d for d, _ in deliveries.get(p.id, []))]})
    for s in db.scalars(select(Submittal).where(Submittal.project_id == project_id).order_by(Submittal.number)):
        out.append({"key": f"sub:{s.id}", "kind": "submittal", "id": s.id, "ref": s.number, "label": s.title,
                    "vendor_id": s.vendor_id, "vendor": s.vendor.name if s.vendor else None,
                    "words": _words(s.title), "item_ids": [s.id]})
    seen = {re.sub(r"\W+", " ", c["label"].lower()).strip() for c in out}
    for q in db.scalars(select(Quotation).where(Quotation.project_id == project_id).order_by(Quotation.package)):
        norm = re.sub(r"\W+", " ", q.package.lower()).strip()
        if norm in seen:
            continue
        seen.add(norm)
        out.append({"key": f"pkg:{norm}", "kind": "quotation_package", "id": q.id, "ref": q.package,
                    "label": q.package, "vendor_id": None, "vendor": None, "words": _words(q.package),
                    "item_ids": [q.id]})
    return out


def _vendor_ids(db: Session, project_id: str, text: str) -> set[str]:
    ids = set()
    for v in db.scalars(select(Vendor).where(Vendor.project_id == project_id)):
        first = v.name.split()[0] if v.name else ""
        if any(len(n) >= 4 and re.search(rf"\b{re.escape(n)}\b", text, re.I) for n in {v.name, first}):
            ids.add(v.id)
    return ids


def _describe(c: dict, late: dict[str, int]) -> str:
    days = max((late.get(i, 0) for i in c["item_ids"]), default=0)
    who = f" ({c['vendor']})" if c.get("vendor") else ""
    return f"{c['ref']} {c['label']}{who}" + (f", {days} days late" if days else "")


def resolve_item_phrase(db: Session, project_id: str, text: str, late_days: dict[str, int] | None = None) -> dict | None:
    """None when the request is not vague about an item. Otherwise
    {"phrase", "words", "matches": [...], "count", "ambiguous", "question", "options", "interpretation"}.
    `late_days` ({record id: days late}) lets the question say how late each option is."""
    text = text or ""
    if refs_in(text):
        return None  # a record number settles it
    lowered = text.lower()
    cands = _candidates(db, project_id)
    vocab = set().union(*(c["words"] for c in cands)) if cands else set()
    late_days = late_days or {}
    vendors = _vendor_ids(db, project_id, text)
    only_late = bool(_LATE_WORDS.search(lowered)) and bool(late_days)
    for m in _PHRASE.finditer(lowered):
        phrase = m.group(1)
        words = {w for w in _words(phrase) if w in vocab}
        if not words:
            continue
        found = [c for c in cands if words <= c["words"]]
        if vendors:
            found = [c for c in found if c["vendor_id"] in vendors]
        if only_late:
            found = [c for c in found if any(i in late_days for i in c["item_ids"])]
        if not found:
            continue
        options = [_describe(c, late_days) for c in found]
        if len(found) == 1:
            # one match is only USED to narrow the request when the phrase is what the verb acts on
            # ("chase ... about the edge protection"); a stray "the delivery schedule" must not narrow anything
            anchored = bool(re.search(r"(?:chase|e-?mail|remind|contact|follow[- ]?up|write\s+to|nudge|call)\b[^.;]{0,50}?"
                                      r"\b(?:about|on|for|regarding|over|re)\s+" + re.escape(phrase), lowered))
            if not anchored:
                continue
            return {"phrase": phrase, "words": sorted(words), "matches": found, "count": 1, "ambiguous": False,
                    "options": options, "question": "",
                    "interpretation": f"'{phrase}' matched one record, {options[0]}, so Amber used it."}
        shown = options[:6]
        question = (f"'{phrase}' matches {len(found)} different records: " + "; ".join(
            f"{i}) {o}" for i, o in enumerate(shown, 1)) + (f"; and {len(found) - 6} more" if len(found) > 6 else "")
            + ". Which one do you mean? Send the request again naming it by number (for example "
            f"'{found[0]['ref']}'), so Amber does not guess.")
        return {"phrase": phrase, "words": sorted(words), "matches": found, "count": len(found), "ambiguous": True,
                "options": options, "question": question,
                "interpretation": f"'{phrase}' matched {len(found)} records, so Amber did not choose one."}
    return None

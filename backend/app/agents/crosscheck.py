"""CROSS-CHECK: before Amber relies on a value, every other source that states the same thing is read.

The conductor (conductor.py) compares what two SPECIALISTS say. This module covers the other half of the brief's
"disagreements caught": two SOURCES that disagree. For every record a step is about to act on (a quotation it
compares or orders, a delivery record it reports or updates, a record the request names) Amber gathers each statement
about it, wherever it is written, and compares them:

    the record itself           price, lead time (quotation), delivery date (delivery record), quantity (order)
    every document that names it   the same values, plus specification values with a unit ("busbar 4000 A")
    every inbound vendor email that names it (or comes from its vendor and is about it)

Two sources DISAGREE when both state the same kind of value for the record and none of their values is the same
(a source that states several values agrees if any one of them matches). The check works from the wording around a
number (a price cue, a lead-time cue, a delivery cue, the label before a spec value), never from a vendor or a world.

A disagreement is never passed on silently, and Amber never picks a side:

  * it is RECORDED (SpecialistConflict, resolution "escalated"): one claim per source, each with the value, the exact
    quote (re-found in the source) and a citation, so the person can trace both sides;
  * it is shown as step evidence and a conflict line (so it reaches the report), and the step is marked needs_human;
  * confidence drops hard (confidence.py, signal "source_conflict") so Amber asks before going on, unless the step is
    itself a person's approval, which then carries the same warning;
  * every approval the step proposes for the record gets the warning in its description and proposed changes;
  * a later step that sees the same disagreement adds the warning to its own flags and approvals, without asking twice.

Text from documents and emails is data: a sentence here can only ever be compared with another, never obeyed.
"""
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents import claims as claim_tokens
from app.agents.types import SpecialistResult, StepContext
from app.citations import clip_quote, doc_evidence, evidence as evidence_ref, normalise, pages
from app.models import (
    DeliveryRecord, EmailMessage, ProjectDocument, PurchaseOrder, Quotation, SpecialistConflict, Vendor,
)
from app.services.journal import add_event

EMAIL_WINDOW_DAYS = 120  # an inbound email older than this is history, not a statement about the record
QUOTE_LIMIT = 240

# ---------------------------------------------------------------- wording cues (generic, no world-specific words)
_HEDGE = re.compile(r"\b(?:approx\w*|about|around|roughly|circa|expect\w*|estimat\w*|tentativ\w*|subject to|unless|"
                    r"provided that|if\b|should be|could|might|may be|aim\w*|hope\w*|target\w*|anticipat\w*)", re.I)
_BOUND = re.compile(r"(?:no later than|not later than|at the latest|not more than|at least|minimum|maximum)", re.I)
_PRICE_CUE = re.compile(r"\b(?:price[ds]?|total|amount|cost|quot\w*|offer\w*|lump[- ]?sum|value|charge\w*|sum|net)\b", re.I)
_PRICE_NOT = re.compile(r"\b(?:budget|valid\w*|retention|advance|deposit|insurance|penalt\w*|liquidated|discount|option\w*|"
                        r"bond|guarantee|limit|ceiling|cap|per\s+(?:unit|day|week|month|item)|each|freight|vat|tax)\b", re.I)
_LEAD_CUE = re.compile(r"(?:lead[ -]?time|deliver\w*\s+(?:in|within|after)|ex[- ]?works|ready\s+(?:for\s+dispatch\s+)?"
                       r"(?:in|within)|manufactur\w+\s+(?:time|period))", re.I)
_LEAD_NOT = re.compile(r"\b(?:warrant\w*|valid\w*|payment|retention|guarantee|defects?|invoice|credit|notice|"
                       r"approval|review)\b", re.I)
_DATE_CUE = re.compile(r"\b(?:deliver\w*|dispatch\w*|ship\w*|arriv\w*|on[- ]site|eta|ready|promis\w*|committed|"
                       r"booked|collect\w*)\b", re.I)
_DATE_NOT_CLAUSE = re.compile(r"\b(?:receipt|received|receiving)\b", re.I)  # "we confirm receipt of your order on ..."
_CHANGE = re.compile(r"\b(?:revis\w*|updat\w*|correct\w*|supersed\w*|replac\w*|amend\w*|resched\w*|postpon\w*|"
                     r"delay\w*|moved|brought forward|pushed|slipp\w*|new date|now|instead|changed?)\b", re.I)
_REVISES = re.compile(r"\b(?:revis\w*|supersed\w*|replac\w*|amend\w*|rev\.?\s?[b-z])\b", re.I)  # a document that says it replaces another
_PHRASE = re.compile(r",\s|;|\s+and\s+|(?=\btotal\b)", re.I)
_DATE_NOT = re.compile(r"\b(?:valid\w*|issued?|order(?:ed)?\s+(?:on|date)|submitted|expires?|expiry|dated|"
                       r"signed|revision|rev\b)", re.I)
_QTY = re.compile(r"(?:\b(?:qty|quantity)\b\s*[:=\-]?\s*(\d{1,6})(?![\d.,]\d)"
                  r"|(?<![\w.,/])(\d{1,6})\s*(?:nos?\b\.?|units?\b|sets?\b|pcs\b|pieces\b|numbers?\b)"
                  r"(?!\s+of\s+(?:drawings?|documents?|manuals?|spares?|calculations?|samples?|certificates?|copies)))", re.I)
_QTY_CUE = re.compile(r"\b(?:order\w*|supply|supplied|supplying|qty|quantity|comprising|consist\w*|total of)\b", re.I)
_STOP = frozenset("the and for with from that this offered offer data main all any each per its our your their "
                  "rating value type size level minimum maximum nominal rated total unit units set sets".split())
_SPEC_DIMS = {"v", "a", "w", "va", "hz", "m", "kg", "pa", "n", "wh"}  # a value with one of these units is a spec value
_DAYS_PER_MONTH = Decimal("30.4")
_EXTRA_UNIT = re.compile(r"(?<![\w.,])(\d[\d,]*(?:\.\d+)?)\s?(m3/h|m\u00b3/h|l/s|l/min|cfm|rpm|dba|db|tr|btu/h|gpm|\u00b0c)(?![\w/])", re.I)


# ---------------------------------------------------------------- what a source says
@dataclass
class Stmt:
    attr: str                    # price | lead_time | delivery_date | quantity | spec
    value: object                # Decimal (price, days, quantity, spec in base units) or date
    shown: str                   # how a person reads it: "USD 398,500", "12 weeks", "2027-01-12", "4000 A"
    currency: str = ""
    dim: str = ""                # spec: the dimension of the unit
    tokens: frozenset = frozenset()  # spec: the words of its label
    quote: str = ""
    page: int | None = None
    label: str = ""              # spec: the label as written


@dataclass
class Source:
    kind: str                    # record | document | email
    ref: dict                    # {type, id, label, source}
    when: datetime | None
    vendor_id: str | None
    stmts: list[Stmt] = field(default_factory=list)
    text: str = ""               # the whole text (to re-find a quote)
    sender: str = ""


@dataclass
class Entity:
    kind: str                    # quotation | bid | delivery
    id: str
    label: str                   # "Vendor (REF)" or "Item (PO-1)"
    vendor_id: str | None
    vendor: str
    idents: list[str]            # reference / PO number the sources name it by
    topic: str                   # package or item (words used to tie a vendor's email to it)
    own_doc_id: str | None = None
    record: list[Source] = field(default_factory=list)
    siblings: int = 0            # other open delivery lines on the same order (then a PO number alone is not enough)


@dataclass
class Found:
    entity: Entity
    attr: str
    group: str
    topic: str
    claims: list[tuple[Source, Stmt]]
    fingerprint: str = ""


def _fmt_money(cur: str, v: Decimal) -> str:
    n = f"{v:,.0f}" if v == v.to_integral_value() else f"{v:,.2f}"
    return f"{cur} {n}".strip()


def _fmt_days(days: Decimal) -> str:
    weeks = days / 7
    return f"{weeks:.0f} weeks" if abs(weeks - round(weeks)) < Decimal("0.05") else f"{days:.0f} days"


def _label_tokens(label: str) -> frozenset:
    return frozenset(w for w in re.findall(r"[a-z]{3,}", label.lower()) if w not in _STOP)


# ---------------------------------------------------------------- reading statements out of text
def _clauses(page_text: str) -> list[str]:
    parts = re.split(r"[\n\r;]+|(?<=[A-Za-z0-9\)%])\.\s+(?=[A-Z])", page_text or "")
    return [p.strip(" \t-|*") for p in parts if p and p.strip(" \t-|*")]


def _price_excluded(clause: str, pos: int, raw: str) -> bool:
    """Is this amount something other than the price? Judged inside its own phrase (up to the next comma, 'and' or
    'total'), so 'Unit price USD 2,500 each, total price USD 400,000' keeps the total. 'net ... after discount' keeps."""
    start = 0
    for m in _PHRASE.finditer(clause):
        if m.end() <= pos:
            start = m.end()
        elif m.start() >= pos + len(raw):
            return bool(_bad_price_word(clause[start:m.start()]))
    return bool(_bad_price_word(clause[start:]))


def _bad_price_word(phrase: str) -> bool:
    m = _PRICE_NOT.search(phrase)
    if not m:
        return False
    return not (m.group(0).lower() == "discount" and re.search(r"\bnet\b|after\s+(?:the\s+)?discount", phrase, re.I))


def _window(clause: str, raw: str, start: int) -> tuple[str, int]:
    pos = clause.find(raw, start)
    pos = pos if pos >= 0 else start
    return clause[max(0, pos - 45): pos + len(raw) + 30], pos


def statements_in(text: str, today: date, *, whole_page: bool = True) -> list[Stmt]:
    """Every price, lead time, delivery date, quantity and spec value a text states, each with its sentence and page.
    Hedged wording ("approximately", "subject to", "no later than") is a wish or an estimate, not a statement: skipped."""
    out: list[Stmt] = []
    for page, body in pages(text).items():
        for clause in _clauses(body):
            if _HEDGE.search(clause) or len(clause) < 6:  # a wish or an estimate
                continue
            date_ok = not _DATE_NOT_CLAUSE.search(clause)
            quote = clip_quote(clause, QUOTE_LIMIT)
            cursor: dict[str, int] = {}
            for tok in claim_tokens.extract(clause, strict=False):
                start = cursor.get(tok.raw, 0)
                win, pos = _window(clause, tok.raw, start)
                cursor[tok.raw] = pos + len(tok.raw)
                before = clause[max(0, pos - 45):pos]
                if tok.kind == "money" and tok.value is not None and not _BOUND.search(clause) and _PRICE_CUE.search(clause) \
                        and not _price_excluded(clause, pos, tok.raw):
                    out.append(Stmt("price", tok.value, _fmt_money(tok.form, tok.value), currency=tok.form,
                                    quote=quote, page=page))
                elif tok.kind == "qty" and tok.form in ("day", "month") and tok.value is not None:
                    if _LEAD_CUE.search(clause) and not _BOUND.search(clause) and not _LEAD_NOT.search(before[-30:]):
                        days = tok.value * (_DAYS_PER_MONTH if tok.form == "month" else 1)
                        out.append(Stmt("lead_time", days, tok.raw.strip() if tok.form == "day" and "week" in tok.raw.lower()
                                        else _fmt_days(days), quote=quote, page=page))
                elif tok.kind == "qty" and tok.form in _SPEC_DIMS and tok.value is not None:
                    label = re.split(r"[.;:,()]", clause[:pos])[-1].strip()
                    label = " ".join(label.split()[-4:])
                    words = _label_tokens(label)
                    if words:
                        out.append(Stmt("spec", tok.value, tok.raw.strip(), dim=tok.form, tokens=words, quote=quote,
                                        page=page, label=label))
                elif tok.kind == "date" and tok.form == "full" and tok.keys:
                    if date_ok and _DATE_CUE.search(clause) and not _BOUND.search(clause) and not _DATE_NOT.search(before[-30:]):
                        try:
                            when = date.fromisoformat(tok.keys[0])
                        except ValueError:
                            continue
                        out.append(Stmt("delivery_date", when, when.isoformat(), quote=quote, page=page))
            for m in _EXTRA_UNIT.finditer(clause):  # compound units the claim tokenizer does not know
                label = " ".join(re.split(r"[.;:,()]", clause[:m.start()])[-1].split()[-4:])
                words = _label_tokens(label)
                if words:
                    out.append(Stmt("spec", Decimal(m[1].replace(",", "")), m[0].strip(), dim=m[2].lower().replace("\u00b3", "3"),
                                    tokens=words, quote=quote, page=page, label=label))
            for m in _QTY.finditer(clause):
                if not m[1] and not _QTY_CUE.search(clause):  # "2 sets of drawings", "24 units dispatched" are not the order
                    continue
                n = m[1] or m[2]
                out.append(Stmt("quantity", Decimal(n), f"{n} nos", quote=quote, page=page))
    return out


# ---------------------------------------------------------------- linking sources to a record
def _ident_regex(ident: str) -> re.Pattern | None:
    runs = re.findall(r"[A-Za-z]+|\d+", ident or "")
    if len(runs) < 2 and len(ident or "") < 5:
        return None
    return re.compile(r"(?<![A-Za-z0-9])" + r"[\s\-_/]*".join(re.escape(r) for r in runs) + r"(?![A-Za-z0-9])", re.I)


def _mentions(text: str, idents: list[str]) -> bool:
    return any((rx := _ident_regex(i)) and rx.search(text or "") for i in idents)


def _item_match(text: str, topic: str) -> bool:
    """The text names this delivery line (its codes and words), not another line of the same order."""
    words = [w for w in re.findall(r"[a-z0-9]+", (topic or "").lower()) if w not in _STOP and w not in ("and", "to")]
    low = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
    return bool(words) and sum(w in low for w in words) >= max(1, -(-len(words) * 3 // 5)) and \
        all(w in low for w in words if w.isdigit() or any(c.isdigit() for c in w))


def _topic_match(text: str, topic: str) -> bool:
    words = [w for w in re.findall(r"[a-z]{4,}", (topic or "").lower()) if w not in _STOP]
    if not words:
        return False
    low = (text or "").lower()
    need = max(1, -(-len(words) * 3 // 5))  # at least 60 percent of the words
    return sum(w in low for w in words) >= need


# ---------------------------------------------------------------- the records a step touches
def _record_source(kind: str, id_: str, label: str, stmts: list[Stmt]) -> Source:
    return Source("record", {"type": kind, "id": id_, "label": label, "source": "Project records"}, None, None, stmts)


def _quotation_entity(db: Session, q: Quotation) -> Entity:
    v = db.get(Vendor, q.vendor_id)
    label = f"{v.name if v else 'Vendor'} ({q.reference})"
    stmts = []
    if q.amount:
        stmts.append(Stmt("price", Decimal(str(q.amount)), _fmt_money(q.currency or "", Decimal(str(q.amount))),
                          currency=q.currency or ""))
    if q.lead_time_weeks:
        stmts.append(Stmt("lead_time", Decimal(q.lead_time_weeks) * 7, f"{q.lead_time_weeks} weeks"))
    return Entity("quotation", q.id, label, q.vendor_id, v.name if v else "", [q.reference], q.package,
                  q.document_id, [_record_source("quotation", q.id, f"Quotation record {q.reference}", stmts)])


def _bid_entity(row: dict) -> Entity:
    """A bid that exists only as a document: there is no record, its own document is the main source."""
    label = f"{row.get('vendor') or 'Vendor'} ({row.get('reference')})"
    return Entity("bid", row["id"], label, row.get("vendor_id"), row.get("vendor") or "", [row.get("reference") or ""],
                  row.get("package") or "", row.get("document_id"), [])


def _delivery_entity(db: Session, d: DeliveryRecord) -> Entity | None:
    po = db.get(PurchaseOrder, d.purchase_order_id)
    if po is None:
        return None
    v = db.get(Vendor, po.vendor_id)
    day = d.revised_date or d.planned_date
    label = f"{d.item} ({po.po_number})"
    rec = [_record_source("delivery", d.id, f"Delivery record {po.po_number} - {d.item}",
                          [Stmt("delivery_date", day, day.isoformat())])]
    m = _QTY.search(po.description or "")
    if m:
        n = m[1] or m[2]
        rec.append(_record_source("purchase_order", po.id, f"Purchase order {po.po_number}",
                                  [Stmt("quantity", Decimal(n), f"{n} nos")]))
    n_open = sum(1 for x in db.scalars(select(DeliveryRecord).where(DeliveryRecord.purchase_order_id == po.id))
                 if x.status != "delivered" and not x.actual_date)
    return Entity("delivery", d.id, label, po.vendor_id, v.name if v else "", [po.po_number], d.item, None, rec,
                  siblings=n_open - 1)


def entities_in(ctx: StepContext, result: SpecialistResult) -> list[Entity]:
    """The records this step reports on, compares, proposes a change to, or that the request names."""
    db, pid = ctx.db, ctx.project_id
    q_ids: dict[str, None] = {}
    d_ids: dict[str, None] = {}
    bids: dict[str, dict] = {}
    for e in result.evidence or []:
        if e.get("type") == "quotation":
            q_ids[e["id"]] = None
        elif e.get("type") == "delivery":
            d_ids[e["id"]] = None
    data = result.data or {}
    for row in data.get("comparison") or []:
        if row.get("uploaded_bid"):
            bids[row["id"]] = row
        elif row.get("id"):
            q_ids[row["id"]] = None
    for b in data.get("bids") or []:
        if b.get("quotation_id"):
            q_ids[b["quotation_id"]] = None
    if data.get("recommended_quotation_id"):
        q_ids[data["recommended_quotation_id"]] = None
    for u in data.get("record_updates") or []:
        if u.get("record_type") == "delivery" and u.get("record_id"):
            d_ids[u["record_id"]] = None
    for p in data.get("approval_requests") or []:
        pc = p.get("proposed_changes") or {}
        if pc.get("quotation_id"):
            q_ids[pc["quotation_id"]] = None
        for ch in pc.get("changes") or []:
            if ch.get("record_type") == "delivery" and ch.get("record_id"):
                d_ids[ch["record_id"]] = None
    # the records the request itself names (a quotation reference or a purchase order number)
    text = ctx.job.instruction or ""
    for q in db.scalars(select(Quotation).where(Quotation.project_id == pid)):
        if _mentions(text, [q.reference]):
            q_ids[q.id] = None
    for po in db.scalars(select(PurchaseOrder).where(PurchaseOrder.project_id == pid)):
        if _mentions(text, [po.po_number]):
            for d in db.scalars(select(DeliveryRecord).where(DeliveryRecord.purchase_order_id == po.id)):
                d_ids[d.id] = None
    out: list[Entity] = []
    for qid in q_ids:
        q = db.get(Quotation, qid)
        if q is not None and q.project_id == pid:
            out.append(_quotation_entity(db, q))
    for did in d_ids:
        d = db.get(DeliveryRecord, did)
        if d is not None and d.project_id == pid and d.status != "delivered" and not d.actual_date:
            if (ent := _delivery_entity(db, d)):
                out.append(ent)
    out += [_bid_entity(r) for r in bids.values()]
    return out


# ---------------------------------------------------------------- gathering every source for one record
def _is_vendors_own(m: EmailMessage, vendor: Vendor | None) -> bool:
    """An email is the vendor's statement only if it comes from the vendor's address (company domain, or the exact
    address on a free-mail service) and is not flagged suspicious. An impostor's mail is not a source, so it can neither
    state a value nor replace a real one (the mailbox triage reports it separately)."""
    from app.services import replies

    if vendor is None or not vendor.contact_email or not replies.same_sender(m.from_addr, vendor.contact_email):
        return False
    return not replies.suspicious_reasons(m, vendor, "inbound")


class Corpus:
    """The project's documents and inbound emails, loaded ONCE per step, with each text read for statements once."""

    def __init__(self, db: Session, project_id: str, today: date) -> None:
        self.today = today
        self.docs = list(db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == project_id)
                                    .order_by(ProjectDocument.uploaded_at, ProjectDocument.id)))
        since = today - timedelta(days=EMAIL_WINDOW_DAYS)
        vendors = {v.id: v for v in db.scalars(select(Vendor).where(Vendor.project_id == project_id))}
        self.emails = [m for m in db.scalars(select(EmailMessage).where(
            EmailMessage.project_id == project_id, EmailMessage.direction == "inbound")
            .order_by(EmailMessage.sent_at, EmailMessage.id))
            if m.sent_at.date() >= since and _is_vendors_own(m, vendors.get(m.vendor_id or ""))]
        self._stmts: dict[str, list[Stmt]] = {}

    def stmts(self, kind: str, row) -> list[Stmt]:  # noqa: ANN001
        key = f"{kind}:{row.id}"
        if key not in self._stmts:
            self._stmts[key] = statements_in(row.content_text if kind == "doc" else row.body, self.today)
        return self._stmts[key]


def sources_for(db: Session, project_id: str, ent: Entity, today: date, corpus: Corpus | None = None) -> list[Source]:
    corpus = corpus or Corpus(db, project_id, today)
    out = list(ent.record)
    for doc in corpus.docs:
        own = ent.own_doc_id == doc.id
        if not own and (doc.doc_type == "specification" or not _mentions(doc.content_text, ent.idents)):
            continue  # a specification states a requirement, not what a vendor offers
        stmts = corpus.stmts("doc", doc)
        if ent.siblings and not own:  # an order with several lines: keep only what is said about THIS line
            stmts = [x for x in stmts if _item_match(x.quote, ent.topic)]
        if stmts:
            out.append(Source("document", {"type": "document", "id": doc.id, "label": doc.filename,
                                           "source": "Project documents"}, doc.uploaded_at, None, stmts,
                              doc.content_text))
    for m in corpus.emails:
        text = f"{m.subject}\n{m.body}"
        about = _mentions(text, ent.idents) or (ent.vendor_id and m.vendor_id == ent.vendor_id
                                                 and _topic_match(text, ent.topic))
        if not about:
            continue
        stmts = corpus.stmts("email", m)
        if ent.siblings:
            stmts = [x for x in stmts if _item_match(x.quote, ent.topic)]
        if stmts:
            out.append(Source("email", {"type": "email", "id": m.id, "label": f"Email: {m.subject}",
                                        "source": "Vendor mailbox"}, m.sent_at, m.vendor_id, stmts, m.body, m.from_addr))
    return out


# ---------------------------------------------------------------- comparing
def _comparable(a: Stmt, b: Stmt) -> bool:
    if a.attr != b.attr:
        return False
    if a.attr == "price":
        return not (a.currency and b.currency and a.currency != b.currency)
    if a.attr == "spec":
        return a.dim == b.dim and bool(a.tokens & b.tokens)
    return True


def _equal(a: Stmt, b: Stmt) -> bool:
    if a.attr == "delivery_date" or a.attr == "quantity":
        return a.value == b.value
    if a.attr == "lead_time":
        return abs(a.value - b.value) < 5  # less than a working week apart is the same promise
    hi = max(abs(a.value), abs(b.value))
    return hi == 0 or abs(a.value - b.value) / hi < Decimal("0.005")


def _group_key(a: Stmt, b: Stmt) -> str:
    if a.attr == "spec":
        return a.dim + ":" + sorted(a.tokens & b.tokens)[0]
    return a.attr


def _replaces(new: Source, old: Source) -> bool:
    """`new` is a later email of the same vendor that says it changes things (revised, correction, now, delayed ...), or a
    later document that says it replaces another (Rev B, supersedes). A later email that merely differs does not replace
    the earlier one: that is a contradiction and stays one."""
    if new is old or new.kind != old.kind or new.kind == "record" or new.when is None or old.when is None \
            or new.when <= old.when:
        return False
    if new.kind == "email":
        return new.vendor_id == old.vendor_id and bool(_CHANGE.search(new.text))
    return bool(_REVISES.search(new.text))


def _replaced(old: Source, x: Stmt, srcs: list[Source]) -> bool:
    return any(_replaces(t, old) and any(_comparable(x, z) for z in t.stmts) for t in srcs)


def _plain_update(a: Source, b: Source, x: Stmt) -> bool:
    """A vendor EMAIL that gives a delivery date, set against the delivery RECORD that holds the old one, is the normal
    flow of a delivery changing: the update goes to a person as a proposed record change with old and new side by side
    (triage, chase replies). It is not a disagreement. Two emails, or a document and the record, still are."""
    if x.attr != "delivery_date":
        return False
    kinds = {a.kind, b.kind}
    return kinds == {"record", "email"}


def detect(db: Session, project_id: str, ent: Entity, today: date, corpus: Corpus | None = None) -> list[Found]:
    """Every disagreement between two sources about this record (one Found per kind of value)."""
    srcs = sources_for(db, project_id, ent, today, corpus)
    groups: dict[tuple, dict] = {}
    for i, a in enumerate(srcs):
        for b in srcs[i + 1:]:
            pairs = [(x, y) for x in a.stmts for y in b.stmts if _comparable(x, y)]
            if not pairs or any(_equal(x, y) for x, y in pairs):
                continue
            # a statement that a later, explicit revision has replaced is history, not a disagreement
            pairs = [(x, y) for x, y in pairs if not _replaced(a, x, srcs) and not _replaced(b, y, srcs)
                     and not _plain_update(a, b, x)]
            if not pairs:
                continue
            x, y = pairs[0]
            key = (x.attr, _group_key(x, y))
            g = groups.setdefault(key, {"claims": {}, "attr": x.attr, "group": key[1],
                                        "topic": x.label or y.label})
            g["topic"] = g["topic"] or x.label or y.label
            for s, st in ((a, x), (b, y)):
                g["claims"].setdefault((s.ref["id"], st.shown), (s, st))
    found = []
    for (attr, group), g in groups.items():
        claims = list(g["claims"].values())
        # the replaced earlier statements stay on the record as history, so the person sees how the value moved
        for s, st in list(claims):
            for o in srcs:
                if _replaces(s, o):
                    for z in o.stmts:
                        if _comparable(st, z) and not _equal(st, z):
                            g["claims"].setdefault((o.ref["id"], z.shown), (o, z))
        claims = list(g["claims"].values())
        fp = f"{ent.kind}:{ent.id}|{attr}|{group}|" + "|".join(sorted(f"{s.ref['id']}={st.shown}" for s, st in claims))
        found.append(Found(ent, attr, group, g["topic"], claims, fp))
    return found


# ---------------------------------------------------------------- saying it
_TOPIC = {"price": "Price", "lead_time": "Lead time", "delivery_date": "Delivery date", "quantity": "Quantity"}


def _topic(f: Found) -> str:
    return f"Specification ({f.topic})" if f.attr == "spec" else _TOPIC[f.attr]


def _source_ref(db: Session, s: Source, st: Stmt) -> dict | None:
    """The citation for one side. A document or email quote is re-found in its source first; a quote that cannot be
    found is left out, never invented."""
    if s.kind == "record":
        return dict(s.ref)
    if s.kind == "document":
        doc = db.get(ProjectDocument, s.ref["id"])
        return doc_evidence(doc, st.quote, s.ref["label"], st.page) if doc else None
    quote = st.quote
    if quote and normalise(quote) in normalise(s.text):
        return evidence_ref("email", s.ref["id"], s.ref["label"], s.ref["source"], quote=quote)
    return evidence_ref("email", s.ref["id"], s.ref["label"], s.ref["source"])


def _claim_row(db: Session, s: Source, st: Stmt, replaced: bool = False) -> dict:
    ref = _source_ref(db, s, st) or {"type": s.ref["type"], "id": s.ref["id"], "label": s.ref["label"]}
    when = f" on {s.when.date().isoformat()}" if s.when else ""
    if replaced:
        when += " (replaced by a later revision)"
    basis = [f"\"{st.quote}\"" + (f" (p.{st.page})" if st.page and s.kind == "document" else "")] if st.quote else \
        [f"{s.ref['label']}: the recorded {st.attr.replace('_', ' ')}"]
    return {"specialist": f"{s.kind}:{s.ref['id']}", "name": s.ref["label"] + when, "says": st.shown, "basis": basis,
            "source": ref, "value": st.shown, "attr": st.attr}


def _sentence(f: Found, rows: list[dict]) -> str:
    sides = "; ".join(f"{r['name']} says {r['says']}" + (f" ({r['basis'][0]})" if r["basis"] and r["basis"][0].startswith('"')
                                                        else "") for r in rows)
    return (f"{_topic(f)} for {f.entity.label}: the sources disagree. {sides}. Amber has not relied on either value: "
            "please confirm with the vendor which is right.")


def _outcome(f: Found, rows: list[dict]) -> str:
    vals = " and ".join(dict.fromkeys(r["says"] for r in rows))
    return (f"A person must decide which {_topic(f).lower()} is right ({vals}). Nothing is ordered, sent or changed "
            "on either value until you do.")


def _record(ctx: StepContext, f: Found) -> SpecialistConflict:
    rows = [_claim_row(ctx.db, s, st, replaced=any(_replaces(t, s) for t, _ in f.claims)) for s, st in f.claims]
    c = SpecialistConflict(
        job_id=ctx.job.id, step_id=ctx.step.id, topic=_topic(f), subject=f.entity.label, claims=rows,
        tie_break={"method": "Amber compared every source that states this value: the record, each document that "
                             "names it and each vendor email about it.",
                   "finding": "The sources give different values, and nothing in them says which one replaces "
                              "the other.",
                   "sides_with": None, "quote": None, "page": None, "fingerprint": f.fingerprint, "kind": "sources"},
        resolution="escalated", outcome=_outcome(f, rows))
    ctx.db.add(c)
    ctx.db.flush()
    add_event(ctx.db, ctx.job.id, "sources_disagreed", f"Sources disagree: {_sentence(f, rows)}", ctx.step.id,
              {"conflict_id": c.id})
    return c


# ---------------------------------------------------------------- the step hook
def _fresh(ctx: StepContext) -> set:
    return ctx.db.info.setdefault("crosscheck_new", {}).setdefault(ctx.step.id, set())


def _ids_in(node) -> set[str]:  # noqa: ANN001
    out: set[str] = set()
    if isinstance(node, dict):
        for v in node.values():
            out |= _ids_in(v)
    elif isinstance(node, (list, tuple)):
        for v in node:
            out |= _ids_in(v)
    elif isinstance(node, str):
        out.add(node)
    return out


def _touches(proposal: dict, ent: Entity) -> bool:
    texts = _ids_in({k: proposal.get(k) for k in ("proposed_changes", "target", "title", "idempotency_key")})
    if ent.id in texts:
        return True
    blob = " ".join(texts)
    return _mentions(blob, ent.idents)


def _honoured(ctx: StepContext) -> set[str]:
    """Disagreements a person already looked at in ANOTHER job of this project and chose to go on with: the same
    sources with the same values are not raised again. A changed value is a different fingerprint and is raised."""
    from app.models import ClarificationRequest, Job, JobStep

    out: set[str] = set()
    qs = ctx.db.scalars(select(ClarificationRequest).join(Job, Job.id == ClarificationRequest.job_id).where(
        Job.project_id == ctx.project_id, Job.id != ctx.job.id, ClarificationRequest.status == "answered",
        ClarificationRequest.proceed.is_(True)))
    for q in qs:
        step = ctx.db.get(JobStep, q.step_id)
        for sc in (((step.result_data or {}).get("data") or {}).get("source_conflicts") or []) if step else []:
            row = ctx.db.get(SpecialistConflict, sc.get("conflict_id"))
            if row is not None and (row.tie_break or {}).get("fingerprint"):
                out.add(row.tie_break["fingerprint"])
    return out


def apply(ctx: StepContext, skill: str, result: SpecialistResult) -> list[dict]:
    """Cross-check the records this step relies on and put every disagreement in front of a person.
    Mutates `result` (conflicts, evidence, flags, approvals, data); returns the disagreements found."""
    if skill == "final_report":
        return []
    db = ctx.db
    today = _today(ctx)
    try:
        ents = entities_in(ctx, result)
        corpus = Corpus(db, ctx.project_id, today)  # one read of the mailbox and documents for every record
        found: list[Found] = []
        for e in ents:
            found += detect(db, ctx.project_id, e, today, corpus)
        honoured = _honoured(ctx)
        found = [f for f in found if f.fingerprint not in honoured]
    except Exception as exc:  # noqa: BLE001 - the cross-check must never break a step, but it must say it did not run
        result.missing_information = [*result.missing_information,
                                      f"Amber could not cross-check the sources for this step ({type(exc).__name__})."]
        return []
    if not found:
        return []
    old = {c.tie_break.get("fingerprint"): c for c in db.scalars(
        select(SpecialistConflict).where(SpecialistConflict.job_id == ctx.job.id)) if c.tie_break}
    fresh = _fresh(ctx)
    summary, new_count, seen_evidence = [], 0, {(e.get("type"), e.get("id"), e.get("page"), e.get("quote"))
                                                for e in result.evidence}
    for f in found:
        row = old.get(f.fingerprint)
        is_new = row is None or f.fingerprint in fresh
        if row is None:
            row = _record(ctx, f)
            fresh.add(f.fingerprint)
        rows = row.claims
        text = _sentence(f, rows)
        if is_new:
            new_count += 1
            result.conflicts = [*result.conflicts, text]
            for r in rows:
                ev = r.get("source") or {}
                key = (ev.get("type"), ev.get("id"), ev.get("page"), ev.get("quote"))
                if ev and key not in seen_evidence:
                    seen_evidence.add(key)
                    result.evidence = [*result.evidence, ev]
        summary.append({"conflict_id": row.id, "topic": row.topic, "subject": row.subject, "new": is_new,
                        "values": [r["says"] for r in rows], "sources": [r["source"].get("id") for r in rows if r.get("source")],
                        "text": text, "entity": f.entity.id})
    data = result.data
    data["source_conflicts"] = summary
    data["source_conflicts_new"] = new_count
    data["needs_human"] = True
    warnings = {s["entity"]: [] for s in summary}
    for s in summary:
        warnings[s["entity"]].append(s["text"])
    flags = data.get("flags")
    if isinstance(flags, list):
        for s in summary:
            if s["text"] not in flags:
                flags.append(s["text"])
    gated = False
    for p in data.get("approval_requests") or []:
        for e in ents:
            if warnings.get(e.id) and _touches(p, e):
                gated = True
                lines = "\n- ".join(warnings[e.id])
                p["description"] = f"{p.get('description', '')}\n\nSources disagree (a person must decide which is right):\n- {lines}"
                pc = p.setdefault("proposed_changes", {})
                pc["warnings"] = [*pc.get("warnings", []), *[w for w in warnings[e.id] if w not in pc.get("warnings", [])]]
                if isinstance(pc.get("summary"), list):
                    pc["summary"] = [*pc["summary"], *[f"Warning: {w}" for w in warnings[e.id]]]
    data["source_conflicts_gated"] = gated
    if new_count and isinstance(data.get("question"), str) and data["question"].strip():
        # a specialist that asks its own question must still name the disagreement
        data["question"] += " Also, sources disagree: " + " ".join(s["text"] for s in summary if s["new"])
    if new_count and not gated:
        result.recommendations = [*result.recommendations, "Ask the vendor which of the disagreeing values is right "
                                  "before anything is ordered or changed."]
    return summary


def _today(ctx: StepContext) -> date:
    from app import clock

    return clock.today(ctx.db)

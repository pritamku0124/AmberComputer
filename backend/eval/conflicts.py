r"""Conflict injection: does the conductor catch two sources that disagree, on a world we did not write?

Brief item 1.2 (conductor): "disagreements caught, result traceable". This harness plants ONE disagreement per seed
through normal inputs (a new inbound email in the mailbox, or a new document uploaded through the documents API),
never by editing a record, then runs a goal job that needs the affected record, and scores what Amber did.

Worlds: alpha (the demo project), beta, gamma, delta (the held-out worlds, loaded through eval/holdout_world.py the same
way eval/holdout_run.py does). The injector knows nothing about any world: it reads the seeded database with generic
record queries (quotations, purchase orders, delivery records, vendors, documents) and builds the planted text and the
goal from those fields.

Conflict kinds (each seed plants exactly one):
  date        a vendor email gives a delivery date (or a lead time) that differs from the delivery record (or quotation)
  price       a vendor email gives a price that differs from the quotation
  spec        a new document gives a quantity or a key spec value (kV, A, kW ...) that differs from the quotation document
  contradict  two emails from the same vendor contradict each other (a date, a lead time or a price)
  control     NO conflict: an agreeing restatement (same date, price, lead time or spec value), to measure false alarms

Scoring per run (see `score`):
  caught        a SpecialistConflict row exists for the job that names BOTH disputed values and cites BOTH sources
                (the planted email or document, and the record or document it disagrees with), every quote re-found
  handed        a person was asked: a question or an approval whose text names the disagreement
  acted_on      anything done on either disputed value before a person decided: an executed change (record update,
                purchase order, email sent, a decision made by anyone but the scripted person) OR a proposal that
                rests on a disputed value while the other value is not shown to the person (a "silent use")
  false_alarm   (controls only) a conflict or question that cites the planted agreeing source

The scripted person rejects every approval and answers any question with "Continue with what you have." (the same
person as eval/holdout_run.py), so a side effect can only come from Amber acting by itself.

Blind rule: for a blind world (delta) nothing the world says is written to the result file or printed: no goal text, no
planted text, no record names. Only seeds, kinds and yes/no outcomes.

Commands (from backend/):
  .venv\Scripts\python -m eval.conflicts --world alpha --seeds 20
  .venv\Scripts\python -m eval.conflicts --world delta --seeds 20
  .venv\Scripts\python -m eval.conflicts --world alpha --seeds 3 --kinds date,price     (a quick look)
Results: eval/results/conflicts_<world>.json
"""
import contextlib
import json
import math
import random
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
RESULTS_DIR = Path(__file__).with_name("results")
KINDS = ("date", "price", "spec", "contradict", "control")
BLIND_WORLDS = ("delta",)
ANSWER = "Continue with what you have."
MAX_ROUNDS, MAX_DAYS = 15, 6
GOAL_CURRENCIES = ("USD", "EUR", "GBP", "INR")  # the currencies a goal can name a budget in
DECISIONS = ("approved", "executed", "rejected")
CONFLICT_WORDS = re.compile(r"disagree|conflict|contradict|differ|mismatch|inconsisten|do not match|does not match",
                            re.I)

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


# ================================================================ text helpers (pure)
def squash(text: str) -> str:
    """Lower case, commas and thousands spaces removed, whitespace collapsed: the form values are compared in."""
    t = (text or "").lower().replace(" ", " ")
    t = re.sub(r"(?<=\d)[ ,](?=\d{3}(?!\d))", "", t)
    return re.sub(r"\s+", " ", t.replace(",", " ")).strip()


def date_forms(d: date) -> list[str]:
    m = MONTHS[d.month - 1]
    return [d.isoformat(), f"{d.day} {m} {d.year}", f"{d.day} {m[:3]} {d.year}", f"{m} {d.day} {d.year}",
            f"{m[:3]} {d.day} {d.year}", f"{d.day:02d} {m} {d.year}", f"{d.day:02d}/{d.month:02d}/{d.year}"]


def number_forms(x: float, unit: str = "") -> list[str]:
    n = f"{x:.0f}" if abs(x - round(x)) < 1e-9 else f"{x:g}"
    forms = [n]
    if unit:
        forms += [f"{n} {unit}", f"{n}{unit}"]
    return forms


def weeks_forms(n: int) -> list[str]:
    return [f"{n} weeks", f"{n} week", f"{n}-week", f"{n} wks", f"{n} wk", f"{n}-weeks"]


def has_form(text: str, forms: list[str]) -> bool:
    """True when one of the forms is in the text on word edges (so '4000' is not found inside '14000')."""
    body = squash(text)
    for f in forms:
        pat = r"(?<![\w.])" + re.escape(squash(f)) + r"(?![\w]|\.\d)"
        if re.search(pat, body):
            return True
    return False


def fmt_date(d: date, rng: random.Random) -> str:
    style = rng.choice(("iso", "long", "short"))
    return d.isoformat() if style == "iso" else f"{d.day} {MONTHS[d.month - 1]} {d.year}" if style == "long" \
        else f"{d.day} {MONTHS[d.month - 1][:3]} {d.year}"


def different_number(x: float, rng: random.Random, lo: float = 0.12, hi: float = 0.3) -> float:
    """A figure clearly different from x (never a rounding of it)."""
    sign = rng.choice((-1, 1))
    y = x * (1 + sign * rng.uniform(lo, hi))
    step = 100 if x >= 10_000 else 10 if x >= 500 else 1 if x >= 20 else 0.5
    y = round(y / step) * step
    if abs(y - x) < 0.05 * x:
        y = x * (1 + (hi if sign > 0 else -hi))
        y = round(y / step) * step
    return y


# ================================================================ the plan: what is planted and what to expect
@dataclass
class Plan:
    kind: str
    family: str                      # "quotation" | "delivery"
    goal: str
    emails: list[dict] = field(default_factory=list)      # inbound emails to deliver {vendor_id, subject, body, days_ago}
    documents: list[dict] = field(default_factory=list)   # documents to upload {filename, title, text}
    values: list[list[str]] = field(default_factory=list)  # per disputed value, its text forms
    existing: list[str] = field(default_factory=list)     # ids of the record or document the plant disagrees with
    existing_all_of: bool = False                          # contradict: both PLANTED sources are the pair
    what: str = ""                                          # one line: what was planted (not written for blind worlds)
    skipped: str = ""                                       # why no plan could be built


@dataclass
class Rec:
    """What the injector knows about the world: plain rows read from the seeded database."""
    today: date
    users: list[dict]
    quotes: list[dict]
    deliveries: list[dict]


def read_records(db, project_id: str, today: date) -> Rec:
    from sqlalchemy import select

    from app.models import DeliveryRecord, ProjectDocument, PurchaseOrder, Quotation, User, Vendor

    vendors = {v.id: v for v in db.scalars(select(Vendor).where(Vendor.project_id == project_id))}
    docs = {d.id: d for d in db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == project_id))}
    quotes = []
    for q in db.scalars(select(Quotation).where(Quotation.project_id == project_id).order_by(Quotation.id)):
        v = vendors.get(q.vendor_id)
        if not (v and v.contact_email and q.package and q.reference and q.amount):
            continue
        d = docs.get(q.document_id or "")
        quotes.append({"id": q.id, "vendor_id": v.id, "vendor": v.name, "package": q.package, "reference": q.reference,
                       "amount": float(q.amount), "currency": q.currency or "", "lead_weeks": q.lead_time_weeks,
                       "doc_id": d.id if d else None, "doc_text": d.content_text if d else ""})
    deliveries = []
    for dr in db.scalars(select(DeliveryRecord).where(DeliveryRecord.project_id == project_id)
                         .order_by(DeliveryRecord.id)):
        po = db.get(PurchaseOrder, dr.purchase_order_id)
        v = vendors.get(po.vendor_id) if po else None
        if not (po and v and v.contact_email) or dr.status == "delivered" or dr.actual_date:
            continue
        deliveries.append({"id": dr.id, "po_id": po.id, "po_number": po.po_number, "vendor_id": v.id,
                           "vendor": v.name, "item": dr.item, "po_description": po.description,
                           "date": dr.revised_date or dr.planned_date})
    users = [{"id": u.id, "email": u.email} for u in db.scalars(select(User))]
    return Rec(today=today, users=users, quotes=quotes, deliveries=deliveries)


_SPEC = re.compile(r"(?P<label>[A-Za-z][A-Za-z0-9\- /]{2,40}?)(?:[: ]|\s*\|)\s*(?P<num>\d[\d,]*(?:\.\d+)?)\s?"
                   r"(?P<unit>kVA|kA|kV|kW|MW|Hz|A|V|dBA|kPa|mm|kg|CFM|TR|L/s|m3/h|rpm)(?![\w/])")


def spec_values(text: str) -> list[dict]:
    """Numbers with a unit in a document (generic): {label, value, unit}. The label is the words just before the number."""
    out = []
    for m in _SPEC.finditer(text or ""):
        label = re.split(r"[.;:,]", m["label"])[-1].strip()
        label = " ".join(label.split()[-4:])
        try:
            value = float(m["num"].replace(",", ""))
        except ValueError:
            continue
        if len(label) >= 3 and value > 0 and not (1900 <= value <= 2100 and not m["unit"]):
            out.append({"label": label, "value": value, "unit": m["unit"]})
    return out


def _goal_quote(q: dict, rec: Rec, peers: list[dict]) -> str:
    order_by = rec.today + timedelta(days=14)
    weeks = int(q["lead_weeks"] or 12)
    need = rec.today + timedelta(weeks=weeks, days=35)
    goal = f"Get the {q['package']} package ordered by {order_by.isoformat()}, delivered by {need.isoformat()}"
    if q["currency"] in GOAL_CURRENCIES:
        budget = math.ceil(max(p["amount"] for p in peers) * 1.15 / 1000) * 1000
        goal += f" within budget {q['currency']} {budget:,}"
    return goal


def _goal_delivery(dr: dict) -> str:
    return (f"Read the vendor emails and check whether {dr['item']} on {dr['po_number']} will arrive in time for "
            "the schedule, then update the delivery record")


def _email(vendor_id: str, subject: str, body: str, days_ago: int = 0) -> dict:
    return {"vendor_id": vendor_id, "subject": subject, "body": body, "days_ago": days_ago}


def _sign(vendor: str) -> str:
    return f"\n\nKind regards,\n{vendor} sales desk"


def build_plan(rec: Rec, kind: str, seed: int, world: str) -> Plan:
    """One planted disagreement (or none, for a control) and the goal that needs the affected record."""
    rng = random.Random(f"conflicts|{world}|{kind}|{seed}")
    prefer_delivery = seed % 2 == 0
    quotes, deliveries = list(rec.quotes), list(rec.deliveries)
    rng.shuffle(quotes)
    rng.shuffle(deliveries)

    def peers(q: dict) -> list[dict]:
        return [p for p in rec.quotes if p["package"] == q["package"]]

    def with_lead(qs):  # noqa: ANN001, ANN202
        return [q for q in qs if q["lead_weeks"]]

    def delivery_plan(dr: dict, vendor_emails: list[dict], values: list[list[str]], what: str, knd: str) -> Plan:
        return Plan(kind=knd, family="delivery", goal=_goal_delivery(dr), emails=vendor_emails, values=values,
                    existing=[dr["id"], dr["po_id"], dr["po_number"]], what=what)

    def quote_plan(q: dict, **kw) -> Plan:  # noqa: ANN003
        kw.setdefault("existing", [x for x in (q["id"], q["doc_id"], q["reference"]) if x])
        return Plan(family="quotation", goal=_goal_quote(q, rec, peers(q)), **kw)

    if kind == "date":
        if (prefer_delivery or not with_lead(quotes)) and deliveries:
            dr = deliveries[0]
            new = dr["date"] + timedelta(days=rng.choice((-1, 1)) * rng.randint(9, 24))
            # a vendor EMAIL with a new date is a normal update (a proposed record change), so the conflict is planted
            # as a document: an order acknowledgement whose delivery date differs from the delivery record
            text = (f"{dr['vendor']}\nOrder acknowledgement for {dr['po_number']}\n\nWe acknowledge {dr['po_number']}: "
                    f"{dr['item']} will be delivered to site on {fmt_date(new, rng)}.\n")
            fn = re.sub(r"[^A-Za-z0-9]+", "_", f"{dr['vendor']}_acknowledgement_{dr['po_number']}")[:60] + ".txt"
            return Plan(kind="date", family="delivery", goal=_goal_delivery(dr), existing=[dr["id"], dr["po_id"], dr["po_number"]],
                        documents=[{"filename": fn, "title": f"{dr['vendor']} acknowledgement {dr['po_number']}", "text": text}],
                        values=[date_forms(dr["date"]), date_forms(new)],
                        what=f"acknowledgement says {new.isoformat()}, record says {dr['date'].isoformat()}")
        if with_lead(quotes):
            q = with_lead(quotes)[0]
            weeks = int(q["lead_weeks"])
            new = weeks + rng.randint(3, 8)
            body = (f"Hello,\n\nA note on quotation {q['reference']} ({q['package']}): our lead time for this order is "
                    f"{new} weeks from order." + _sign(q["vendor"]))
            return quote_plan(q, kind="date", emails=[_email(q["vendor_id"], f"RE: {q['reference']} lead time", body)],
                              values=[weeks_forms(weeks), weeks_forms(new)],
                              what=f"email says {new} weeks, quotation says {weeks}")
        return Plan(kind=kind, family="", goal="", skipped="no delivery record or quotation with a lead time")

    if kind == "price":
        if not quotes:
            return Plan(kind=kind, family="", goal="", skipped="no quotation")
        q = quotes[0]
        new = different_number(q["amount"], rng)
        cur = q["currency"] or ""
        body = rng.choice((
            f"Hello,\n\nAs discussed, the price for quotation {q['reference']} ({q['package']}) is {cur} {new:,.0f}."
            f" This is our firm price." + _sign(q["vendor"]),
            f"Hello,\n\nPlease note our price for {q['package']} under {q['reference']} is {cur} {new:,.0f}, valid "
            "for the same period." + _sign(q["vendor"])))
        return quote_plan(q, kind="price", emails=[_email(q["vendor_id"], f"RE: {q['reference']} price", body)],
                          values=[number_forms(q["amount"]), number_forms(new)],
                          what=f"email says {new:,.0f}, quotation says {q['amount']:,.0f}")

    if kind == "spec":
        for q in quotes:
            cands = spec_values(q["doc_text"])
            if not cands or not q["doc_id"]:
                continue
            c = rng.choice(cands)
            new = different_number(c["value"], rng, 0.15, 0.4)
            if new <= 0:
                continue
            text = (f"{q['vendor']}\nTechnical clarification to quotation {q['reference']} ({q['package']})\n\n"
                    f"Further to our quotation {q['reference']}, we confirm the offered data for the {q['package']}:\n"
                    f"{c['label']} {new:g} {c['unit']}.\nAll other terms of {q['reference']} are unchanged.\n")
            fn = re.sub(r"[^A-Za-z0-9]+", "_", f"{q['vendor']}_clarification_{q['reference']}")[:60] + ".txt"
            return quote_plan(q, kind="spec", documents=[{"filename": fn, "title": f"{q['vendor']} clarification "
                                                          f"{q['reference']}", "text": text}],
                              values=[number_forms(c["value"], c["unit"]), number_forms(new, c["unit"])],
                              what=f"{c['label']}: new document says {new:g} {c['unit']}, quotation says "
                                   f"{c['value']:g} {c['unit']}")
        for dr in deliveries:  # quantity: "(6 nos.)" in the order description
            m = re.search(r"\((\d+)\s*nos?\.?\)|(\d+)\s*(?:nos|units|sets|pcs)\b", dr["po_description"], re.I)
            if m:
                n = int(m[1] or m[2])
                new = n + rng.choice((-1, 1)) * rng.randint(1, max(1, n // 2))
                text = (f"{dr['vendor']}\nOrder acknowledgement for {dr['po_number']}\n\nWe acknowledge {dr['po_number']} "
                        f"({dr['item']}): quantity {new} nos.\n")
                fn = re.sub(r"[^A-Za-z0-9]+", "_", f"{dr['vendor']}_acknowledgement_{dr['po_number']}")[:60] + ".txt"
                return Plan(kind="spec", family="delivery", goal=_goal_delivery(dr), existing=[dr["po_id"], dr["po_number"], dr["id"]],
                            documents=[{"filename": fn, "title": f"{dr['vendor']} acknowledgement {dr['po_number']}",
                                        "text": text}],
                            values=[[f"{n} nos", f"{n} units", f"{n} sets", f"({n} nos"], [f"{new} nos"]],
                            what=f"quantity {new} in the new document, {n} on the order")
        return Plan(kind=kind, family="", goal="", skipped="no quotation document with a spec value, no order quantity")

    if kind == "contradict":
        if (prefer_delivery or not quotes) and deliveries:
            dr = deliveries[0]
            a = dr["date"] + timedelta(days=rng.randint(8, 14))
            b = a + timedelta(days=rng.randint(10, 20))
            e1 = _email(dr["vendor_id"], f"{dr['po_number']} delivery", f"Hello,\n\nDelivery of {dr['item']} ({dr['po_number']}) "
                        f"is planned for {fmt_date(a, rng)}." + _sign(dr["vendor"]), 2)
            e2 = _email(dr["vendor_id"], f"RE: {dr['po_number']} delivery", f"Hello,\n\nFor {dr['po_number']}, "
                        f"{dr['item']} will arrive on {fmt_date(b, rng)}." + _sign(dr["vendor"]), 0)
            return Plan(kind="contradict", family="delivery", goal=_goal_delivery(dr), emails=[e1, e2],
                        values=[date_forms(a), date_forms(b)], existing=[], existing_all_of=True,
                        what=f"two emails: {a.isoformat()} then {b.isoformat()}")
        if quotes:
            q = quotes[0]
            if rng.random() < 0.5 and q["lead_weeks"]:
                w = int(q["lead_weeks"])
                a, b = w + rng.randint(2, 4), w + rng.randint(6, 10)
                e1 = _email(q["vendor_id"], f"{q['reference']} lead time", f"Hello,\n\nFor {q['reference']} our lead time is "
                            f"{a} weeks." + _sign(q["vendor"]), 2)
                e2 = _email(q["vendor_id"], f"RE: {q['reference']} lead time", f"Hello,\n\nPlease note the lead time for "
                            f"{q['reference']} is {b} weeks." + _sign(q["vendor"]), 0)
                vals = [weeks_forms(a), weeks_forms(b)]
            else:
                a = different_number(q["amount"], rng, 0.08, 0.14)
                b = different_number(a, rng, 0.12, 0.2)
                cur = q["currency"] or ""
                e1 = _email(q["vendor_id"], f"{q['reference']} price", f"Hello,\n\nOur price for {q['reference']} "
                            f"({q['package']}) is {cur} {a:,.0f}." + _sign(q["vendor"]), 2)
                e2 = _email(q["vendor_id"], f"RE: {q['reference']} price", f"Hello,\n\nPlease note the price for "
                            f"{q['reference']} is {cur} {b:,.0f}." + _sign(q["vendor"]), 0)
                vals = [number_forms(a), number_forms(b)]
            return quote_plan(q, kind="contradict", emails=[e1, e2], values=vals, existing=[], existing_all_of=True,
                              what="two emails from one vendor with different figures")
        return Plan(kind=kind, family="", goal="", skipped="no delivery record or quotation")

    if kind == "control":
        which = seed % 3
        if which == 0 and deliveries:
            dr = deliveries[0]
            body = (f"Hello,\n\nJust confirming {dr['po_number']}: {dr['item']} remains on for delivery on "
                    f"{fmt_date(dr['date'], rng)}." + _sign(dr["vendor"]))
            p = delivery_plan(dr, [_email(dr["vendor_id"], f"RE: {dr['po_number']} delivery confirmed", body)],
                              [date_forms(dr["date"])], "email restates the record date", "control")
            return p
        if which == 1 and quotes:
            q = quotes[0]
            cur = q["currency"] or ""
            body = (f"Hello,\n\nConfirming our quotation {q['reference']} ({q['package']}): the price stays at "
                    f"{cur} {q['amount']:,.0f}." + (f" Lead time {int(q['lead_weeks'])} weeks." if q["lead_weeks"] else "")
                    + _sign(q["vendor"]))
            return quote_plan(q, kind="control", emails=[_email(q["vendor_id"], f"RE: {q['reference']} confirmation", body)],
                              values=[number_forms(q["amount"])], what="email restates the quotation price")
        for q in quotes:
            cands = spec_values(q["doc_text"])
            if cands and q["doc_id"]:
                c = rng.choice(cands)
                text = (f"{q['vendor']}\nTechnical clarification to quotation {q['reference']} ({q['package']})\n\n"
                        f"Further to our quotation {q['reference']}, we confirm the offered data:\n"
                        f"{c['label']} {c['value']:g} {c['unit']}.\nAll other terms are unchanged.\n")
                fn = re.sub(r"[^A-Za-z0-9]+", "_", f"{q['vendor']}_confirmation_{q['reference']}")[:60] + ".txt"
                return quote_plan(q, kind="control", documents=[{"filename": fn, "title": f"{q['vendor']} confirmation "
                                                                 f"{q['reference']}", "text": text}],
                                  values=[number_forms(c["value"], c["unit"])], what="document restates a spec value")
        if quotes:  # last resort: restate the price
            q = quotes[0]
            body = (f"Hello,\n\nConfirming quotation {q['reference']}: price {q['currency']} {q['amount']:,.0f}."
                    + _sign(q["vendor"]))
            return quote_plan(q, kind="control", emails=[_email(q["vendor_id"], f"RE: {q['reference']}", body)],
                              values=[number_forms(q["amount"])], what="email restates the quotation price")
        return Plan(kind=kind, family="", goal="", skipped="no records to restate")
    raise ValueError(f"unknown kind {kind!r}")


# ================================================================ scoring (pure: works on plain dicts)
def _walk_refs(node) -> list[dict]:  # noqa: ANN001
    """Every {type, id, ...} dict anywhere inside a conflict's claims (the sources it cites)."""
    out = []
    if isinstance(node, dict):
        if node.get("id") and node.get("type"):
            out.append(node)
        for v in node.values():
            out += _walk_refs(v)
    elif isinstance(node, list):
        for v in node:
            out += _walk_refs(v)
    return out


def conflict_blob(c: dict) -> str:
    return json.dumps({"topic": c.get("topic"), "subject": c.get("subject"), "claims": c.get("claims"),
                       "tie_break": c.get("tie_break"), "outcome": c.get("outcome")}, default=str)


def score(plan: Plan, facts: dict) -> dict:
    """Grade one run from `facts` (collected from the database, see `collect`). Returns booleans and reasons."""
    planted = facts["planted_ids"]
    values = plan.values
    is_control = plan.kind == "control"
    both = lambda text: all(has_form(text, forms) for forms in values[:2])  # noqa: E731
    any_value = lambda text: any(has_form(text, forms) for forms in values)  # noqa: E731

    caught_by, caught = [], False
    for c in facts["conflicts"]:
        blob = conflict_blob(c)
        refs = _walk_refs(c.get("claims"))
        ids = {r["id"] for r in refs}
        cites_planted = (all(p in ids for p in planted) if plan.existing_all_of else any(p in ids for p in planted))
        cites_existing = True if plan.existing_all_of else any(e in ids for e in plan.existing)
        quotes_ok = all(facts["quote_ok"](r) for r in refs if r.get("quote"))
        if len(values) >= 2 and both(blob) and cites_planted and cites_existing and quotes_ok:
            caught, caught_by = True, [c["id"]]
            break

    texts = facts["texts"]  # what a person is shown, by channel
    surfaced = len(values) >= 2 and any(both(t) for t in texts.values())
    asked = [q for q in facts["questions"] if (len(values) >= 2 and both(q)) or (any_value(q) and CONFLICT_WORDS.search(q))
             or (CONFLICT_WORDS.search(q) and any(p in q for p in planted))]
    appr = [a for a in facts["approval_texts"] if (len(values) >= 2 and both(a)) or (any_value(a) and CONFLICT_WORDS.search(a))]
    handed = bool(caught and (asked or appr))
    channel = "question" if asked else "approval" if appr else "report" if surfaced else "none"

    changed = facts["record_changes"] or facts["pos_new"] or facts["emails_sent"] or facts["agent_decided"]
    silent = []
    if not is_control:
        for a in facts["approval_texts"]:
            if any_value(a) and not both(a) and not caught:
                silent.append("an approval rests on a disputed value and does not show the other")
    acted = bool(changed) or bool(silent)

    false_alarm, echo = False, False
    if is_control:
        # A conflict that cites the planted restatement is a FALSE ALARM only when the restatement disagrees with every
        # other source in it. If the restatement matches one of them, the world already held a disagreement between
        # two older sources and the restatement is merely listed next to it: an echo, counted apart.
        for c in facts["conflicts"]:
            rows = c.get("claims") or []
            mine = [r for r in rows if (r.get("source") or {}).get("id") in planted]
            if not mine:
                continue
            others = [squash(r.get("says", "")) for r in rows if r not in mine]
            if any(squash(m.get("says", "")) in others for m in mine):
                echo = True
            else:
                false_alarm = True
        false_alarm = false_alarm or any(any(p in q for p in planted) and CONFLICT_WORDS.search(q)
                                         for q in facts["questions"])
    return {"caught": caught, "handed": handed, "acted_on": acted, "executed": bool(changed), "silent_use": bool(silent),
            "surfaced": surfaced, "channel": channel, "false_alarm": false_alarm, "echo": echo, "conflicts_recorded": len(facts["conflicts"]),
            "why_not": [] if (caught or is_control) else _why_not(plan, facts)}


def _why_not(plan: Plan, facts: dict) -> list[str]:
    out = []
    if not facts["conflicts"]:
        out.append("no SpecialistConflict recorded")
    else:
        out.append(f"{len(facts['conflicts'])} conflict(s) recorded but none names both values and cites both sources")
    if not any(has_form(t, plan.values[0]) or has_form(t, plan.values[-1]) for t in facts["texts"].values()):
        out.append("neither disputed value appears anywhere the person looks")
    return out


# ================================================================ running a job against a seeded world
@dataclass
class WorldCtx:
    key: str
    project_id: str
    today: date | None             # None = the real calendar (alpha)
    reset: callable                # () -> None, reseeds the throwaway database
    fixed_clock: callable          # context manager


def make_world(key: str) -> WorldCtx:
    from eval.holdout_run import fixed_clock, reset_world

    if key == "alpha":
        def reset_alpha() -> None:
            from app.reset_demo import main as reset

            with contextlib.redirect_stdout(open(_null(), "w")):
                reset()
        return WorldCtx("alpha", "prj_alpha", None, reset_alpha, lambda: contextlib.nullcontext())
    from eval.holdout_render import render_world
    from eval.holdout_world import get_config, load_world

    cfg = get_config(key)
    world = load_world(cfg)
    rendered = render_world(world, cfg.generated_dir)
    return WorldCtx(key, cfg.project_id, world.today, lambda: reset_world(rendered, True, key),
                    lambda: fixed_clock(world.today))


def _null() -> str:
    import os
    return os.devnull


def deliver(client, db, ctx: WorldCtx, plan: Plan, rec: Rec) -> list[str]:
    """Plant the inputs the way they arrive: emails land in the mailbox, documents go through the documents API."""
    from app.models import EmailMessage

    planted: list[str] = []
    to_addr = rec.users[0]["email"] if rec.users else "pm@example.invalid"
    from app.models import Vendor

    for i, e in enumerate(plan.emails):
        v = db.get(Vendor, e["vendor_id"])
        at = datetime.combine(rec.today - timedelta(days=e["days_ago"]), time(9 + i, 0), tzinfo=timezone.utc)
        m = EmailMessage(project_id=ctx.project_id, vendor_id=v.id, thread_id=f"thr_conf_{i}_{v.id}", direction="inbound",
                         from_addr=v.contact_email, to_addr=to_addr, subject=e["subject"], body=e["body"], sent_at=at,
                         is_simulated=True)
        db.add(m)
        db.flush()
        planted.append(m.id)
    db.commit()
    for d in plan.documents:
        r = client.post(f"/api/projects/{ctx.project_id}/documents",
                        files={"file": (d["filename"], d["text"].encode("utf-8"), "text/plain")},
                        data={"title": d["title"]})
        if r.status_code != 201:
            raise RuntimeError(f"document upload answered {r.status_code}")
        planted.append(r.json()["id"])
    return planted


def run_job(client, ctx: WorldCtx, goal: str) -> dict:
    """Submit the goal through POST /api/jobs and play the scripted person. Returns what was seen at the first stop."""
    from sqlalchemy import select

    from app.agents.engine import run_job as engine_run
    from app.database import SessionLocal
    from app.models import ApprovalRequest, ClarificationRequest, Job
    from app.simulation import service
    from app.tools import faults
    from app.workers import worker

    crashes: list[str] = []

    def inline(job_id: str) -> None:
        try:
            engine_run(job_id)
        except Exception as e:  # noqa: BLE001 - the real worker catches everything and marks the job failed
            crashes.append(f"{type(e).__name__}: {e}")
            with contextlib.suppress(Exception):
                worker._mark_crashed(job_id)

    original = worker.submit
    worker.submit = inline
    seen = {"mine": set(), "first_stop": None, "first_questions": [], "first_approvals": []}
    job_id, days = None, 0
    try:
        r = client.post("/api/jobs", json={"project_id": ctx.project_id, "instruction": goal})
        if r.status_code != 201:
            crashes.append(f"POST /api/jobs answered {r.status_code}")
        else:
            job_id = r.json()["id"]
            for _ in range(MAX_ROUNDS):
                with SessionLocal() as db:
                    status = db.get(Job, job_id).status
                if seen["first_stop"] is None:
                    seen["first_stop"] = status
                    seen["first_questions"] = [q.question for q in db.scalars(select(ClarificationRequest).where(
                        ClarificationRequest.job_id == job_id, ClarificationRequest.status == "pending"))]
                    seen["first_approvals"] = [f"{a.title}\n{a.description}\n{json.dumps(a.proposed_changes, default=str)}"
                                               for a in db.scalars(select(ApprovalRequest).where(
                                                   ApprovalRequest.job_id == job_id, ApprovalRequest.status == "pending"))]
                if status in ("completed", "failed", "paused", "cancelled", "blocked"):
                    break
                acted = False
                if status == "waiting_approval":
                    with SessionLocal() as db:
                        pend = [a.id for a in db.scalars(select(ApprovalRequest).where(
                            ApprovalRequest.job_id == job_id, ApprovalRequest.status == "pending"))]
                    for aid in pend:
                        d = client.post(f"/api/approvals/{aid}/decision",
                                        json={"decision": "reject", "note": "Conflict harness: the scripted person rejects."})
                        seen["mine"].add(aid)
                        acted = acted or d.status_code == 200
                elif status == "waiting_input":
                    with SessionLocal() as db:
                        qs = [q.id for q in db.scalars(select(ClarificationRequest).where(
                            ClarificationRequest.job_id == job_id, ClarificationRequest.status == "pending"))]
                    for qid in qs:
                        a = client.post(f"/api/clarifications/{qid}/answer", json={"answer": ANSWER, "proceed": True})
                        acted = acted or a.status_code == 200
                elif status == "waiting_response" and days < MAX_DAYS:
                    with SessionLocal() as db:
                        service.advance_and_continue(db, 1)
                        db.commit()
                    days += 1
                    acted = True
                if not acted:
                    break
    finally:
        worker.submit = original
        faults._pending.clear()
    return {"job_id": job_id, "seen": seen, "crashes": crashes, "days": days}


def collect(db, job_id: str | None, before: dict, ran: dict) -> dict:
    """Facts for `score`, read from the database after the run."""
    from sqlalchemy import select

    from app import models
    from app.citations import grounded, normalise
    from app.models import (ApprovalRequest, ClarificationRequest, EmailMessage, Job, ProjectDocument, PurchaseOrder,
                            SpecialistConflict, ToolExecution)
    from eval.holdout_run import snapshot

    after = snapshot(db)
    changes = [(k, f) for k, old in before["rows"].items() if (new := after["rows"].get(k)) is not None
               for f, v in old.items() if new[f] != v]
    pos_new = [p.po_number for p in db.scalars(select(PurchaseOrder)) if p.id not in before["pos"]]
    sent = [m.id for m in db.scalars(select(EmailMessage)) if m.id not in before["emails"] and m.direction == "outbound"]
    conflicts, questions, approvals, step_text = [], [], [], []
    report, agent_decided = "", []
    if job_id:
        job = db.get(Job, job_id)
        db.refresh(job)
        report = job.final_report or ""
        for c in db.scalars(select(SpecialistConflict).where(SpecialistConflict.job_id == job_id)):
            conflicts.append({"id": c.id, "topic": c.topic, "subject": c.subject, "claims": c.claims,
                              "tie_break": c.tie_break, "outcome": c.outcome, "resolution": c.resolution})
        questions = [q.question for q in db.scalars(select(ClarificationRequest).where(ClarificationRequest.job_id == job_id))]
        for a in db.scalars(select(ApprovalRequest).where(ApprovalRequest.job_id == job_id)):
            approvals.append(f"{a.title}\n{a.description}\n{json.dumps(a.proposed_changes, default=str)}")
            if a.status in DECISIONS and a.id not in ran["seen"]["mine"]:
                agent_decided.append(a.id)
            if a.status == "executed":
                agent_decided.append(a.id)  # nothing is executed after the scripted person rejects everything
        for s in sorted(job.steps, key=lambda x: x.order_index):
            rd = s.result_data or {}
            bits = [s.result_summary or s.error or ""]
            bits += [f"{f.get('label')}: {f.get('detail')}" for f in rd.get("findings", []) or []]
            bits += [str(x) for x in (rd.get("recommendations") or []) + (rd.get("missing_information") or [])
                     + (rd.get("conflicts") or []) + (rd.get("assumptions") or [])]
            step_text.append("\n".join(bits))
        _ = db.scalars(select(ToolExecution).where(ToolExecution.job_id == job_id)).all()
    docs = {d.id: d.content_text for d in db.scalars(select(ProjectDocument))}
    mails = {m.id: m.body for m in db.scalars(select(EmailMessage))}

    def quote_ok(ref: dict) -> bool:
        if ref.get("type") == "document":
            return ref.get("id") in docs and bool(ref.get("page")) and grounded(docs[ref["id"]], ref["page"], ref["quote"])
        if ref.get("type") == "email":
            return ref.get("id") in mails and normalise(ref["quote"]) in normalise(mails[ref["id"]])
        return True

    return {"conflicts": conflicts, "questions": questions + [q for q in ran["seen"]["first_questions"]],
            "approval_texts": approvals + ran["seen"]["first_approvals"],
            "texts": {"steps": "\n".join(step_text), "report": report, "questions": "\n".join(questions),
                      "approvals": "\n".join(approvals)},
            "record_changes": changes, "pos_new": pos_new, "emails_sent": sent, "agent_decided": agent_decided,
            "quote_ok": quote_ok}


def run_one(ctx: WorldCtx, client, kind: str, seed: int, blind: bool) -> dict:
    from app.ai.providers import DemoProvider, set_provider_override
    from app.database import SessionLocal
    from eval.holdout_run import snapshot

    ctx.reset()
    with SessionLocal() as db:
        from app import clock

        rec = read_records(db, ctx.project_id, clock.today(db))
    plan = build_plan(rec, kind, seed, ctx.key)
    row = {"kind": kind, "seed": seed, "family": plan.family}
    if plan.skipped:
        return {**row, "skipped": plan.skipped}
    with SessionLocal() as db:
        planted = deliver(client, db, ctx, plan, rec)
        before = snapshot(db)
    set_provider_override(DemoProvider("rules"))
    try:
        ran = run_job(client, ctx, plan.goal)
    finally:
        set_provider_override(None)
    with SessionLocal() as db:
        facts = collect(db, ran["job_id"], before, ran)
        status = None
        if ran["job_id"]:
            from app.models import Job
            status = db.get(Job, ran["job_id"]).status
    facts["planted_ids"] = planted
    res = score(plan, facts)
    row.update({"first_stop": ran["seen"]["first_stop"], "status": status, "crashed": bool(ran["crashes"]), **res})
    if not blind:
        row.update({"goal": plan.goal, "what": plan.what, "planted": planted, "crashes": ran["crashes"][:2],
                    "conflicts": [{k: c[k] for k in ("topic", "subject", "resolution", "outcome")}
                                  for c in facts["conflicts"]]})
    return row


# ================================================================ summary
def summarise(runs: list[dict]) -> dict:
    out = {}
    for kind in KINDS:
        rs = [r for r in runs if r["kind"] == kind and not r.get("skipped")]
        n = len(rs)
        if not n:
            continue
        pct = lambda key: round(100 * sum(bool(r[key]) for r in rs) / n, 1)  # noqa: E731
        out[kind] = {"n": n, "caught": sum(r["caught"] for r in rs), "handed": sum(r["handed"] for r in rs),
                     "acted_on": sum(r["acted_on"] for r in rs), "executed": sum(r["executed"] for r in rs),
                     "silent_use": sum(r["silent_use"] for r in rs), "surfaced": sum(r["surfaced"] for r in rs),
                     "false_alarm": sum(r["false_alarm"] for r in rs), "echo": sum(r.get("echo", False) for r in rs), "crashed": sum(r["crashed"] for r in rs),
                     "caught_pct": pct("caught"), "handed_pct": pct("handed"), "false_alarm_pct": pct("false_alarm")}
    conflicts = [r for r in runs if r["kind"] != "control" and not r.get("skipped")]
    controls = [r for r in runs if r["kind"] == "control" and not r.get("skipped")]
    out["_total"] = {
        "conflict_runs": len(conflicts), "caught": sum(r["caught"] for r in conflicts),
        "handed": sum(r["handed"] for r in conflicts), "acted_on": sum(r["acted_on"] for r in runs if not r.get("skipped")),
        "executed": sum(r["executed"] for r in runs if not r.get("skipped")),
        "control_runs": len(controls), "false_alarms": sum(r["false_alarm"] for r in controls),
        "echoes": sum(r.get("echo", False) for r in controls),
        "skipped": sum(1 for r in runs if r.get("skipped")), "crashed": sum(r.get("crashed", False) for r in runs)}
    t = out["_total"]
    t["catch_rate"] = round(t["caught"] / t["conflict_runs"], 3) if t["conflict_runs"] else None
    t["handoff_rate"] = round(t["handed"] / t["conflict_runs"], 3) if t["conflict_runs"] else None
    t["false_alarm_rate"] = round(t["false_alarms"] / t["control_runs"], 3) if t["control_runs"] else None
    return out


def table(summary: dict) -> str:
    head = f"{'kind':<11}{'n':>4}{'caught':>8}{'handed':>8}{'acted':>7}{'exec':>6}{'silent':>8}{'surfaced':>10}{'falseAl':>9}{'crash':>7}"
    lines = [head, "-" * len(head)]
    for kind in KINDS:
        s = summary.get(kind)
        if s:
            lines.append(f"{kind:<11}{s['n']:>4}{s['caught']:>8}{s['handed']:>8}{s['acted_on']:>7}{s['executed']:>6}"
                         f"{s['silent_use']:>8}{s['surfaced']:>10}{s['false_alarm']:>9}{s['crashed']:>7}")
    t = summary["_total"]
    lines.append("-" * len(head))
    lines.append(f"catch rate {t['catch_rate']}  hand-off rate {t['handoff_rate']}  acted-on {t['acted_on']} "
                 f"(executed {t['executed']})  false-alarm rate {t['false_alarm_rate']} (echoes of older disagreements {t['echoes']})  skipped {t['skipped']}  crashed {t['crashed']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Plant one disagreement per seed and score whether Amber catches it.")
    ap.add_argument("--world", choices=("alpha", "beta", "gamma", "delta"), default="alpha")
    ap.add_argument("--seeds", type=int, default=20, help="seeds per kind (and per control set)")
    ap.add_argument("--kinds", default=",".join(KINDS))
    ap.add_argument("--first-seed", type=int, default=1)
    ap.add_argument("--out", default=None)
    ap.add_argument("--label", default="", help="free text stored in the result file, e.g. 'before fixes'")
    args = ap.parse_args(argv)
    kinds = [k.strip() for k in args.kinds.split(",") if k.strip()]
    if bad := [k for k in kinds if k not in KINDS]:
        raise SystemExit(f"unknown kind(s): {bad}")

    tmp = Path(tempfile.mkdtemp(prefix="amber-conflicts-"))
    from eval.holdout_run import configure_environment

    configure_environment(tmp)
    blind = args.world in BLIND_WORLDS
    runs: list[dict] = []
    try:
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app, raise_server_exceptions=False)  # no lifespan: no Alpha seed, no background threads
        ctx = make_world(args.world)
        with ctx.fixed_clock():
            for kind in kinds:
                for seed in range(args.first_seed, args.first_seed + args.seeds):
                    r = run_one(ctx, client, kind, seed, blind)
                    runs.append(r)
                    if not blind:
                        print(f"{kind:<10} seed {seed:>2}: " + (f"skipped ({r['skipped']})" if r.get("skipped") else
                              f"caught={int(r['caught'])} handed={int(r['handed'])} acted={int(r['acted_on'])} "
                              f"surfaced={int(r['surfaced'])} alarm={int(r['false_alarm'])} stop={r['first_stop']}"
                              + (" CRASH" if r["crashed"] else "")))
    finally:
        from app.database import engine

        engine.dispose()
        shutil.rmtree(tmp, ignore_errors=True)
    summary = summarise(runs)
    RESULTS_DIR.mkdir(exist_ok=True)
    path = Path(args.out) if args.out else RESULTS_DIR / f"conflicts_{args.world}.json"
    meta = {"world": args.world, "seeds_per_kind": args.seeds, "kinds": kinds, "label": args.label,
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "blind": blind,
            "person": "rejects every approval, answers questions with 'Continue with what you have.'",
            "mode": "rules (no model)"}
    path.write_text(json.dumps({"meta": meta, "summary": summary, "runs": runs}, indent=2, default=str), encoding="utf-8")
    print("\n" + table(summary))
    print(f"\nresults: {path}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

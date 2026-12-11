"""Helpers for the Procurement Agent's bid comparison: which bids exist, which dates and budget apply, and how a
bid's commercial review becomes rows of the comparison table. (The reading itself is in app/extraction/bids.py and
the review rules in app/extraction/bid_review.py.)
"""
import re
from datetime import date, timedelta

from sqlalchemy import select

from app.citations import clip_quote
from app.extraction.bid_pickup import (SKIP_TYPES, bid_signals, expected_bid_count, reads_as_bid, same_bid,
                                       same_vendor, shortfall_text)
from app.extraction.bid_review import review_bid
from app.extraction.bids import extract_bid, statements, _flat
from app.models import ProjectDocument, Quotation, ScheduleActivity, Vendor
from app.textdates import find_dates
from app.tools.procurement import _package_words

_ORDER_CUE = re.compile(r"\b(?:place(?:d)?\s+(?:the\s+|an\s+)?(?:purchase\s+)?order|order(?:ed|ing)?|award(?:ed)?|"
                        r"issue\s+the\s+po|po\s+(?:is\s+)?(?:placed|issued))\b", re.I)
_DECISION_CUE = re.compile(r"\b(?:decid(?:e|ed|ing)|decision|approve[ds]?|approval|sign[- ]?off)\b", re.I)
_ON = re.compile(r"\b(?:on|by|date|dated|at|from|in)\b", re.I)
_NEED_IN_SCHEDULE = re.compile(r"required\s+on\s+site|on[- ]?site\s+(?:date|by)|need(?:ed)?\s+(?:date|by)|"
                               r"delivery\s+(?:required|date)|ros\b|material\s+on\s+site|needed\s+by", re.I)


def stated_dates(instruction: str, today: date) -> dict:
    """The order date and decision date the user STATED ('if we order on 15 March 2027'), else today.
    -> {order, decision, order_stated, decision_stated}"""
    out = {"order": today, "decision": today, "order_stated": False, "decision_stated": False}
    for f in find_dates(instruction or "", today):
        before = (instruction or "")[max(0, f.start - 60):f.start]
        if _DECISION_CUE.search(before) and not out["decision_stated"] and _ON.search(before[-25:]):
            out["decision"], out["decision_stated"] = f.value, True
        elif _ORDER_CUE.search(before) and not out["order_stated"] and _ON.search(before[-25:]):
            out["order"], out["order_stated"] = f.value, True
    if out["order_stated"] and not out["decision_stated"]:
        out["decision"] = out["order"]
    return out


def schedule_need(db, project_id: str, package: str | None, today: date) -> dict | None:
    """A need date for the package written in a schedule or programme document of the project, if there is one:
    a line that names the package and says 'required on site' / 'need by' with a full date."""
    words = [w for w in re.findall(r"[a-z]{3,}", (package or "").lower())]
    if not words:
        return None
    for d in db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == project_id,
                                                      ProjectDocument.doc_type.in_(("schedule", "programme")))):
        for st in statements(d.content_text):
            text = _flat(st)
            if any(w in text.lower() for w in words) and _NEED_IN_SCHEDULE.search(text):
                found = [f for f in find_dates(text, today) if f.has_year]
                if found:
                    return {"date": found[0].value.isoformat(), "quote": clip_quote(text, 300), "page": st["page"],
                            "document_id": d.id, "filename": d.filename,
                            **({"sheet": st["sheet"]} if st.get("sheet") else {})}
    return activity_need(db, project_id, _package_words(package) or words)


def activity_need(db, project_id: str, words: list[str]) -> dict | None:
    """A need date from a schedule ACTIVITY of the project whose own name says the package is due on site
    ('Lifts required on site', 'Chiller delivery to site'): its start (or, for a delivery, its finish) date.
    An activity that only names the package ('Lift installation') is not a need date and is never used."""
    for a in db.scalars(select(ScheduleActivity).where(ScheduleActivity.project_id == project_id)
                        .order_by(ScheduleActivity.start_date)):
        name = a.name.lower()
        if not any(w in name for w in words) or not (_NEED_IN_SCHEDULE.search(name) or re.search(r"deliver", name)):
            continue
        when = a.finish_date if re.search(r"deliver", name) and not _NEED_IN_SCHEDULE.search(name) else a.start_date
        return {"date": when.isoformat(), "page": 1, "document_id": None,
                "filename": f"schedule activity {a.activity_code}",
                "quote": f"{a.activity_code} {a.name}: {a.start_date.isoformat()} to {a.finish_date.isoformat()}"}
    return None


# ---------------------------------------------------------------- the need date: every source, the earlier one wins
def describe_need(c: dict) -> str:
    """Where a need date came from, in words a person can check."""
    if c.get("kind") == "instruction":
        return "your instruction"
    if c.get("kind") == "schedule":
        return f"{c.get('filename') or 'the schedule'} (p.{c.get('page')}: \"{c.get('quote')}\")"
    return f"the specification (p.{c.get('page')}: \"{c.get('quote')}\")"


def need_candidates(instruction_need: date | None, spec_need: dict | None, schedule_need_: dict | None,
                    relative: dict | None = None, order: date | None = None) -> list[dict]:
    """Every need date the sources give: {date (ISO), kind, quote, page, ...}. `relative` is a specification
    requirement 'N days after the purchase order' (needs the order date to become a date)."""
    out: list[dict] = []
    if instruction_need:
        out.append({"date": instruction_need.isoformat(), "kind": "instruction", "quote": None, "page": None})
    if spec_need:
        out.append({**spec_need, "kind": "specification"})
    if schedule_need_:
        out.append({**schedule_need_, "kind": "schedule"})
    if relative and order is not None and relative.get("base") is not None:
        out.append({"date": (order + timedelta(days=round(float(relative["base"])))).isoformat(),
                    "kind": "specification", "quote": relative["quote"], "page": relative["page"],
                    "relative": True})
    return out


def earliest_need(cands: list[dict]) -> dict | None:
    """The earliest date (a late delivery is the costly mistake); the first source listed wins a tie."""
    return min(cands, key=lambda c: c["date"]) if cands else None


def need_disagreement(cands: list[dict]) -> str | None:
    """A sentence naming every different date and its source, or None when the sources agree."""
    if len({c["date"] for c in cands}) < 2:
        return None
    best = earliest_need(cands)
    return ("The sources give different need dates: " + "; ".join(f"{c['date']} from {describe_need(c)}" for c in cands)
            + f". Amber uses the earlier one, {best['date']}. Please confirm which is right.")


def budget_of(requirements: list[dict], spec_terms: dict) -> dict | None:
    """The budget the specification states: its money requirement with '<=' (or the clause the commercial reader
    found). -> {amount, currency, quote, page, key?, label?, source}"""
    for r in requirements:
        if str(r.get("dimension", "")).startswith("money_") and r.get("operator") == "<=":
            return {"amount": float(r["value"]), "currency": r["dimension"].removeprefix("money_"),
                    "quote": r["quote"], "page": r["page"], "key": r["key"], "label": r["label"],
                    "source": f"the specification (p.{r['page']}: \"{r['quote']}\")"}
    b = (spec_terms or {}).get("budget")
    if b:
        return {**b, "key": "commercial:budget", "label": "Budget",
                "source": f"the specification (p.{b['page']}: \"{b['quote']}\")"}
    return None


def reads_like_a_quotation(terms: dict, text: str) -> bool:
    """A document typed as something else (a specification, a report) that is really a supplier's quotation:
    it has a reference, a price, a lead time or validity, and it is not a numbered specification section."""
    return bool(terms["price"] and terms["reference"] and (terms["lead_time"] or terms["validity"])
                and not re.search(r"^\W*SECTION\s+\d", text[:400], re.I | re.M))


def load_bids(ctx, package: str | None, today: date, reqs: list[dict] | None = None) -> list[dict]:
    """Every bid for the package (see `pick_up_bids`, which also reports what it found and what is missing)."""
    return pick_up_bids(ctx, package, today, reqs)["quotes"]


def pick_up_bids(ctx, package: str | None, today: date, reqs: list[dict] | None = None,
                 instruction: str | None = None) -> dict:
    """Every bid of the project for the package: the quotation RECORDS, plus every document that is a bid (by its type,
    its file name, its wording, a quote reference, a price) and that no record already covers. A document and a record
    for the same vendor and quote reference are ONE bid (the record is kept and gains the document, so the bid is read
    in full); two documents of one bid count once. -> {quotes, found, notes, unmatched, missing, expected, shortfall}"""
    quotes = ctx.tools.run("list_quotations", package_keyword=package)["quotations"]
    records = list(ctx.db.scalars(select(Quotation).where(Quotation.project_id == ctx.project_id)))
    linked = {r.document_id for r in records if r.document_id}
    words = _package_words(package)
    labels = [r["label"].lower() for r in (reqs or []) if r.get("kind") != "commercial" and len(r["label"]) > 4]
    notes: list[str] = []
    unmatched: list[str] = []  # bid-like documents that are about another package, or that could not be read
    for d in ctx.db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == ctx.project_id)
                            .order_by(ProjectDocument.uploaded_at, ProjectDocument.filename)):
        if d.id in linked or d.doc_type in SKIP_TYPES:
            continue
        terms = extract_bid(d.content_text, filename=d.filename, today=today)
        if d.doc_type == "specification" and not reads_like_a_quotation(terms, d.content_text):
            continue  # a real specification is never a bid
        signals = bid_signals(d.doc_type, d.filename, d.title, d.content_text, terms)
        if not reads_as_bid(d.doc_type, signals):
            continue
        hay = f"{d.title} {d.filename} {d.content_text}".lower()
        # a bid belongs to the package when it names it, or answers at least two of the specification's own headings
        if words and not any(w in hay for w in words) and sum(1 for lb in labels if lb in hay) < 2:
            unmatched.append(f"{d.filename} (does not mention the {package} package)")
            continue
        row = _uploaded_row(d, terms, package)
        if not (d.content_text or "").strip():
            notes.append(f"{d.filename} is filed as a quotation but has no readable text (a scanned image?): its terms "
                         "could not be read, so it is listed with no price.")
        twin = next((q for q in quotes if same_bid(q, row)), None)
        if twin is not None:
            if twin.get("document_id") is None:  # the record had no document: this is its document
                twin["document_id"] = d.id
                twin["document_merged"] = d.filename
                notes.append(f"{d.filename} is the document of quotation record {twin['reference']} "
                             f"({twin['vendor']}): counted once, and read in full.")
                if row["amount"] is not None and twin.get("amount") is not None and (
                        row["currency"] != twin.get("currency")
                        or abs(row["amount"] - twin["amount"]) > 0.005 * max(row["amount"], twin["amount"])):
                    notes.append(f"{twin['vendor']} {twin['reference']}: the quotation record says "
                                 f"{twin.get('currency') or '?'} {twin['amount']:,.0f} but the document says "
                                 f"{row['currency'] or '?'} {row['amount']:,.0f}. Please check which is right.")
            else:
                notes.append(f"{d.filename} repeats {twin['vendor']} {twin['reference']} (already read from "
                             "another document): counted once.")
            continue
        quotes.append(row)
    found = [f"{q['vendor']} ({q['reference']})" for q in quotes]
    expected = expected_bid_count(instruction if instruction is not None else getattr(ctx.job, "instruction", ""))
    have = {q["vendor"] for q in quotes}
    candidates = [v.name for v in ctx.db.scalars(select(Vendor).where(Vendor.project_id == ctx.project_id))
                  if not any(same_vendor(v.name, h) for h in have) and _vendor_fits(v.trade, v.name, words)]
    return {"quotes": quotes, "found": found, "notes": notes, "unmatched": unmatched, "expected": expected,
            "shortfall": shortfall_text(expected, found, candidates, unmatched), "candidates": candidates}


def _vendor_fits(trade: str, name: str, words: list[str]) -> bool:
    """A vendor on record that could have bid for this package (its trade or name shares a word with the package)."""
    hay = f"{trade} {name}".lower()
    return not words or any(w[:5] in hay for w in words)


def _uploaded_row(d, terms: dict, package: str | None) -> dict:
    from app.extraction.offers import commercial

    old = commercial(d.content_text)  # the older, simpler reader is the fallback for a price it cannot find
    price = terms["price"]
    if price is None and any("different currencies" in n for n in terms.get("notes", [])):
        old = {**old, "price": None, "currency": None}  # no single total exists: the largest figure is not one
    vendor = (terms["vendor"] or {}).get("value") or (d.title.split(" ")[0] if d.title else "Unknown")
    lead = terms["lead_time"]
    return {"id": d.id, "vendor_id": None, "vendor": vendor, "package": package or "",
            "reference": (terms["reference"] or {}).get("value") or old["reference"] or d.filename,
            "amount": price["amount"] if price else old["price"],
            # a currency the bid does not state stays None (never assumed): it is reported as missing information
            "currency": (price["currency"] if price else old["currency"]) or None,
            "lead_time_weeks": lead["weeks"] if lead else old["lead_time_weeks"],
            "valid_until": (terms["validity"] or {}).get("valid_until"), "document_id": d.id, "uploaded_bid": True}


def review_for(row: dict, terms: dict | None, spec_terms: dict, env: dict) -> dict | None:
    """The commercial review of one bid (None for a bid with no document: nothing to read)."""
    if terms is None:
        return None
    return review_bid(terms, spec_terms, order_date=env["order"], decision_date=env["decision"],
                      need_by=env["need_by"], need_source=env["need_source"], budget=env["budget"],
                      target_currency=env["budget"]["currency"] if env["budget"] else env.get("currency"),
                      transport_days=env.get("transport_days"), transport_source=env.get("transport_source", ""),
                      who=f"{row['vendor']} ({row['reference']})", today=env.get("today"), cal=env.get("cal"))


def commercial_currency(rows_terms: list[dict | None]) -> str | None:
    """The currency most bids are priced in (the figure to compare in when no budget names one)."""
    seen: dict[str, int] = {}
    for t in rows_terms:
        if t and t.get("price"):
            seen[t["price"]["currency"]] = seen.get(t["price"]["currency"], 0) + 1
    return max(seen, key=seen.get) if seen else None

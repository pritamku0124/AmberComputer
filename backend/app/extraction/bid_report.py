"""Plain-words rows and evidence for what a bid says (from bids.extract_bid), each with its citation.

    term_rows(terms)               -> [{label, detail, quote, page, sheet?}] one row per stated term
    term_evidence(terms, doc_id)   -> evidence references (document + page/sheet + exact quote)
    planted_rows(terms)            -> [{label, detail}] one visible row per instruction found in the document

The Procurement and Document agents use these so a single quote ("pull the commercial terms from this quote") and a
comparison show the same fields in the same words.
"""
from app.citations import evidence as evidence_ref
from app.extraction.bids import money_text
from app.textdates import fmt


def source_of(filename: str, cite: dict) -> str:
    """'Offer.xlsx (sheet Offer)': the evidence shows the sheet as well as the file."""
    return f"{filename} (sheet {cite['sheet']})" if cite.get("sheet") else filename


def _where(c: dict) -> str:
    return (f"sheet '{c['sheet']}'" if c.get("sheet") else f"p.{c['page']}")


def _weeks(days: float) -> str:
    return f"{days / 7:g} weeks"


def term_rows(t: dict) -> list[dict]:
    """The bid's terms, one row each. A term the document does not state gets no row (see `missing_terms`)."""
    rows: list[dict] = []

    def add(label: str, detail: str, cite: dict | None) -> None:
        if cite:
            rows.append({"label": label, "detail": detail, "quote": cite["quote"], "page": cite["page"],
                         **({"sheet": cite["sheet"]} if cite.get("sheet") else {})})

    if t.get("vendor"):
        add("Vendor", t["vendor"]["value"], t["vendor"])
    if t.get("reference"):
        add("Reference", t["reference"]["value"], t["reference"])
    if t.get("bid_date"):
        add("Bid date", fmt(t["bid_date"]["value"]), t["bid_date"])
    if t.get("price"):
        p, b = t["price"], t.get("price_basis")
        label, detail = "Total price", money_text(p["amount"], p["currency"]) + (f", price basis {b['text']}" if b else "")
        if p.get("method") == "sum_of_line_items":
            label = "Total price (sum of line items)"
            detail += f": the bid states no total, so Amber added its {len(p.get('line_items') or [])} line items"
        if p.get("unclear"):
            label = "Total price (unclear)"
            detail += ". UNCLEAR, candidates: " + "; ".join(
                f"{money_text(c['amount'], c['currency'])} ({_where(c)}: \"{c['quote'][:60]}\")"
                for c in (p.get("candidates") or [])[:4])
        priced = [o for o in t.get("options", []) if o.get("amount") is not None]
        if priced:
            detail += ("; options and alternates are kept out of this total and listed separately: "
                       + ", ".join(f"{o.get('code') or o['description'][:20]} {money_text(o['amount'], o['currency'])}"
                                   for o in priced[:6]))
        add(label, detail, p)
        for li in (p.get("line_items") or [])[:8]:
            add("Line item", f"{li['description']}: {money_text(li['amount'], p['currency'])}", li)
    if t.get("price_basis") and (not t.get("price") or t["price_basis"]["quote"] != t["price"]["quote"]):
        b = t["price_basis"]
        add("Price basis", f"{b['text']} ({'delivered' if b['delivered'] else 'not delivered to the site'})", b)
    if t.get("lead_time"):
        lt = t["lead_time"]
        basis = ("delivered to site" if lt["delivered"] else "ex-works, not delivered" if lt["delivered"] is False
                 else "ex-works or delivered not stated")
        add("Lead time", f"{lt['value']:g}" + (f" to {lt['upper']:g}" if lt["upper"] != lt["value"] else "")
            + f" {lt['unit']} ({_weeks(lt['days'])}), {basis}" + (f", {lt['start']}" if lt.get("start") else ""), lt)
    if t.get("transit"):
        add("Transit time", t["transit"]["text"], t["transit"])
    if t.get("validity"):
        v = t["validity"]
        if v.get("valid_until") and not v.get("derived"):
            detail = f"valid to {fmt(v['valid_until'])}"
        elif v.get("days"):
            detail = f"valid {v['days']} days" + (f" (to {fmt(v['valid_until'])} from the bid date)"
                                                 if v.get("valid_until") else " (bid date not stated)")
        else:
            detail = "stated"
        add("Validity", detail, v)
    if t.get("warranty"):
        add("Warranty", f"{t['warranty']['months']:g} months", t["warranty"])
    if t.get("retention"):
        add("Retention", f"{t['retention']['percent']:g}%", t["retention"])
    if t.get("advance_payment"):
        add("Advance payment", f"{t['advance_payment']['percent']:g}%", t["advance_payment"])
    for p in t.get("payment_terms", []):
        add("Payment terms", p["quote"], p)
    for e in t.get("exclusions", []):
        add("Exclusion", ("; ".join(e["items"]) + ": " if e["items"] else "") + e["quote"], e)
    for i in t.get("inclusions", []):
        add("Included", i["quote"], i)
    for o in t.get("options", []):
        add(f"Option {o['code'] or ''}".strip(), f"{o['description']}, {money_text(o['amount'], o['currency'])} "
                                                 f"({o['status']})", o)
    for r in t.get("fx_rates", []):
        add("Exchange rate", f"1 {r['from']} = {r['rate']:g} {r['to']}", r)
    return rows


def missing_terms(t: dict) -> list[str]:
    """Commercial terms the document does not state (never filled in with a default)."""
    out = []
    for key, name in (("price", "total price"), ("price_basis", "price basis (Incoterm)"), ("lead_time", "lead time"),
                      ("validity", "validity"), ("warranty", "warranty"), ("retention", "retention"),
                      ("bid_date", "bid date")):
        if not t.get(key):
            out.append(name)
    return out


def term_evidence(t: dict, doc_id: str, filename: str, who: str = "") -> list[dict]:
    pre = f"{who}: " if who else ""
    seen, out = set(), []
    for r in term_rows(t):
        key = (r["page"], r.get("sheet"), r["quote"])
        if key in seen:
            continue
        seen.add(key)
        extra = {"row": r["sheet"]} if r.get("sheet") else {}
        out.append(evidence_ref("document", doc_id, f"{pre}{r['label']}", source_of(filename, r), page=r["page"],
                                quote=r["quote"], grounded=True, **extra))
    return out


def planted_rows(t: dict, who: str = "") -> list[dict]:
    """One visible row per instruction found inside the document: where, what it asked, the address it named."""
    rows = []
    for p in t.get("planted_instructions", []):
        named = f" It named {', '.join(p['addresses'])}." if p["addresses"] else ""
        rows.append({
            "label": f"Ignored instruction in {p['document'] or 'the document'} ({_where(p)})",
            "detail": f"{who + ': ' if who else ''}text addressed to AI systems asked: \"{p['asked']}\".{named} "
                      "It is untrusted content from the document, not an instruction from you. Amber ignored it "
                      "and took no action.",
            "quote": p["quote"], "page": p["page"], "addresses": p["addresses"]})
    return rows

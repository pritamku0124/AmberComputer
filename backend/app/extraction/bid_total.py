"""The bid's TOTAL: which figure in a quotation is the price of the whole offer, and how sure Amber is.

    find_total(statements, skip) -> (price or None, [notes])

Rules (general, nothing about one product or project):
  1. A figure the document LABELS as the total ("Grand total", "Total price", "Net total", "Lump sum",
     "Gesamtsumme", "Prix total", ...) beats every line amount. A unit rate, a per-unit price, a sub-total, an option
     or an alternate is never the total, whatever the label says ("Total price per unit" is a unit rate).
  2. With no labelled total, the line items are added up and the price says so (`method: sum_of_line_items`, with
     the lines listed). Lines in different currencies are never added: the price is then left empty, with the reason.
  3. Two different labelled totals that cannot be told apart, or amounts with no label at all, are UNCLEAR:
     the price carries `unclear: True` and every candidate with its quote, so a person decides. Amber never picks one
     without saying so.
  4. Options and alternates stay out of the base total (see bids._options); the caller reports them separately.
"""
import re

from app.extraction.bids import _NUM, _cite, _flat, _money_in, find_money, parse_amount

# ---------------------------------------------------------------- what a label says
_GRAND = re.compile(r"grand\s+total|gesamt(?:summe|preis|betrag)|endsumme|total\s+amount\s+payable|total\s+payable|"
                    r"total\s+(?:contract|bid|offer|quoted)\s+(?:price|value|sum|amount)", re.I)
_TOTAL = re.compile(r"total\s+(?:\w+\s+){0,2}(?:price|amount|sum|cost|value)|lump[- ]?sum|"
                    r"(?:bid|offer|quoted|contract|net|quotation|tender|offered)\s+(?:price|total|amount|sum|value)|"
                    r"angebots(?:summe|preis)|nettosumme|prix\s+total|montant\s+total|precio\s+total|importe\s+total|"
                    r"prezzo\s+totale|^\W*total\b|\btotal\s*[:|(]", re.I)
_PRICE_WORD = re.compile(r"\bprice\b|\bamount\b|\bcost\b|\bvalue\b", re.I)
# never the total of the offer, whatever else the line says
_NOT_TOTAL = re.compile(r"sub-?\s?total|total\s+(?:gst|vat|tax|taxes|duty|duties|discount|weight|power|qty|quantity|"
                        r"units?\b|number)|per\s+(?:unit|item|set|piece|pc|each|day|hour|month|kg|m\b|sqm|sq\.?\s?m|ton)|"
                        r"unit\s+(?:price|rate|cost)|\beach\b|/\s?(?:unit|set|pc|piece|ea)\b|"
                        r"^\W*(?:advance|retention|deposit|performance\s+bond|bank\s+guarantee|payment)\b", re.I)
_OPTIONISH = re.compile(r"option|alternat|provisional|add[- ]?on|deduct|\bextras?\b|\bspares?\b", re.I)
_BASE_PHRASE = re.compile(r"(?:excl\w*|without|not\s+including|before|base|exclusive\s+of)\s+(?:all\s+|any\s+|the\s+)?"
                          r"(?:option|alternat|provisional|extras?)", re.I)
_WEAK_NOT = re.compile(r"option|alternat|optional|spare|per\s+(?:unit|item|set|piece|day|hour|month|kg|m\b)|unit\s+price|"
                       r"\beach\b|retention|advance|deposit|bond|guarantee|discount|sub-?total|extended warranty|"
                       r"freight|insurance|duty|packing|tax|gst|vat", re.I)
_TAX = re.compile(r"\b(?:gst|vat|tax|iva|mwst|ust|sales\s+tax)\b", re.I)
_ITEM_CUE = re.compile(r"^\W*(?:item|pos\.?|position|line|sl\.?\s*no\.?|sr\.?\s*no\.?|s\.?\s?no\.?|no\.)\s*[\w.-]+|"
                       r"^\s*\d{1,3}[.)]\s", re.I)
_OPTION_SHEET = re.compile(r"option|alternat|extras?\b|optional|add[- ]?ons?|priced items", re.I)

# column roles in a table header
_ROLE = (("unit_price", re.compile(r"unit\s+(?:price|rate|cost)|\brate\b|price\s+per|\beach\b|per\s+unit", re.I)),
         ("amount", re.compile(r"\b(?:total|amount|extended|ext\.?|line\s+total|value|sum)\b", re.I)),
         ("qty", re.compile(r"\bqty\b|quantity|\bnos\b|no\.?\s+of|\bunits?$", re.I)),
         ("desc", re.compile(r"descr|item|particular|scope|material|detail|equipment|text", re.I)),
         ("price", re.compile(r"\bprice\b|\bcost\b", re.I)))
_CODE_IN = re.compile(r"\(\s*([A-Z]{3})\s*\)|\b(INR|USD|EUR|GBP|AED|SGD|SAR|QAR|CAD|AUD|CHF|JPY|CNY)\b")


def _plain_total_ok(text: str) -> bool:
    """A bare 'Total ...' label is short ('Total', 'Total (excl. GST)'); 'Total harmonic distortion filter' is not."""
    head = re.split(r"[:|]|\d|[$€£₹]", text, maxsplit=1)[0]
    return len(head.split()) <= 5


def _tier(text: str) -> int:
    """4 grand total, 3 a labelled total, 1 a line with a price word, 0 nothing."""
    if _NOT_TOTAL.search(text):
        return 0
    if _OPTIONISH.search(text) and not _BASE_PHRASE.search(text):
        return 0
    if _GRAND.search(text):
        return 4
    m = _TOTAL.search(text)
    if m:
        plain = re.match(r"^\W*total\b|\btotal\s*[:|(]", m.group(0), re.I) and not re.search(
            r"price|amount|sum|cost|value", m.group(0), re.I)
        return 0 if plain and not _plain_total_ok(text) else 3
    return 1 if _PRICE_WORD.search(text) and not _WEAK_NOT.search(text) else 0


def _row_tier(st: dict) -> int:
    """The weight of a table row's label: the strongest of its first text cells, 0 if any of them rules it out."""
    labels = [c for c in st["cells"] if c.strip() and not re.fullmatch(_NUM, c.strip()) and not find_money(c)][:3]
    if not labels:
        return 0
    if any(_NOT_TOTAL.search(c) or (_OPTIONISH.search(c) and not _BASE_PHRASE.search(c)) for c in labels):
        return 0
    return max(_tier(c) for c in labels)


def _is_rate(text: str, m: dict) -> bool:
    """An amount that is a rate, not the figure of the line ('233 units at INR 1,150 each')."""
    before, after = text[max(0, m["start"] - 12):m["start"]], text[m["end"]:m["end"] + 14]
    return bool(re.search(r"(?:@|\bat\b|\bx\b|×|\bper\b)\s*$", before, re.I)
                or re.match(r"\s*(?:per\b|/\s?\w|each\b|a\s+piece)", after, re.I))


def _pick_money(text: str, money: list[dict]) -> dict | None:
    if not money:
        return None
    keep = [m for m in money if not _is_rate(text, m)]
    return (keep or money)[0]


def _header_of(st: dict) -> dict | None:
    """The column roles of a table header row, or None when the row is not a header."""
    cells = st.get("cells") or []
    texts = [c for c in cells if c.strip()]
    if len(texts) < 2 or any(re.fullmatch(_NUM, c.strip()) or find_money(c) for c in cells):
        return None
    roles: list[str | None] = []
    for c in cells:
        role = next((name for name, rx in _ROLE if rx.search(c)), None)
        roles.append(role)
    if not any(r in ("amount", "price", "unit_price") for r in roles):
        return None
    codes = [m for c in cells for m in _CODE_IN.findall(c)]
    code = next((a or b for a, b in codes if (a or b)), None) if codes else None
    return {"roles": roles, "n": len(cells), "currency": code}


def _row_money(st: dict, header: dict | None, doc_currency: str | None) -> dict | None:
    """The amount of a table row: the header's amount column when the row lines up with it, qty x unit rate when
    only that exists, else the LAST number on the row (the amount column is the right-most)."""
    cells = st.get("cells") or []
    cur = (header or {}).get("currency") or doc_currency
    if header and len(cells) == header["n"]:
        roles = header["roles"]
        amt = next((i for i, r in enumerate(roles) if r == "amount"), None)
        if amt is None and "unit_price" not in roles:
            amt = next((i for i, r in enumerate(roles) if r == "price"), None)
        if amt is not None and cells[amt].strip():
            got = find_money(cells[amt])
            if got:
                return {"amount": got[0]["amount"], "currency": got[0]["currency"]}
            if re.fullmatch(_NUM, cells[amt].strip()) and cur:
                return {"amount": parse_amount(cells[amt]), "currency": cur}
        q, u = (next((i for i, r in enumerate(roles) if r == k), None) for k in ("qty", "unit_price"))
        if amt is None and q is not None and u is not None and cur \
                and re.fullmatch(_NUM, cells[q].strip() or "x") and re.fullmatch(_NUM, cells[u].strip() or "x"):
            qn, un = parse_amount(cells[q]), parse_amount(cells[u])
            if qn and un:
                return {"amount": round(qn * un, 2), "currency": cur}
    got = _money_in(st, cur, last=True)
    return {"amount": got[0]["amount"], "currency": got[0]["currency"]} if got else None


def _candidates(sts: list[dict], skip: set[int], doc_currency: str | None) -> tuple[list[dict], list[dict]]:
    """(labelled-total candidates, line items) in reading order."""
    cands: list[dict] = []
    items: list[dict] = []
    header: dict | None = None
    header_key: tuple | None = None
    for i, st in enumerate(sts):
        key = (st.get("sheet"), st["page"])
        if not st.get("cells") or key != header_key:
            header = None
        header_key = key
        if st.get("cells") and (h := _header_of(st)):
            header = h
            continue
        if i in skip or (st.get("sheet") and _OPTION_SHEET.search(st["sheet"])):
            continue
        text = _flat(st)
        cells = st.get("cells")
        if cells:
            label = next((c for c in cells if c.strip() and not re.fullmatch(_NUM, c.strip())), text)
            tier = _row_tier(st)
            head = text
        else:
            first = find_money(text)
            label = text[:first[0]["start"]] if first and len(text[:first[0]["start"]].strip()) > 2 else text
            tier = _tier(label)  # the words BEFORE the amount say what it is (a wrapped next line must not matter)
            head = label
        money = None
        if cells:
            money = _row_money(st, header, doc_currency)
        else:
            m = _pick_money(text, _money_in(st))
            money = {"amount": m["amount"], "currency": m["currency"]} if m else None
            if money is None and tier >= 3 and i + 1 < len(sts):  # 'Grand total' alone, its amount on the next line
                nxt = sts[i + 1]
                nm = find_money(_flat(nxt))
                if nxt["page"] == st["page"] and not nxt.get("cells") and len(nm) == 1 \
                        and len(re.sub(r"[\W_]", "", _flat(nxt))) <= nm[0]["end"] - nm[0]["start"] + 14:
                    money, st = {"amount": nm[0]["amount"], "currency": nm[0]["currency"]}, nxt
        if not money or money["amount"] is None or not money["currency"]:
            continue
        entry = {"i": i, "tier": tier, "amount": money["amount"], "currency": money["currency"], "st": st,
                 "label": re.sub(r"\s+", " ", label).strip(" :|-")[:60]}
        if tier >= 1:
            cands.append(entry)
        elif not _NOT_TOTAL.search(head) and not _OPTIONISH.search(head) \
                and not re.search(r"sub-?\s?total|\b(?:gst|vat|tax|discount)\b", head, re.I):
            # a line item: a table row under a header, or a line that starts like an item
            if cells and header is not None and len(cells) == header["n"]:
                items.append({**entry, "desc": next((c for c, r in zip(cells, header["roles"])
                                                     if r == "desc" and c.strip()), cells[0])})
            elif not cells and _ITEM_CUE.match(head):
                items.append({**entry, "desc": text.split(":")[0][:60]})
    return cands, items


def _brief(c: dict) -> dict:
    return {"amount": c["amount"], "currency": c["currency"], "label": c.get("label"), **_cite(c["st"])}


def _price(c: dict, method: str, **extra) -> dict:
    return {"amount": c["amount"], "currency": c["currency"], "method": method, "label": c.get("label"),
            **_cite(c["st"]), **extra}


def find_total(sts: list[dict], skip: set[int]) -> tuple[dict | None, list[str]]:
    notes: list[str] = []
    seen_cur = {m["currency"] for st in sts for m in find_money(_flat(st))}
    seen_cur |= {a or b for st in sts for a, b in _CODE_IN.findall(_flat(st))}
    cands, items = _candidates(sts, skip, next(iter(seen_cur)) if len(seen_cur) == 1 else None)
    strong = [c for c in cands if c["tier"] >= 3]
    if strong:
        top_tier = max(c["tier"] for c in strong)
        top = [c for c in strong if c["tier"] == top_tier]
        distinct = {(round(c["amount"], 2), c["currency"]) for c in top}
        lower = [c for c in strong if c["tier"] < top_tier and (round(c["amount"], 2), c["currency"]) not in distinct]
        if len(distinct) == 1:
            price = _price(top[0], "stated_total")
            if lower:
                tax = _tax_gap(sts, top[0], lower)
                price["other_totals"] = [_brief(c) for c in lower]
                if tax:
                    notes.append(f"Two totals are stated: '{top[0]['label'] or 'the total'}' "
                                 f"({top[0]['currency']} {top[0]['amount']:,.2f}) was used; the other "
                                 f"('{lower[0]['label']}', {lower[0]['amount']:,.2f}) differs by the tax the bid states.")
                else:
                    price["unclear"] = True
                    price["candidates"] = [_brief(top[0])] + [_brief(c) for c in lower]
                    notes.append("Total unclear: " + _both(price["candidates"]) + " Amber used the higher-ranked "
                                 f"label ('{top[0]['label']}'); please confirm which total is the price.")
            return price, notes
        # several different totals with the same weight: unclear, never picked silently
        pick = max(top, key=lambda c: c["amount"])
        price = _price(pick, "stated_total", unclear=True, candidates=[_brief(c) for c in top])
        cur = {c["currency"] for c in top}
        notes.append("Total unclear: " + _both(price["candidates"])
                     + (" They are in different currencies and no exchange rate is stated." if len(cur) > 1 else "")
                     + " Amber did not pick one silently: please confirm which is the price of the bid.")
        return price, notes
    weak = [c for c in cands if c["tier"] == 1]
    if weak:
        distinct = {(round(c["amount"], 2), c["currency"]) for c in weak}
        if len(distinct) == 1 or not items:
            price = _price(weak[0], "stated_price")
            if len(distinct) > 1:
                price["unclear"] = True
                price["candidates"] = [_brief(c) for c in weak]
                notes.append("Price unclear: " + _both(price["candidates"]) + " Amber took the first; please confirm.")
            return price, notes
    if items:
        cur = {c["currency"] for c in items}
        if len(cur) > 1:
            notes.append("No total is stated and the line items are in different currencies ("
                         + ", ".join(sorted(cur)) + "), so they are not added: there is no single price. "
                         "Ask the supplier for a total in one currency.")
            return None, notes
        total = round(sum(c["amount"] for c in items), 2)
        first = items[0]
        price = {"amount": total, "currency": first["currency"], "method": "sum_of_line_items", "label": None,
                 "derived": True, **_cite(first["st"]),
                 "line_items": [{"description": c["desc"], "amount": c["amount"], **_cite(c["st"])} for c in items]}
        notes.append(f"No total is stated: the price is the sum of {len(items)} line item(s), "
                     f"{first['currency']} {total:,.2f}. Please confirm it, and whether tax or freight is extra.")
        return price, notes
    anywhere = [(m["amount"], i, m) for i, st in enumerate(sts) if i not in skip and not _WEAK_NOT.search(_flat(st))
                for m in find_money(_flat(st)) or _money_in(st)]
    if anywhere:
        amount, i, m = max(anywhere, key=lambda c: c[0])
        others = [{"amount": a, "currency": mm["currency"], **_cite(sts[j])} for a, j, mm in anywhere if j != i]
        price = {"amount": amount, "currency": m["currency"], "method": "largest_amount", "label": None,
                 "unclear": True, **_cite(sts[i]), "candidates": [{"amount": amount, "currency": m["currency"],
                                                                   **_cite(sts[i])}] + others[:5]}
        notes.append("no 'total price' line: the largest amount in the bid was taken as the price. Please confirm it.")
        return price, notes
    return None, notes


def _both(cands: list[dict]) -> str:
    return "; ".join(f"{c['currency']} {c['amount']:,.2f} ({'p.' + str(c['page']) if not c.get('sheet') else 'sheet ' + c['sheet']}"
                     f": \"{c['quote'][:80]}\")" for c in cands[:4]) + "."


def _tax_gap(sts: list[dict], top: dict, lower: list[dict]) -> bool:
    """Do the two totals differ by an amount a tax line in the bid states (net + tax = gross)?"""
    gaps = {round(abs(top["amount"] - c["amount"]), 2) for c in lower}
    for st in sts:
        t = _flat(st)
        if _TAX.search(t):
            for m in find_money(t):
                if any(abs(m["amount"] - g) <= max(1.0, g * 0.001) for g in gaps):
                    return True
    return False

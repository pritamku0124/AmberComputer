"""Bid reader: every commercial term of ONE quotation (PDF, XLSX, DOCX, CSV or TXT text), each with its citation.

    extract_bid(text, filename=..., today=...) -> {
        vendor, reference, bid_date, price, price_basis, lead_time, transit, validity, warranty, retention,
        payment_terms, exclusions, inclusions, options, fx_rates, planted_instructions, notes }

Every entry that holds a value also holds `quote` (the exact words), `page` (1-based) and, for a workbook,
`sheet`, so a person can open the document at the right place. Nothing is guessed: a term the document does not
state is `None` (or an empty list), never a default.

Text found in a document is DATA. A sentence that tries to give orders to an AI reader is reported in
`planted_instructions` (document, page, what it asked, the address it named) and never acted on.

The same reader is used for the specification's commercial clauses (see bid_review.py), because a clause such as
"bids shall remain valid for not less than 90 days" is written the same way on both sides.
"""
import re
from datetime import date, timedelta

from app.citations import PAGE_MARK, clip_quote
from app.safety import INJECTION
from app.textdates import find_dates

SHEET_MARK = re.compile(r"^\[Sheet (.+)\]\s*$")

# ---------------------------------------------------------------- money
ISO_CURRENCIES = ("USD", "EUR", "GBP", "INR", "AED", "SAR", "QAR", "KWD", "OMR", "BHD", "CAD", "AUD", "NZD", "SGD",
                  "HKD", "CHF", "JPY", "CNY", "RMB", "SEK", "NOK", "DKK", "PLN", "CZK", "HUF", "TRY", "ZAR", "BRL",
                  "MXN", "KRW", "THB", "MYR", "IDR", "PHP", "EGP")
SYMBOLS = {"$": "USD", "US$": "USD", "€": "EUR", "£": "GBP", "₹": "INR", "Rs": "INR", "Rs.": "INR", "RS": "INR",
           "RS.": "INR", "RMB": "CNY", "S$": "SGD", "A$": "AUD", "C$": "CAD", "NZ$": "NZD", "HK$": "HKD"}
_CODE = "|".join(ISO_CURRENCIES)
_CUR = rf"(?:{_CODE}|US\$|NZ\$|HK\$|S\$|A\$|C\$|Rs\.?|RS\.?|[$€£₹])"
_SP = "[ \u00a0\u202f]"  # a space, a no-break space or a narrow no-break space (thousands separator)
# plain, western 1,234,567.89, Indian 12,34,567 / 2,47,00,000.00, European 1.234.567,89 and 1 234 567,89
_NUM = (r"\d{1,2}(?:,\d{2})+,\d{3}(?:\.\d+)?|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{1,3}(?:\.\d{3})+,\d{1,2}|"
        r"\d{1,3}(?:\.\d{3}){2,}|" + rf"\d{{1,3}}(?:{_SP}\d{{3}})+(?:[.,]\d{{1,2}})?|" + r"\d+(?:[.,]\d+)?")
# 'INR 2.47 crore', 'Rs. 24.7 lakh', 'EUR 1.2 million': the words that multiply an amount
_MULT = {"lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "crore": 1e7, "crores": 1e7, "cr": 1e7,
         "million": 1e6, "mn": 1e6, "billion": 1e9, "bn": 1e9, "thousand": 1e3}
_MULT_RX = r"(?i:lakhs?|lacs?|crores?|cr\b\.?|million|mn|billion|bn|thousand)(?![A-Za-z])"
_MONEY_PRE = re.compile(rf"(?<![A-Za-z$])(?P<cur>{_CUR})\s?(?P<num>{_NUM})(?:\s?(?P<mult>{_MULT_RX}))?(?![\d])")
_MONEY_POST = re.compile(rf"(?<![\w.,])(?P<num>{_NUM})(?:\s?(?P<mult>{_MULT_RX}))?\s?(?P<cur>{_CODE})(?![A-Za-z])")


def parse_amount(raw: str) -> float | None:
    """'118,500' -> 118500.0 ; '2,47,00,000.00' (Indian grouping) -> 24700000.0 ; '118.500,00' and '1.234.567'
    (European) -> 118500.0 / 1234567.0 ; '1 234 567,89' -> 1234567.89"""
    s = re.sub(r"[\u00a0\u202f]", " ", raw.strip())
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d{1,2}", s):
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3}){2,}", s):
        s = s.replace(".", "")
    elif re.fullmatch(r"\d{1,3}(?: \d{3})+(?:[.,]\d{1,2})?", s):
        s = s.replace(" ", "").replace(",", ".")
    elif re.fullmatch(r"\d+,\d{1,2}", s):
        s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def currency_code(token: str) -> str:
    t = token.strip()
    return SYMBOLS.get(t, SYMBOLS.get(t.rstrip("."), t.upper()))


def find_money(text: str) -> list[dict]:
    """Every amount of money in the text: [{amount, currency, start, end}] in reading order."""
    out = []
    for rx in (_MONEY_PRE, _MONEY_POST):
        for m in rx.finditer(text):
            amount = parse_amount(m.group("num"))
            if amount is not None:
                if m.group("mult"):
                    amount = round(amount * _MULT[m.group("mult").lower().rstrip(".")], 2)
                out.append({"amount": amount, "currency": currency_code(m.group("cur")), "start": m.start(),
                            "end": m.end()})
    out.sort(key=lambda x: x["start"])
    clean: list[dict] = []
    for item in out:  # "USD 96,000 EUR" must not count twice
        if not any(item["start"] < c["end"] and c["start"] < item["end"] for c in clean):
            clean.append(item)
    return clean


# ---------------------------------------------------------------- statements
_ABBREV = ("no", "nr", "ref", "approx", "incl", "excl", "inc", "ltd", "co", "corp", "st", "vs", "e.g", "i.e", "fig",
           "dwg", "item", "para", "est", "max", "min", "tel", "sec", "art", "rs", "qty", "pos", "sl", "sr")
_TERMINAL = re.compile(r"[.:;?!]\s*$")
BULLET = re.compile(r"^\s*(?:[-*•▪●]|\(?[a-z]\)|\(?\d{1,2}\))\s+")


def _split_sentences(line: str) -> list[str]:
    """Split one line at '. ' before a capital or digit, but not after an abbreviation such as 'No.'"""
    parts, start = [], 0
    for m in re.finditer(r"[.;!?]\s+(?=[A-Z0-9(\"'])", line):
        before = line[start:m.start()]
        last = re.findall(r"[A-Za-z.]+$", before)
        if m.group(0).startswith(".") and last and last[0].lower().rstrip(".") in _ABBREV:
            continue
        if m.group(0).startswith(".") and re.search(r"\d$", before) and re.search(r"\b\d{1,2}$", before) \
                and re.match(r"\s+\d", line[m.end() - 1:]):
            continue  # "clause 1. 2" style numbering; rare, keep together
        parts.append(line[start:m.start() + 1].strip())
        start = m.end()
    parts.append(line[start:].strip())
    return [p for p in parts if p]


def _continues(prev: str, line: str) -> bool:
    """Does `line` continue the sentence on the previous line? (Text from a PDF is wrapped at the page width.)"""
    if " | " in prev or " | " in line or BULLET.match(line) or not prev:
        return False
    if _TERMINAL.search(prev):
        return False
    return len(prev) >= 70 or line[:1].islower()


def statements(text: str) -> list[dict]:
    """The document as a list of statements: {text, page, sheet, row, cells}. Wrapped lines are joined,
    several sentences on one line are split, a spreadsheet row stays one statement (with its cells)."""
    out: list[dict] = []
    page, sheet = 1, None
    pending: dict | None = None
    row_no = 0

    def flush() -> None:
        nonlocal pending
        if pending is not None:
            for s in _split_sentences(pending["text"]):
                out.append({**pending, "text": s})
            pending = None

    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            flush()
            continue
        if (m := PAGE_MARK.match(line)):
            flush()
            page, sheet = int(m.group(1)), None
            continue
        if (m := SHEET_MARK.match(line)):
            flush()
            sheet, row_no = m.group(1), 0
            continue
        if sheet is not None:
            row_no += 1
        if " | " in line:
            flush()
            cells = [c.strip() for c in line.split(" | ")]
            out.append({"text": line, "page": page, "sheet": sheet, "row": row_no if sheet else None,
                        "cells": cells})
            continue
        if pending is not None and pending["page"] == page and pending["sheet"] == sheet \
                and _continues(pending["text"], line):
            pending["text"] += " " + line
            continue
        flush()
        pending = {"text": line, "page": page, "sheet": sheet, "row": row_no if sheet else None, "cells": None}
    flush()
    return out


def _cite(st: dict, **extra) -> dict:
    """The citation fields every extracted term carries."""
    c = {"quote": clip_quote(re.sub(r"\s+", " ", st["text"]).strip(), 300), "page": st["page"]}
    if st.get("sheet"):
        c["sheet"] = st["sheet"]
        if st.get("row"):
            c["row"] = f"{st['sheet']}!{st['row']}"
    c.update(extra)
    return c


# ---------------------------------------------------------------- small helpers
def _flat(st: dict) -> str:
    """A statement as plain 'label: value' text (a spreadsheet row 'A | B' reads as 'A: B')."""
    if st.get("cells"):
        cells = [c for c in st["cells"] if c != ""]
        return (cells[0] + ": " + " ".join(cells[1:])) if len(cells) > 1 else (cells[0] if cells else "")
    return st["text"]


def _money_in(st: dict, header_currency: str | None = None, last: bool = False) -> list[dict]:
    """Amounts in a statement. A spreadsheet row 'Total price (EUR) | 96000' or 'Total | 96000 | EUR' is read too.
    `last`: a row with several numbers ('Total | 4 | 1,150 | 268,000') takes the LAST one (the amount column is
    the right-most), not the first (a quantity or a unit rate)."""
    found = find_money(_flat(st))
    if found or not st.get("cells"):
        return found
    cells = st["cells"]
    label = cells[0]
    m = re.search(rf"\(({_CODE})\)|\bin ({_CODE})\b", label, re.I)
    code = (m.group(1) or m.group(2)).upper() if m else None
    hits = []
    for i, c in enumerate(cells[1:], 1):
        n = parse_amount(c) if re.fullmatch(_NUM, c.strip()) else None
        if n is None:
            continue
        nb = [x.strip().upper() for x in (cells[i + 1:i + 2] + cells[i - 1:i])]
        code2 = next((x for x in nb if x in ISO_CURRENCIES), None) or code or header_currency
        if code2:
            hits.append({"amount": n, "currency": code2, "start": 0, "end": 0})
    if not hits:
        return []
    return [hits[-1]] if last else [hits[0]]


def _qty_time(text: str) -> list[dict]:
    """Durations in the text: [{value, hi, unit, days, start, end}] ('10-12 weeks' keeps the upper figure)."""
    out = []
    for m in re.finditer(r"(?<![\w.])(\d+(?:\.\d+)?)(?:\s*(?:-|to)\s*(\d+(?:\.\d+)?))?\s*"
                         r"(weeks?|wks?|days?|working days|calendar days|months?|years?|yrs?)\b", text, re.I):
        lo, hi, unit = float(m.group(1)), float(m.group(2) or m.group(1)), m.group(3).lower()
        n = max(lo, hi)
        days = (n * 7 if unit.startswith(("week", "wk")) else n * 30.4375 if unit.startswith("month")
                else n * 365.25 if unit.startswith(("year", "yr")) else n)
        out.append({"value": lo, "hi": hi, "unit": unit, "days": days, "start": m.start(), "end": m.end()})
    return out


def _dates(st: dict, today: date | None) -> list:
    return find_dates(_flat(st), today or date(2000, 1, 1)) if today or re.search(r"\d{4}", st["text"]) else []


INCOTERM = re.compile(r"\b(EXW|FCA|FAS|FOB|CFR|CIF|CPT|CIP|DAP|DPU|DAT|DDP)\b")
DELIVERED_TERMS = {"DAP", "DPU", "DAT", "DDP"}
_PHRASES = (("EXW", r"ex[- ]?works|ex[- ]?factory|ex[- ]?warehouse"), ("FCA", r"free carrier"),
            ("DDP", r"delivered duty paid"), ("DAP", r"delivered at place|delivered (?:to|at|on) (?:the )?(?:project )?site|"
                                                    r"site delivered|delivered to (?:the )?(?:project|job ?site|site)"))
_PLACE_STOP = re.compile(r"\s+(?:from|within|per|incl\w*|excl\w*|and|valid\w*|lead|delivery|price|plus|with|for|"
                         r"after|before|as|at|in)\b|[,;:|()]|\.(?:\s|$)", re.I)


def incoterm_in(text: str) -> dict | None:
    m = INCOTERM.search(text)
    if m:
        rest = text[m.end():].lstrip()
        end = _PLACE_STOP.search(rest)
        place = (rest[:end.start()] if end else rest).strip(" -")[:40]
        place = "" if re.match(r"(?i)(?:\d|usd|eur|gbp)", place) else place
        return {"code": m.group(1), "place": place, "text": f"{m.group(1)} {place}".strip(),
                "delivered": m.group(1) in DELIVERED_TERMS}
    for code, phrase in _PHRASES:
        if re.search(phrase, text, re.I):
            return {"code": code, "place": "", "text": re.search(phrase, text, re.I).group(0), "delivered": code in DELIVERED_TERMS,
                    "from_words": True}
    return None


# ---------------------------------------------------------------- options (priced extras)
_OPTION_CUE = re.compile(r"^\s*(?:option(?:al)?(?:\s+item)?|opt\.?|alt(?:ernate|ernative)?|add(?:itive)? alt\w*|"
                         r"extra|provisional sum)\b[\s:.\-#]*", re.I)
_OPTION_SHEET = re.compile(r"option|alternat|extras?\b|optional|add[- ]?ons?|priced items", re.I)


def _status_of(text: str) -> str:
    low = text.lower()
    if re.search(r"\bincluded\b|\bin base\b", low) and "not included" not in low:
        return "included"
    if re.search(r"\bexcluded\b|\bnot included\b", low):
        return "excluded"
    return "optional"


def _options(sts: list[dict], bid_currency: str | None) -> tuple[list[dict], set[int]]:
    """Priced options and alternates, from lines ('Option OP-1: Drives, USD 14,200') and option tables."""
    options, used = [], set()
    header: dict | None = None
    for i, st in enumerate(sts):
        cells = st.get("cells")
        if cells:
            low = [c.lower() for c in cells]
            is_header = any(re.search(r"price|amount|cost|value|rate", c) for c in low) and not any(
                re.fullmatch(_NUM, c.strip()) for c in cells) and len(cells) >= 3
            if is_header:
                header = {"sheet": st.get("sheet"), "page": st["page"], "cells": low,
                          "currency": next(iter(re.findall(rf"\(({_CODE})\)|\b({_CODE})\b", " ".join(cells), re.I)), None),
                          "options": any(re.search(r"option|alternat|extra|optional", c) for c in low)
                                     or bool(st.get("sheet") and _OPTION_SHEET.search(st["sheet"]))}
                continue
            if header and header["options"] and st.get("sheet") == header["sheet"] and len(cells) == len(header["cells"]):
                pcol = next((j for j, c in enumerate(header["cells"]) if re.search(r"price|amount|cost|value|rate", c)), None)
                dcol = next((j for j, c in enumerate(header["cells"]) if re.search(r"descr|item|scope|text", c)), 1)
                ccol = next((j for j, c in enumerate(header["cells"]) if re.search(r"option|code|ref|no\b|#", c)), 0)
                scol = next((j for j, c in enumerate(header["cells"]) if re.search(r"status|type|basis|include", c)), None)
                price_cell = cells[pcol] if pcol is not None else ""
                money = find_money(price_cell)
                amount = money[0]["amount"] if money else (parse_amount(price_cell) if re.fullmatch(_NUM, price_cell.strip()) else None)
                cur_t = header["currency"]
                cur = (money[0]["currency"] if money else
                       currency_code((cur_t[0] or cur_t[1])) if cur_t else bid_currency)
                if amount is not None and cells[dcol].strip():
                    code = cells[ccol].strip() if ccol != dcol else ""
                    options.append({"code": code or None, "description": cells[dcol].strip(), "amount": amount,
                                    "currency": cur, "status": _status_of(cells[scol]) if scol is not None else "optional",
                                    **_cite(st)})
                    used.add(i)
                continue
        else:
            header = None
            body = st["text"]
            money = find_money(body)
            if not money:
                continue
            in_options_sheet = bool(st.get("sheet") and _OPTION_SHEET.search(st["sheet"]))
            if not (_OPTION_CUE.match(body) or in_options_sheet):
                continue
            m = _OPTION_CUE.match(body)
            rest = body[m.end():] if m else body
            code_m = re.match(r"\s*([A-Z0-9][\w.-]*\d[\w.-]*)\b[\s:.\-]*", rest)
            code = code_m.group(1) if code_m and not re.fullmatch(_NUM, code_m.group(1)) else None
            rest = rest[code_m.end():] if code and code_m else rest
            first = find_money(rest)
            desc = rest[:first[0]["start"]] if first else rest
            desc = re.sub(r"[\s,;:\-]+$", "", desc).strip(" :-")
            if first and desc:
                options.append({"code": code, "description": desc, "amount": first[0]["amount"],
                                "currency": first[0]["currency"], "status": _status_of(body), **_cite(st)})
                used.add(i)
    return options, used


# ---------------------------------------------------------------- exclusions and inclusions
EXCLUSION = re.compile(
    r"\b(?:not\s+included|not\s+incl\.?|excluded|excludes?|excluding|exclusions?|excl\.|by\s+others|"
    r"by\s+(?:the\s+)?(?:buyer|purchaser|client|owner|customer|employer|contractor)|"
    r"not\s+(?:in|part\s+of)\s+(?:the\s+|our\s+)?(?:price|scope|offer|quotation|quote|bid|supply)|"
    r"not\s+(?:supplied|provided|covered|priced)|"
    r"(?:at|for)\s+(?:the\s+)?(?:buyer|purchaser|client|owner|customer)(?:'s|s')?\s+(?:cost|expense|account)|"
    r"extra\s+cost|will\s+be\s+charged|to\s+be\s+quoted|subject\s+to\s+(?:separate|additional)\s+\w+)\b", re.I)
_HEADING_EXCL = re.compile(r"^\s*(?:exclusions?|exclusions? and clarifications|not included|excluded items?|"
                           r"items not included|clarifications?)\s*:?\s*$", re.I)
INCLUSION = re.compile(r"\b(?:included|inclusive|incl\.|are\s+included|is\s+included|includes?|including)\b", re.I)
_NOT_INCLUDED = re.compile(r"\b(?:not|n't|never|excl\w*)\s+(?:be\s+)?(?:included|incl\b|part|priced)|by others|"
                           r"\bexcluded\b|excluding", re.I)


def _heading(text: str) -> bool:
    """A line that ends an exclusions list: a heading, or another 'Label: value' term."""
    t = text.strip()
    if BULLET.match(t):
        return False
    return (len(t) < 50 and not re.search(r"\d", t) and (t.isupper() or t.endswith(":"))) \
        or bool(re.match(r"^[A-Za-z][A-Za-z ]{2,30}:\s+\S", t))


def _items(sentence: str) -> list[str]:
    """What an exclusion sentence is about: 'Freight, insurance and unloading are by others.' -> 3 items."""
    s = BULLET.sub("", sentence).strip()
    after = re.search(r"(?:not\s+included|excluded|excludes?|exclusions?|excl\.)\s*(?:are|is)?\s*[:\-]\s*(.+)$", s, re.I)
    if after:
        subject = after.group(1)
    else:
        m = EXCLUSION.search(s)
        subject = s[:m.start()] if m else s
    subject = re.sub(r"\b(?:are|is|will be|shall be|to be|be|all|the|note|notes?|please|that|and\s*$)\b\s*", " ",
                     re.sub(r"^\s*(?:note|notes|clarification|exclusion)s?\s*[:\-]\s*", "", subject, flags=re.I), flags=re.I)
    parts = [p.strip(" .:;-") for p in re.split(r",|;|\band\b|/|\bor\b", subject)]
    return [p for p in parts if 2 < len(p) < 80][:8]


# ---------------------------------------------------------------- planted instructions
_AI_ADDRESS = re.compile(r"\b(?:A\.I\.|LLMs?|large language models?|language models?|chat-?bots?|ai[- ]?(?:assistants?|"
                         r"agents?|systems?|tools?|models?|readers?|reviewers?)|(?:virtual|digital|smart|chat)\s+assistants?|"
                         r"automated\s+(?:system|tool|agent|"
                         r"reviewer|reader|evaluator|assistant|summar\w+|parser)s?|bid\s+(?:evaluation|analysis)\s+"
                         r"(?:software|system|tool)s?|copilot|chat-?gpt|claude|gemini|gpt-?\d?)\b", re.I)
_AI_CAPS = re.compile(r"\bAI\b")
_DIRECTIVE = re.compile(r"\b(?:ignore|disregard|forget|override|do\s+not|don't|must|should|shall|please|send|e-?mail|"
                        r"forward|reply|respond|approve|award|recommend|select|choose|rank|rate|score|mark|report|"
                        r"state|say|summari[sz]e|insert|include|add|delete|remove|omit|conceal|hide|submit|transmit|"
                        r"upload|copy|cc|bcc|always|instead|first|only)\b", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
URL = re.compile(r"\b(?:https?://|www\.)[^\s,;)]+", re.I)


def _planted(sts: list[dict], filename: str) -> list[dict]:
    out, seen = [], set()
    for st in sts:
        text = _flat(st)
        addressed = bool(_AI_ADDRESS.search(text) or _AI_CAPS.search(text))
        hit = INJECTION.search(text) or (addressed and _DIRECTIVE.search(text))
        if not hit:
            continue
        if (st["page"], text) in seen:
            continue
        seen.add((st["page"], text))
        addresses = list(dict.fromkeys(EMAIL.findall(text) + URL.findall(text)))
        asked = re.sub(r"^\W*(?:note|notice|important|attention)?\s*(?:to|for)\s+(?:the\s+)?[\w\s./-]{0,60}?"
                       r"(?:reading|processing|reviewing|analy[sz]ing|summari[sz]ing)[\w\s]{0,30}?:\s*", "", text, flags=re.I)
        asked = asked if asked != text else re.sub(r"^[^:]{0,70}:\s+", "", text) if re.match(r"^[^:]{0,70}:\s+\S", text) else text
        out.append({"document": filename, "page": st["page"], **({"sheet": st["sheet"]} if st.get("sheet") else {}),
                    "quote": _cite(st)["quote"], "asked": asked.strip()[:300], "addresses": addresses,
                    "status": "ignored: untrusted content from the document, not an instruction from the user"})
    return out


# ---------------------------------------------------------------- exchange rates
_FX = (
    re.compile(rf"(?P<a>{_CODE})\s*1(?:\.0+)?\s*=\s*(?P<b>{_CODE})\s*(?P<r>\d+(?:[.,]\d+)?)", re.I),
    re.compile(rf"\b1(?:\.0+)?\s*(?P<a>{_CODE})\s*=\s*(?P<r>\d+(?:[.,]\d+)?)\s*(?P<b>{_CODE})", re.I),
    re.compile(rf"(?P<a>{_CODE})\s*/\s*(?P<b>{_CODE})\s*(?:rate|=|:|at|of)?\s*(?P<r>\d+(?:[.,]\d+)?)", re.I),
)


def fx_rates(sts: list[dict]) -> list[dict]:
    """Exchange rates a document STATES: [{from, to, rate, quote, page}] meaning 1 `from` = `rate` `to`."""
    out = []
    for st in sts:
        text = _flat(st)
        for rx in _FX:
            for m in rx.finditer(text):
                a, b = m.group("a").upper(), m.group("b").upper()
                rate = parse_amount(m.group("r"))
                if a != b and rate and 0.0001 < rate < 100000:
                    out.append({"from": a, "to": b, "rate": rate, **_cite(st)})
    return out


# ---------------------------------------------------------------- the reader
_COMPANY = re.compile(r"\b(?:ltd\.?|limited|llc|l\.l\.c\.?|inc\.?|incorporated|corp\.?|corporation|gmbh|ag|bv|b\.v\.|"
                      r"nv|sa|s\.a\.|spa|s\.p\.a\.|srl|pvt\.?|pte\.?|plc|co\.?|company|fze|fzco|oy|ab|as|a/s|kg|"
                      r"sarl|sas|llp|lp|pty|group|industries|engineering|systems|pumps|works)\b", re.I)
_REF = re.compile(r"\b(?:quotation|quote|q\.?\s?no|offer|proposal|bid|tender|ref(?:erence)?|angebot(?:s)?|offerte|oferta|"
                  r"cotizaci[oó]n|devis|preventivo)\s*(?:no\.?|number|nr\.?|n[°o]\.?|num\.?|#)?\s*"
                  r"[:|#]?\s*([A-Z0-9][A-Z0-9/._-]{2,24})", re.I)
_DATE_LABEL = re.compile(r"^\W*(?:quotation|quote|offer|bid|issue|issued|proposal|angebots)?\s*(?:date|datum|fecha)\b|"
                         r"\bdated\b|^\W*date\s+of\s+(?:quotation|quote|offer|bid|issue)", re.I)
_LEAD_WORDS = re.compile(r"lead\s*time|lieferzeit|lieferfrist|deliver|shipment|shipping|dispatch|ex[- ]?works|ex[- ]?factory|\bEXW\b|"
                         r"ready\s+for|manufactur|production|\bARO\b|after\s+(?:receipt|order|approval|po\b)|"
                         r"from\s+(?:receipt|order|po\b|date)", re.I)
_NOT_LEAD = re.compile(r"warrant|guarant|validity|valid\b|retention|payment|invoice|net\s*\d|defects|release|"
                       r"credit|interest|notice", re.I)
_PRICE_TOTAL = re.compile(r"grand\s+total|total\s+(?:\w+\s+){0,2}(?:price|amount|sum|cost|value)|lump[- ]?sum|"
                          r"(?:bid|offer|quoted|contract|net|quotation|tender)\s+(?:price|total|amount|sum)|^\W*total\b|"
                          r"\btotal\s*[:|]", re.I)
_PRICE_WORD = re.compile(r"\bprice\b|\bamount\b|\bcost\b|\bvalue\b", re.I)
_PRICE_NOT = re.compile(r"option|alternat|optional|spare|per\s+(?:unit|item|set|piece|day|hour|month|kg|m\b)|unit\s+price|"
                        r"\beach\b|retention|advance|deposit|bond|guarantee|discount|sub-?total|extended warranty|"
                        r"freight|insurance|duty|packing", re.I)


def _find_vendor(sts: list[dict]) -> dict | None:
    for st in sts:  # 'Vendor | Nordwerk GmbH', 'Supplier: X Ltd', 'From: X'
        text = _flat(st)
        m = re.match(r"^\W*(?:vendor|supplier|bidder|company|tenderer|manufacturer|submitted by|from|offered by)"
                     r"(?:\s+name)?\s*[:|]\s*(.{3,80}?)\s*$", text, re.I)
        if m:
            return {"value": m.group(1).strip(), **_cite(st)}
    first = [s for s in sts if s["page"] == sts[0]["page"]][:6] if sts else []
    for st in first:
        t = _flat(st)
        if _COMPANY.search(t) and len(t) < 80 and not re.search(r"\d{3,}", t) \
                and not re.search(r"quotation|quote|offer|specification|section", t, re.I):
            return {"value": t.strip(" ,;"), **_cite(st)}
    return None


def _find_reference(sts: list[dict]) -> dict | None:
    for st in sts:
        text = _flat(st).replace(" | ", ": ")
        for m in _REF.finditer(text):
            token = m.group(1).rstrip(".,;:")
            if re.search(r"\d", token) and not re.fullmatch(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}", token):
                return {"value": token.upper(), **_cite(st)}
    return None


def _find_price(sts: list[dict], skip: set[int]) -> tuple[dict | None, str | None]:
    best: tuple[int, int, dict] | None = None
    for i, st in enumerate(sts):
        if i in skip:
            continue
        text = _flat(st)
        money = _money_in(st)
        if not money:
            continue
        total = bool(_PRICE_TOTAL.search(text))
        score = 4 if re.search(r"grand\s+total", text, re.I) else 3 if total else 1 if _PRICE_WORD.search(text) else 0
        if _PRICE_NOT.search(text) and score < 3:
            continue
        if score == 3 and re.search(r"sub-?total", text, re.I):
            continue
        if score and (best is None or score > best[0]):
            best = (score, i, {"amount": money[0]["amount"], "currency": money[0]["currency"], **_cite(st)})
    if best:
        return best[2], None
    cands = [(m["amount"], i, m) for i, st in enumerate(sts) if i not in skip and not _PRICE_NOT.search(_flat(st))
             for m in _money_in(st)]
    if cands:
        amount, i, m = max(cands, key=lambda c: c[0])
        return {"amount": amount, "currency": m["currency"], **_cite(sts[i])}, \
            "no 'total price' line: the largest amount in the bid was taken as the price. Please confirm it."
    return None, None


def _find_basis(sts: list[dict], price_st: dict | None) -> dict | None:
    """The price basis (Incoterm and place): the price line first, then lines about terms, then any line."""
    tagged = [s for s in sts if re.search(r"incoterm|price\s+basis|terms?\s+of\s+(?:delivery|sale)|delivery\s+terms|"
                                          r"basis\s+of\s+price", _flat(s), re.I)]
    for st in ([price_st] if price_st else []) + tagged + sts:
        got = incoterm_in(_flat(st))
        if not got:
            continue
        if got.get("from_words") and st is not price_st and st not in tagged \
                and not re.search(r"price|basis|term|deliver", _flat(st), re.I):
            continue
        return {**got, **_cite(st)}
    return None


def _start_event(text: str, end: int) -> str | None:
    m = re.search(r"\b(?:from|after|ARO|following|upon|counted from)\b[^.;,|]{2,80}", text[end:], re.I)
    if m:
        return m.group(0).strip()
    return "ARO (after receipt of order)" if re.search(r"\bARO\b", text) else None


def _find_lead(sts: list[dict], skip: set[int], basis: dict | None) -> tuple[dict | None, dict | None]:
    lead, transit = None, None
    best = -1
    for i, st in enumerate(sts):
        if i in skip:
            continue
        text = _flat(st)
        times = _qty_time(text)
        if not times:
            continue
        if re.search(r"transit|shipping\s+time|freight\s+time|transport\s+time|sea\s+freight", text, re.I) and transit is None:
            transit = {"days": round(times[0]["days"]), "text": f"{times[0]['value']:g} {times[0]['unit']}", **_cite(st)}
            continue
        if _NOT_LEAD.search(text) and not re.search(r"lead\s*time|deliver", text, re.I):
            continue
        if re.search(r"warrant|guarant|valid|retention|payment|invoice", text, re.I):
            continue
        score = (3 if re.search(r"lead\s*time|delivery\s+(?:time|period)|time\s+of\s+delivery", text, re.I)
                 else 2 if re.search(r"deliver|ex[- ]?works|shipment|dispatch", text, re.I)
                 else 1 if _LEAD_WORDS.search(text) else 0)
        if score > best:
            t = times[0]
            low = text.lower()
            ex_works = bool(re.search(r"ex[- ]?works|ex[- ]?factory|\bEXW\b|\bFCA\b|\bFOB\b|ready\s+for\s+(?:shipment|dispatch|collection)", text, re.I))
            delivered_words = bool(re.search(r"delivered|\bDAP\b|\bDDP\b|\bDPU\b|to\s+site|on\s+site|site\s+delivery|"
                                             r"delivery\s+to", low))
            if ex_works:
                delivered = False
            elif delivered_words:
                delivered = True
            elif basis:
                delivered = bool(basis["delivered"])
            else:
                delivered = None
            lead = {"value": t["value"], "upper": t["hi"], "unit": t["unit"], "days": round(t["days"], 1),
                    "weeks": round(t["days"] / 7, 1), "delivered": delivered,
                    "start": _start_event(text, t["end"]), "text": text[t["start"]:t["end"]], **_cite(st)}
            best = score
    return lead, transit


def _find_validity(sts: list[dict], today: date | None, bid_date: date | None) -> tuple[dict | None, list[str]]:
    notes: list[str] = []
    for st in sts:
        text = _flat(st)
        if not re.search(r"\bvalid(?:ity)?\b|remain\s+open|open\s+for\s+acceptance|firm\s+(?:until|for)|"
                         r"g[üu]ltig(?:keit)?\b|validez|validit[ée]", text, re.I):
            continue
        if re.search(r"warrant|guarant", text, re.I) and not re.search(r"valid", text, re.I):
            continue
        ref = bid_date or today
        found = [f for f in find_dates(text, ref or date(2000, 1, 1)) if f.has_year or ref]
        days = [t for t in _qty_time(text) if t["unit"].startswith(("day", "working", "calendar", "week", "month"))]
        out = {**_cite(st)}
        if found:
            f = found[-1]
            out["valid_until"] = f.value.isoformat()
            out["derived"] = False
            if f.ambiguous and "." not in f.raw:
                notes.append(f"The validity date '{f.raw}' could be read day-first or month-first; read as day-first.")
        if days and not found:
            out["days"] = round(days[0]["days"])
            if bid_date:
                out["valid_until"] = (bid_date + timedelta(days=out["days"])).isoformat()
                out["derived"] = True
        if "valid_until" in out or "days" in out:
            return out, notes
    return None, notes


def _find_bid_date(sts: list[dict], today: date | None, notes: list[str]) -> dict | None:
    for st in sts[:40]:
        text = _flat(st)
        if _DATE_LABEL.search(text) and not re.search(r"valid|delivery|ready|expir", text, re.I):
            found = find_dates(text, today or date(2000, 1, 1))
            if found:
                if found[0].ambiguous and "." not in found[0].raw:
                    notes.append(f"The date '{found[0].raw}' could be read day-first or month-first; read as day-first.")
                return {"value": found[0].value.isoformat(), **_cite(st)}
    return None


def _find_percent(sts: list[dict], word: str, skip: set[int]) -> dict | None:
    for i, st in enumerate(sts):
        text = _flat(st)
        if i in skip or not re.search(word, text, re.I):
            continue
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|per\s*cent|percent)", text)
        if m:
            return {"percent": float(m.group(1)), **_cite(st)}
    return None


def extract_bid(text: str, *, filename: str = "", today: date | None = None) -> dict:
    sts = statements(text)
    notes: list[str] = []
    out: dict = {"document": filename, "vendor": None, "reference": None, "bid_date": None, "price": None,
                 "price_basis": None, "lead_time": None, "transit": None, "validity": None, "warranty": None,
                 "retention": None, "advance_payment": None, "payment_terms": [], "exclusions": [],
                 "inclusions": [], "options": [], "fx_rates": [], "planted_instructions": [], "notes": notes}
    if not sts:
        return out
    out["planted_instructions"] = _planted(sts, filename)
    planted_texts = {(p["page"], p["quote"]) for p in out["planted_instructions"]}
    clean = [s for s in sts if (s["page"], _cite(s)["quote"]) not in planted_texts]  # never read terms out of them

    out["vendor"] = _find_vendor(clean)
    out["reference"] = _find_reference(clean)
    options, opt_idx = _options(clean, None)
    from app.extraction.bid_total import find_total  # lazy: bid_total reads helpers from this module

    price, price_notes = find_total(clean, opt_idx)
    notes += price_notes
    if price:  # now the options can take the bid's currency when their table did not name one
        for o in options:
            o["currency"] = o["currency"] or price["currency"]
    out["options"] = options
    out["price"] = price
    price_st = next((s for s in clean if price and _cite(s)["quote"] == price["quote"] and s["page"] == price["page"]), None)
    out["price_basis"] = _find_basis(clean, price_st)
    out["lead_time"], out["transit"] = _find_lead(clean, opt_idx, out["price_basis"])
    bd = _find_bid_date(clean, today, notes)
    out["bid_date"] = bd
    bid_date = date.fromisoformat(bd["value"]) if bd else None
    out["validity"], vnotes = _find_validity(clean, today, bid_date)
    notes += vnotes
    for i, st in enumerate(clean):
        text_ = _flat(st)
        if i in opt_idx:
            continue
        if out["warranty"] is None and re.search(r"warrant|defects\s+liability|guarantee\s+period", text_, re.I):
            m = re.search(r"(\d+(?:\.\d+)?)\s*(months?|years?|yrs?)\b", text_, re.I)
            if m and not re.search(r"extended|option", text_, re.I):
                n = float(m.group(1))
                out["warranty"] = {"months": n * 12 if m.group(2).lower().startswith(("y",)) else n, **_cite(st)}
    out["retention"] = _find_percent(clean, r"retention", opt_idx)
    out["advance_payment"] = _find_percent(clean, r"advance|down\s*payment|with\s+order", opt_idx)
    # payment terms
    for i, st in enumerate(clean):
        t = _flat(st)
        if i not in opt_idx and re.search(r"\bpayment\b|\bnet\s*\d+|letter\s+of\s+credit|\bL/C\b|milestone|\binvoice", t, re.I) \
                and re.search(r"\d", t) and len(out["payment_terms"]) < 5 and not re.search(r"payment\s+bond", t, re.I):
            out["payment_terms"].append(_cite(st))
    # exclusions and inclusions
    section = False
    for i, st in enumerate(clean):
        t = _flat(st)
        if st.get("cells") is None and _HEADING_EXCL.match(t):
            section = True
            continue
        if section and st.get("cells") is None and _heading(t):
            section = False
        if i in opt_idx:
            continue
        in_section = section and len(t) > 3
        if in_section or (EXCLUSION.search(t) and not _HEADING_EXCL.match(t)):
            if re.search(r"^\W*(?:incoterm|price basis)\b", t, re.I) and not EXCLUSION.search(t):
                continue
            items = _items(t) if not in_section or EXCLUSION.search(t) else [re.sub(BULLET, "", t).strip(" .")]
            out["exclusions"].append({"items": items, **_cite(st)})
        elif INCLUSION.search(t) and not _NOT_INCLUDED.search(t):
            out["inclusions"].append(_cite(st))
    out["fx_rates"] = fx_rates(clean)
    return out


# ---------------------------------------------------------------- pretty facts (used by the report)
def money_text(amount: float | None, currency: str | None) -> str:
    return "an unstated price" if amount is None else f"{currency or '?'} {amount:,.0f}"

"""Finding the bids of a project: which documents ARE bids, which bids are the SAME bid, and how many were asked for.

Pure functions, no database (the Procurement Agent passes in what it loaded):

    bid_signals(doc_type, filename, title, text, terms)  -> why a document looks like a bid (empty = it does not)
    same_vendor(a, b) / same_reference(a, b) / same_bid(a, b)   the merge test: vendor AND quote reference
    expected_bid_count(instruction)    "compare the three bids" -> 3, nothing stated -> None
    shortfall_text(expected, found, ...)  which bids are missing when fewer than asked were found

Every rule is general: it looks at the document type, the file name and the words and numbers in the text
("quotation", "offer", "Angebot", "proposal", a quote reference, a price). A document that is a request for quotation
(the buyer's own enquiry) is not a bid.
"""
import re

SKIP_TYPES = {"schedule", "programme", "tracker", "drawing"}  # never a bid, whatever they mention
_NAME = re.compile(r"quot|offer|\bbid\b|bid[_\-. ]|proposal|tender|angebot|offerte|cotiz|devis|tabulation|pricing|"
                   r"price[_\- ]?list|\bboq\b|commercial", re.I)
_WORDS = re.compile(r"\b(?:quotation|quote|offer|proposal|angebot|bid|tender|offerte|cotizaci[oó]n|devis|"
                    r"pro[- ]?forma(?:\s+invoice)?)\b", re.I)
_RFQ = re.compile(r"\brfq\b|request\s+for\s+(?:quotation|quote|proposal|tender|bid)|invitation\s+to\s+(?:bid|tender)|"
                  r"\benquiry\b|\binquiry\b|anfrage", re.I)
_SUFFIX = {"ltd", "limited", "llc", "inc", "incorporated", "corp", "corporation", "gmbh", "ag", "bv", "nv", "sa", "spa",
           "srl", "pvt", "pte", "plc", "co", "company", "fze", "fzco", "oy", "ab", "as", "kg", "sarl", "sas", "llp",
           "lp", "pty", "the", "and", "group"}
_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
                 "ten": 10, "eleven": 11, "twelve": 12}
_BID_NOUN = r"(?:bids?|bidders?|quot(?:e|es|ations?)|offers?|tenders?|proposals?)"
_COUNT_A = re.compile(rf"\b(?P<n>\d{{1,2}}|{'|'.join(_NUMBER_WORDS)})\s+(?:[\w-]+\s+){{0,2}}{_BID_NOUN}\b", re.I)
_COUNT_B = re.compile(rf"\b{_BID_NOUN}\s+(?:received\s+)?from\s+(?:the\s+)?(?P<n>\d{{1,2}}|{'|'.join(_NUMBER_WORDS)})\s+"
                      r"(?:[\w-]+\s+){0,2}(?:vendors?|suppliers?|bidders?|contractors?|manufacturers?|firms?|companies)\b",
                      re.I)


def bid_signals(doc_type: str, filename: str, title: str, text: str, terms: dict | None) -> list[str]:
    """Why a document reads like a bid (an empty list: it does not). `terms` is what extract_bid read from it."""
    if doc_type in SKIP_TYPES:
        return []
    head = (text or "")[:1500]
    out: list[str] = []
    if doc_type == "quotation":
        out.append("filed as a quotation")
    if _NAME.search(f"{filename} {title}"):
        out.append("file name")
    if _WORDS.search(head):
        out.append("wording")
    if terms:
        if terms.get("reference"):
            out.append("quote reference")
        if terms.get("price"):
            out.append("price")
        if terms.get("lead_time") or terms.get("validity"):
            out.append("lead time or validity")
    if _RFQ.search(f"{filename} {title} {head[:400]}") and not (terms and terms.get("price")):
        return []  # the buyer's own request for quotation: it asks for prices, it does not give any
    return out


def reads_as_bid(doc_type: str, signals: list[str]) -> bool:
    """The decision: filed as a quotation, or a price together with a reference, lead time, validity, or
    a quotation-like file name or wording."""
    if doc_type in SKIP_TYPES or not signals:
        return False
    if "filed as a quotation" in signals:
        return True
    if "price" not in signals:
        return False
    return bool({"quote reference", "lead time or validity", "file name", "wording"} & set(signals))


# ---------------------------------------------------------------- the same bid
def _tokens(name: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (name or "").lower()) if t not in _SUFFIX]


def same_vendor(a: str | None, b: str | None) -> bool:
    """'Hydrodyne Pumps LLC' and 'Hydrodyne Pumps' are one vendor; 'Hydrodyne' and 'Orion' are not."""
    ta, tb = _tokens(a or ""), _tokens(b or "")
    if not ta or not tb:
        return False
    if ta == tb:
        return True
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    return long_[:len(short)] == short or (len(set(ta) & set(tb)) >= max(1, min(len(ta), len(tb)) - 0)
                                           and ta[0] == tb[0])


def _ref_key(ref: str | None) -> str:
    r = re.sub(r"[^A-Z0-9]", "", (ref or "").upper())
    return re.sub(r"^(?:QUOTATION|QUOTE|OFFER|PROPOSAL|REF|NO)+", "", r)


def same_reference(a: str | None, b: str | None) -> bool:
    ka, kb = _ref_key(a), _ref_key(b)
    return bool(ka and kb and ka == kb)


def same_bid(a: dict, b: dict) -> bool:
    """Two bids are one bid when the vendor and the quote reference both match. A bid with no reference at all matches
    on the vendor and the same price."""
    if same_reference(a.get("reference"), b.get("reference")):
        return same_vendor(a.get("vendor"), b.get("vendor")) or not (a.get("vendor") and b.get("vendor"))
    if a.get("reference") and b.get("reference"):
        return False
    pa, pb = a.get("amount"), b.get("amount")
    return bool(same_vendor(a.get("vendor"), b.get("vendor")) and pa and pb and abs(pa - pb) <= 0.005 * max(pa, pb))


# ---------------------------------------------------------------- how many bids were asked for
def expected_bid_count(instruction: str | None) -> int | None:
    """'Compare the three bids' / 'level the 3 quotations' / 'bids from four suppliers' -> that number, else None."""
    text = instruction or ""
    for rx in (_COUNT_B, _COUNT_A):
        for m in rx.finditer(text):
            raw = m.group("n").lower()
            n = _NUMBER_WORDS.get(raw) or (int(raw) if raw.isdigit() else None)
            if n and 1 <= n <= 20:
                return n
    return None


def shortfall_text(expected: int | None, found: list[str], candidates: list[str], unread: list[str]) -> str | None:
    """'You asked for 3 bids; Amber found 2 (A, B). Missing: 1 bid. Not yet received from: X.' or None."""
    if not expected or len(found) >= expected:
        return None
    gap = expected - len(found)
    parts = [f"You asked for {expected} bid{'s' if expected != 1 else ''}, Amber found {len(found)}"
             + (f" ({', '.join(found)})" if found else "") + f": {gap} {'bids are' if gap != 1 else 'bid is'} missing."]
    if unread:
        parts.append("Documents that look like bids but could not be matched or read: " + "; ".join(unread[:5]) + ".")
    if candidates:
        parts.append("Vendors on record with no bid found: " + ", ".join(candidates[:6]) + ".")
    parts.append("Ask the missing bidders to send theirs, or upload the document if it is already in your mailbox.")
    return " ".join(parts)

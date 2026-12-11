"""Citations: every claim about a document points at a PAGE and a QUOTE, and the
quote is checked against the real text.

Why: "the evidence exists" (the file is in the database) is a much weaker claim
than "this sentence on page 3 says it". A judge clicking a citation expects to
land on the exact words. So:

  EvidenceRef      the one shape for evidence. Document evidence without page and
                   quote is REJECTED when it is built (T3-01).
  pages(text)      splits extracted text into {page number: page text}, using the
                   "[Page N]" markers our PDF reader writes. Other formats = page 1.
  locate(...)      finds which page a quote is on.
  grounded(...)    True only if the quote really is on the cited page.
  check_quote(...) the strict check behind grounded(), with the reason it failed.
  value_in_quote() the number a reader claims must literally be in its own quote.

Matching ignores case, whitespace, ligatures and soft hyphens, because PDF text extraction breaks
lines in different places than the author typed them. It does NOT ignore token edges:
"5.75 %" is not found inside "15.75 %".
"""
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from pydantic import BaseModel, ValidationError, model_validator

PAGE_MARK = re.compile(r"^\[Page (\d+)\]\s*$", re.M)
MIN_QUOTE = 4  # characters; shorter "quotes" (e.g. "A") prove nothing


class EvidenceRef(BaseModel):
    """One piece of evidence. `type` is a record kind (document, email, submittal, ...)."""

    type: str
    id: str
    label: str
    source: str = ""
    page: int | None = None  # documents: 1-based page number
    row: str | None = None  # spreadsheets: row or cell, e.g. "Submittals!5"
    quote: str | None = None  # the exact words relied on
    grounded: bool | None = None  # set by the grounding check

    @model_validator(mode="after")
    def _document_needs_page_and_quote(self) -> "EvidenceRef":
        if self.type == "document":
            if self.page is None or self.page < 1:
                raise ValueError("document evidence must give the page it relies on")
            if not self.quote or len(self.quote.strip()) < MIN_QUOTE:
                raise ValueError("document evidence must quote the words it relies on")
        return self

    def as_dict(self) -> dict:
        return self.model_dump(exclude_none=True)


def evidence(type_: str, id_: str, label: str, source: str = "", **extra: Any) -> dict:
    """Build and validate one evidence reference (raises ValueError if it is incomplete)."""
    try:
        return EvidenceRef(type=type_, id=id_, label=label, source=source, **extra).as_dict()
    except ValidationError as e:
        raise ValueError(e.errors()[0]["msg"].removeprefix("Value error, ")) from None


# ---------------------------------------------------------------- text helpers
def normalise(text: str) -> str:
    """Lower case, one space between words, unified dashes and quotes."""
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2019", "'").replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip().lower()


def pages(text: str) -> dict[int, str]:
    """{1: 'text of page 1', 2: ...}. Text without page markers is one page."""
    marks = list(PAGE_MARK.finditer(text or ""))
    if not marks:
        return {1: text or ""}
    out = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        out[int(m.group(1))] = text[m.end():end].strip()
    return out


_NUMBER_GOES_ON = re.compile(r"[-\u2010-\u2015\u2212+]\s*\d|[.,]\d")


def clip_quote(text: str, limit: int) -> str:
    """Shorten a passage to at most `limit` characters so that it is still whole tokens of its source.

    A cited quote must be found by check_quote: "...and ap" is not on the page ("ap" starts "approved") and a quote
    that ends "10" is not on a page that says "10-15". So the cut backs up to the last whitespace (any kind) unless it
    already falls on one (a letter and its combining marks are never split: they sit inside one token), and it also
    drops a last token that is a number the source goes on with ("10 - 15", "5.75"). Text that fits is returned
    unchanged. When no clean cut exists the answer is "" (no quote), never one that cannot be found."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if not text[limit].isspace() and not cut[-1].isspace():
        spaces = list(re.finditer(r"\s", cut))
        if not spaces:
            return ""
        cut = cut[:spaces[-1].start()]
    cut = cut.rstrip()
    while cut:
        last = cut.split()[-1]
        if last[-1].isdigit() and _NUMBER_GOES_ON.match(text[len(cut):].lstrip()):
            cut = cut[:len(cut) - len(last)].rstrip()
            continue
        break
    return cut if len(cut) >= MIN_QUOTE else ""


# ---------------------------------------------------------------- strict quote check
# A quote is "found" only when it matches WHOLE TOKENS: "5.75 %" is not in "15.75 %", "12" is not in "120", "15 days"
# is not the end of the range "10-15 days". Both sides are folded first (NFKC so ligatures become letters, one kind of
# dash and quote, no soft hyphens, lines joined) and a hyphen at a line end is tried as a real hyphen and as a wrap.
_DASHES = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2015": "-",
                         "\u2212": "-", "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201c": '"', "\u201d": '"',
                         "\u00a0": " ", "\u202f": " ", "\u2009": " ", "\u200b": "", "\ufeff": "", "*": "", "`": "",
                         "|": " "})
_WRAP = re.compile(r"(?<=[a-z0-9])-[ \t]*\r?\n[ \t]*(?=[a-z0-9])")


def _fold(text: str) -> str:
    """One line of text, comparable: NFKC (ligatures, full width), lower case, one dash, no markdown, one space."""
    text = unicodedata.normalize("NFKC", text).lower().translate(_DASHES)
    return re.sub(r"\s+", " ", text).strip()


def _variants(raw: str) -> tuple[str, ...]:
    """The folded text with a line-end hyphen kept ("trans-\\nformer" -> "trans-former") and with it removed ("transformer").
    A soft hyphen (U+00AD) is always a wrap, never a real hyphen."""
    t = unicodedata.normalize("NFKC", raw).lower().replace("\u00ad", "")
    keep = _fold(_WRAP.sub("-", t))
    join = _fold(_WRAP.sub("", t))
    return (keep,) if keep == join else (keep, join)


def _left_ok(body: str, start: int, first: str) -> bool:
    if start == 0:
        return True
    prev = body[start - 1]
    if first.isalnum() and prev.isalnum():
        return False  # inside a longer word or number
    if first.isdigit():
        j = start - 1
        while j >= 0 and body[j] == " ":
            j -= 1
        if j < 0:
            return True
        c = body[j]
        if c in ".," and j > 0 and body[j - 1].isdigit() and j == start - 1:
            return False  # the tail of "5.75" or "1,250"
        if c in "+-":
            before = body[j - 1] if j > 0 else ""
            before_sp = body[:j].rstrip()[-1:] if j > 0 else ""
            if before_sp.isdigit() or (j == start - 1 and not before.isalnum()):
                return False  # a range dash ("10-15") or a sign ("-5")
    return True


def _right_ok(body: str, end: int, last: str) -> bool:
    if end >= len(body):
        return True
    nxt = body[end]
    if last.isalnum() and nxt.isalnum():
        return False
    if last.isdigit():
        if nxt in ".," and end + 1 < len(body) and body[end + 1].isdigit():
            return False  # "5" of "5.75"
        rest = body[end:].lstrip(" ")
        if rest[:1] == "-" and rest[1:].lstrip(" ")[:1].isdigit():
            return False  # "10" of the range "10-15"
    return True


def _find_token_span(body: str, q: str) -> int | None:
    """Start of the first whole-token occurrence of q in body, or None."""
    if not q:
        return None
    start = body.find(q)
    while start != -1:
        if _left_ok(body, start, q[0]) and _right_ok(body, start + len(q), q[-1]):
            return start
        start = body.find(q, start + 1)
    return None


def _has(bodies: tuple[str, ...], quotes: tuple[str, ...]) -> bool:
    return any(_find_token_span(b, q) is not None for b in bodies for q in quotes)


@lru_cache(maxsize=256)
def _page_variants(text: str) -> dict[int, tuple[str, ...]]:
    return {n: _variants(body) for n, body in pages(text).items()}


def _running_lines(page_texts: dict[int, str], zone: int = 2) -> set[str]:
    """Lines that repeat at the top or bottom of many pages (running headers, footers, "Page 3 of 9")."""
    if len(page_texts) < 2:
        return set()
    counts: Counter = Counter()
    for body in page_texts.values():
        lines = [ln for ln in body.splitlines() if ln.strip()]
        counts.update({re.sub(r"\d+", "#", _fold(ln)) for ln in lines[:zone] + lines[-zone:]})
    need = max(2, -(-len(page_texts) * 2 // 5))
    return {ln for ln, c in counts.items() if ln and c >= need}


def _without_running(body: str, running: set[str]) -> str:
    return "\n".join(ln for ln in body.splitlines() if re.sub(r"\d+", "#", _fold(ln)) not in running)


@dataclass(frozen=True)
class QuoteCheck:
    """Result of checking a quote against its cited page.
    status: ok | joined (spans a page break) | page_mismatch | ambiguous | not_found | too_short | no_page"""

    status: str
    page: int | None = None  # where the quote really is (first page of a joined quote); None when not found
    pages: tuple[int, ...] = ()  # every page where it was found
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.status in ("ok", "joined")

    def __bool__(self) -> bool:
        return self.ok


def check_quote(text: str, page: int | None, quote: str | None) -> QuoteCheck:
    """The strict check. The quote must be whole tokens on the cited page (or span the break between the cited page
    and its neighbour once running headers and footers are removed). On another page only -> page_mismatch (one page)
    or ambiguous (several); never silently accepted."""
    if page is None:
        return QuoteCheck("no_page", reason="no page cited")
    try:
        page = int(page)
    except (TypeError, ValueError):
        return QuoteCheck("no_page", reason="page is not a number")
    qv = _variants(quote or "")
    if not quote or min(len(v) for v in qv) < MIN_QUOTE:
        return QuoteCheck("too_short", reason="quote is empty or too short to prove anything")
    index = _page_variants(text or "")
    found = tuple(n for n, bodies in index.items() if _has(bodies, qv))
    if page in found:
        return QuoteCheck("ok", page, found)
    if not found:
        joined = _joined_pages(text, qv)
        if joined:
            if page in joined:
                return QuoteCheck("joined", joined[0], tuple(joined), "quote spans a page break")
            return _elsewhere(joined[:1] if len(joined) == 2 else joined, page)
        if page not in index:
            return QuoteCheck("not_found", reason=f"the document has no page {page}")
        return QuoteCheck("not_found", reason="quote not found in the document")
    return _elsewhere(found, page)


def _elsewhere(found: tuple[int, ...] | list[int], page: int) -> QuoteCheck:
    found = tuple(found)
    if len(found) == 1:
        return QuoteCheck("page_mismatch", found[0], found, f"quote is on page {found[0]}, not page {page}")
    return QuoteCheck("ambiguous", None, found, f"quote is on pages {list(found)}, not on the cited page {page}")


def _joined_pages(text: str, quote_variants: tuple[str, ...]) -> list[int]:
    """Pages (a, a+1) whose text, joined after dropping running header/footer lines, holds the quote."""
    raw = pages(text or "")
    numbers = sorted(raw)
    if len(numbers) < 2:
        return []
    running = _running_lines(raw)
    for a, b in zip(numbers, numbers[1:]):
        joined = _without_running(raw[a], running) + "\n" + _without_running(raw[b], running)
        if _has(_variants(joined), quote_variants):
            return [a, b]
    return []


def locate(text: str, quote: str) -> int | None:
    """The first page that holds the quote (whole tokens), or None. A quote that spans a page break is placed on the
    page where it starts. Use `check_quote` when a repeated quote must be refused."""
    qv = _variants(quote or "")
    if not quote or min(len(v) for v in qv) < MIN_QUOTE:
        return None
    for n, bodies in _page_variants(text or "").items():
        if _has(bodies, qv):
            return n
    joined = _joined_pages(text, qv)
    return joined[0] if joined else None


def grounded(text: str, page: int | None, quote: str | None) -> bool:
    """Is the quote really on that page? (The core of the citation check.) Whole tokens, see `check_quote`."""
    return check_quote(text, page, quote).ok


def doc_evidence(doc: Any, quote: str, label: str | None = None, page: int | None = None) -> dict | None:
    """Evidence for a passage of a document (a model row or a dict with id/title/filename/text).
    The page is found automatically when not given. Returns None if the quote is not in the document,
    so a caller can never cite words that are not there."""
    get = (lambda k: doc.get(k)) if isinstance(doc, dict) else (lambda k: getattr(doc, k, None))
    text = get("content_text") or get("text") or ""
    quote = re.sub(r"\s+", " ", quote).strip()
    page = page if page is not None and grounded(text, page, quote) else locate(text, quote)
    if page is None:
        return None
    return evidence("document", get("id"), label or get("title") or get("filename"), get("filename") or "",
                    page=page, quote=quote, grounded=True)


def cite_document(db: Any, doc_id: str, label: str | None = None, passage: str | None = None,
                  source: str | None = None) -> dict | None:
    """Evidence for a document by id. Cites `passage` (e.g. the search snippet the agent saw) if it is
    really in the document, else the document's opening line - never words that are not there."""
    from app.models import ProjectDocument  # local import: keeps this module free of DB imports

    d = db.get(ProjectDocument, doc_id)
    if d is None:
        return None
    for candidate in (passage, first_lines(d.content_text)):
        if candidate:
            e = doc_evidence(d, _trim_passage(candidate), label=label or d.title)
            if e:
                if source:
                    e["source"] = source
                return e
    return None


def _trim_passage(text: str) -> str:
    """A search snippet may start or end mid-word; keep whole words only, and at most ~200 characters."""
    text = re.sub(r"\s+", " ", text).strip()
    words = text.split(" ")
    if len(words) > 3:
        words = words[1:-1]  # drop possibly cut first/last words
    return " ".join(words)[:200].rsplit(" ", 1)[0] if len(" ".join(words)) > 200 else " ".join(words)


def first_lines(text: str, n: int = 1, min_len: int = 12) -> str:
    """A short real passage from the start of a document - for citing a whole file."""
    lines = [ln.strip() for ln in (text or "").splitlines() if len(ln.strip()) >= min_len and not PAGE_MARK.match(ln)]
    return " ".join(lines[:n])[:200]


# ---------------------------------------------------------------- the claimed number must be in its own quote
# A reader (a model or rules) says: value 1250.5, unit "kg", quote "... weighs 1.250,5 kg ...". The value is only
# believed when OUR parser finds that number in the quote, in any common layout (1,250.5 / 1.250,5 / 12,50,000 /
# 1 250,5 / 1'250.5), next to a unit of the same dimension. A number inside a range never proves a single value.
_NUM_TOKEN = re.compile(r"(?<![\d])\d(?:[\d.,'\u00a0\u202f ]*\d)?")
_WESTERN = re.compile(r"^\d{1,3}(?:[,. '\u00a0\u202f]\d{3})+$")
_ALIAS = {"percent": "%", "per cent": "%", "pct": "%"}
_MULT = {"lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "crore": 1e7, "crores": 1e7, "million": 1e6,
         "billion": 1e9, "thousand": 1e3}


@dataclass(frozen=True)
class ValueCheck:
    """ok plus a short reason code: ok | no_number | value_not_in_quote | unit_not_in_quote | range |
    unit_missing_in_claim | bad_value"""

    ok: bool
    reason: str = ""
    matched: str | None = None  # the text of the quote that proved the value

    def __bool__(self) -> bool:
        return self.ok


def number_candidates(token: str) -> list[float]:
    """Every value a printed number can mean. '1,250' is 1250 or 1.25 (both returned); '1.250,5' only 1250.5;
    '12,50,000' only 1250000; '1 250,5' only 1250.5. Empty when the token is not a well formed number."""
    t = token.strip().replace("\u00a0", " ").replace("\u202f", " ")
    if not t or not t[0].isdigit() or not t[-1].isdigit():
        return []
    if " " in t and not re.fullmatch(r"\d{1,3}(?: \d{3})+(?:[.,]\d+)?", t):
        return []
    t = t.replace(" ", "").replace("'", "")
    if t.isdigit():
        return [float(t)]
    dots, commas = t.count("."), t.count(",")
    if dots and commas:
        dec = "." if t.rfind(".") > t.rfind(",") else ","
        thou = "," if dec == "." else "."
        whole, _, frac = t.rpartition(dec)
        if thou in frac or not _grouped(whole, thou):
            return []
        return [float(whole.replace(thou, "") + "." + frac)]
    sep = "." if dots else ","
    n = dots or commas
    if n > 1:
        return [float(t.replace(sep, ""))] if _grouped(t, sep) else []
    whole, frac = t.split(sep)
    if not whole or not frac:
        return []
    out = [float(f"{whole}.{frac}")]
    if len(frac) == 3 and 1 <= len(whole) <= 3 and not whole.startswith("0"):
        out.append(float(whole + frac))  # "1,250" / "1.250": thousands as well
    return out


def _grouped(whole: str, sep: str) -> bool:
    """Digits grouped by `sep` the Western way (1,234,567) or the Indian way (12,34,567)."""
    parts = whole.split(sep)
    if not all(p.isdigit() for p in parts) or len(parts[0]) == 0:
        return False
    if all(len(p) == 3 for p in parts[1:]) and len(parts[0]) <= 3:
        return True
    return sep == "," and len(parts[-1]) == 3 and all(len(p) == 2 for p in parts[1:-1]) and len(parts[0]) <= 2


def _claim_values(value: Any) -> list[float] | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) or hasattr(value, "__float__") and not isinstance(value, str):
        v = float(value)
        return [v] if v == v and abs(v) != float("inf") else None
    if isinstance(value, str):
        s = value.strip().replace("\u2212", "-")
        neg = s.startswith("-")
        c = number_candidates(s.lstrip("+-").strip())
        return [-x if neg else x for x in c] or None
    return None


def _unit_tables():
    from app.extraction import units as U

    words = sorted(set(U.UNITS) | set(_ALIAS), key=len, reverse=True)
    return U, re.compile("|".join(re.escape(w) for w in words), re.I)


def _case_ok(U: Any, written: str) -> bool:
    canonical = next((c for c in U.CASE_SENSITIVE if c.lower() == written.lower()), None)
    return not (canonical and written != canonical)


def _unit_after(U: Any, rx: Any, tail: str) -> tuple[str, int] | None:
    """(unit key, characters of `tail` it uses) right after a number ('65 kA', '14-week', '48,000 USD'), or None."""
    gap = re.match(r"\s?-?\s?", tail).end()
    rest = tail[gap:]
    um = rx.match(rest)
    if um:
        written, end = um.group(0), um.end()
        if (end >= len(rest) or not (rest[end].isalnum() or rest[end] == "_")) and _case_ok(U, written):
            return _ALIAS.get(written.lower(), written.lower()), gap + end
    cm = re.match(r"([A-Za-z]{3}|\$|\u20ac|\u00a3|\u20b9)(?![A-Za-z])", rest)
    if cm and cm.group(1).lower() in U.CURRENCIES:
        return cm.group(1).lower(), gap + cm.end()
    return None


def _currency_before(U: Any, head: str) -> str | None:
    m = re.search(r"(?<![A-Za-z])([A-Za-z]{2,3}\.?|\$|\u20ac|\u00a3|\u20b9)\s?$", head)
    if m and m.group(1).lower() in U.CURRENCIES:
        return m.group(1).lower()
    return None


def value_in_quote(value: Any, unit: str | None, quote: str | None) -> ValueCheck:
    """Is the claimed `value` (with `unit`) literally in `quote`? Never raises.

    * the number is parsed from the quote by our own code, in any common layout; a printed '1,250' counts for 1250
      and for 1.25 only if that is what was claimed;
    * the unit next to that number must be the same dimension (kA for A is fine when the base values agree,
      kg for A is not); a claim without a unit is refused when the quote gives the number a unit;
    * a number that is one end of a range ('10-15 days') does not prove a value;
    * the number must not sit inside a longer number ('5.75' is not in '15.75')."""
    claims = _claim_values(value)
    if claims is None:
        return ValueCheck(False, "bad_value")
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", quote or "").translate(_DASHES)).strip()
    if not any(ch.isdigit() for ch in text):
        return ValueCheck(False, "no_number")
    U, rx = _unit_tables()
    want_unit = (unit or "").strip()
    want_key = _ALIAS.get(want_unit.lower(), want_unit.lower())
    known = want_key in U.UNITS or want_key in U.CURRENCIES
    want_dim = U.dimension(want_key) if known else None
    seen_number = seen_range = unit_dropped = False
    iso_dates = list(re.finditer(r"\d{4}-\d{2}-\d{2}", text))
    for m in _NUM_TOKEN.finditer(text):
        cands = number_candidates(m.group(0))
        start, end = m.start(), m.end()
        if not cands or any(d.start() <= start and end <= d.end() for d in iso_dates):
            continue  # not a well formed number, or part of an ISO date
        neg = start > 0 and text[start - 1] == "-" and (start < 2 or not text[start - 2].isalnum())
        if neg:
            cands = [-c for c in cands]
        mult = re.match(r"\s?(lakhs?|lacs?|crores?|million|billion|thousand)\b", text[end:], re.I)
        values = cands + ([c * _MULT[mult.group(1).lower()] for c in cands] if mult else [])
        tail_start = end + (mult.end() if mult else 0)
        tail = text[tail_start:]
        found = _unit_after(U, rx, tail)
        written_key = found[0] if found else _currency_before(U, text[:start - 1 if neg else start])
        for v in values:
            for c in claims:
                literal = math.isclose(v, c, rel_tol=1e-9, abs_tol=1e-12)
                bv, bc = _base(U, v, written_key), (_base(U, c, want_key) if known else None)
                base_eq = (known and bv is not None and bc is not None and U.dimension(written_key) == want_dim
                           and math.isclose(bv, bc, rel_tol=1e-6, abs_tol=1e-9))
                if not (literal or base_eq):
                    continue
                seen_number = True
                if _in_range(text, start, tail_start):
                    seen_range = True
                    continue
                if not want_unit:
                    if written_key:
                        unit_dropped = True  # the quote gives this number a unit the claim left out
                        continue
                    return ValueCheck(True, "ok", text[start:tail_start])
                if known:
                    if base_eq:
                        return ValueCheck(True, "ok", text[start:tail_start + (found[1] if found else 0)])
                elif literal and re.match(r"\s?-?\s?" + re.escape(want_unit.lower()) + r"(?![a-z0-9])", tail.lower()):
                    return ValueCheck(True, "ok", text[start:tail_start])  # a unit our table lacks ("nos", "sets")
    if seen_range:
        return ValueCheck(False, "range")
    if unit_dropped:
        return ValueCheck(False, "unit_missing_in_claim")
    return ValueCheck(False, "unit_not_in_quote" if seen_number else "value_not_in_quote")


def _base(U: Any, value: float, key: str | None) -> float | None:
    if not key or (key not in U.UNITS and key not in U.CURRENCIES):
        return None
    try:
        return U.to_base(value, key)
    except U.UnitError:
        return None


def _in_range(text: str, start: int, end: int) -> bool:
    """The number is one end of '10-15', '10 to 15' or '10 - 15'."""
    before = text[:start].rstrip()
    after = text[end:].lstrip()
    if re.search(r"\d\s*(?:-|to)$", before, re.I) and not re.search(r"\d{4}-\d{2}-\d{2}", text):
        return True
    return bool(re.match(r"(?:-|to\s)\s*\d", after, re.I)) and not re.match(r"-\d{2}-\d{2}", after)

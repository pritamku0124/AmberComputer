"""CLAIMS: does every date, id, amount and measured number in a report line appear in its evidence?

The quote checker (verifier.py) proves that a *citation* is real. This module proves that a *sentence of the
report* is backed: it pulls out the checkable tokens of each sentence

    dates          14 Dec 2026, 2026-12-14, 14/12/2026, December 14th, 14 December (no year), Dec 2026
    record ids     PO-1006, VQ-2291, A1040, po_1006 (compared without punctuation or case)
    money          USD 398,500, $398.5k, 398,500 USD, Rs 3,98,500, 4 lakh INR
    quantities     4000 A, 4 kA, 12 weeks, 84 days, 65 kA, 20%, 50 Hz

and looks each one up among the *facts the job really had*: the cited evidence (its quote, the cited page, the
cited record), the tool results the job read, and the specialists' structured results. A token is compared after
normalising date formats, thousands separators, unit spelling and unit prefixes (4 kA equals 4000 A,
12 weeks equals 84 days), but NEVER across units: 4000 V is not supported by 4000 A, and USD is not EUR.

A sentence with no tokens (a pure template line) passes. A sentence with an unsupported token is removed by the
reporter and listed under "Not shown: could not verify" with the reason.

Honest limits (kept simple on purpose):
  * A measured number is supported only with its unit: from text ("4000 A"), from a field named like "slip_days" or
    "lead_time_weeks", or from a record that carries its unit beside it ({"value": 4000, "unit": "A"}). A bare
    number in structured data supports an AMOUNT of money (the currency sits in another field) but never a
    quantity, because 6 could be 6 m or 6 kg.
  * A year-less date in the evidence ("by 12 December") supports the same day and month in any year.
  * Bare counts ("6 activities") and number words ("twelve weeks") are not checked, only numbers with units.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

# ---------------------------------------------------------------- patterns
_MON = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
        r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"), 1)}
_ISO = re.compile(r"(?<![\d./-])(\d{4})([-/.])(\d{1,2})\2(\d{1,2})(?!\d)")
_DMY = re.compile(r"(?<![\d./-])(\d{1,2})([/.-])(\d{1,2})\2(\d{4})(?!\d)")
_D_MON = re.compile(rf"(?<!\w)(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}\b\.?(?:,?\s+(\d{{4}})(?!\d))?", re.I)
_MON_D = re.compile(rf"\b{_MON}\b\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?!\d)(?:,?\s+(\d{{4}})(?!\d))?", re.I)
_MON_Y = re.compile(rf"\b{_MON}\b\.?,?\s+(\d{{4}})(?!\d)", re.I)

_ID_HYPHEN = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{1,5})-(\d{2,}(?:-\d+)*)(?![A-Za-z0-9])")
_ID_FUSED = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{1,5})(\d{3,})(?![A-Za-z0-9])")
_ID_INTERNAL = re.compile(r"(?<![A-Za-z0-9])((?:abs|act|agx|apr|cfl|clr|dlv|doc|eml|ext|job|ntf|pln|po|prj|quo|src|"
                          r"stp|sub|tool|trn|usr|vdh|ven)_[A-Za-z0-9_]*[A-Za-z0-9])(?![A-Za-z0-9_])")

_NUM = r"\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_CUR_CODE = r"USD|INR|EUR|GBP|AED|SAR|CAD|AUD|SGD"
_CUR = rf"(?:{_CUR_CODE}|US\$|Rs\.?|\$|\u20b9|\u20ac|\u00a3)"
_MULT = r"(?:\s?(?:million|billion|thousand|lakhs?|crores?|mn|bn|cr|[kKmM])(?![A-Za-z]))"
_MONEY_PRE = re.compile(rf"(?<![A-Za-z])({_CUR})\s?({_NUM})({_MULT})?(?!\d)")
_MONEY_POST = re.compile(rf"(?<![\w.,])({_NUM})({_MULT})?\s?({_CUR_CODE})(?![A-Za-z])")
_CUR_NAME = {"$": "USD", "US$": "USD", "RS": "INR", "RS.": "INR", "\u20b9": "INR", "\u20ac": "EUR", "\u00a3": "GBP"}
_MULT_VALUE = {"k": 10**3, "thousand": 10**3, "m": 10**6, "mn": 10**6, "million": 10**6, "bn": 10**9,
               "billion": 10**9, "lakh": 10**5, "lakhs": 10**5, "crore": 10**7, "crores": 10**7, "cr": 10**7}

# unit spelling -> (dimension, size relative to the dimension's base unit). The base units: A, V, W, VA, Hz, m, kg,
# Pa, N, day, month (a year is 12 months). Different dimension = different thing, never equal.
_UNITS: dict[str, tuple[str, str]] = {
    "va": ("va", "1"), "kva": ("va", "1000"), "mva": ("va", "1000000"),
    "v": ("v", "1"), "kv": ("v", "1000"),
    "a": ("a", "1"), "ka": ("a", "1000"), "ma": ("a", "0.001"),
    "w": ("w", "1"), "kw": ("w", "1000"), "mw": ("w", "1000000"),
    "kwh": ("wh", "1000"), "mwh": ("wh", "1000000"),
    "hz": ("hz", "1"), "khz": ("hz", "1000"), "mhz": ("hz", "1000000"),
    "mm": ("m", "0.001"), "cm": ("m", "0.01"), "m": ("m", "1"), "km": ("m", "1000"),
    "m2": ("m2", "1"), "m\u00b2": ("m2", "1"), "sqm": ("m2", "1"),
    "kg": ("kg", "1"), "tonne": ("kg", "1000"), "tonnes": ("kg", "1000"),
    "kpa": ("pa", "1000"), "mpa": ("pa", "1000000"), "bar": ("pa", "100000"), "psi": ("psi", "1"),
    "kn": ("n", "1000"),
    "day": ("day", "1"), "days": ("day", "1"), "d": ("day", "1"),
    "week": ("day", "7"), "weeks": ("day", "7"), "wk": ("day", "7"), "wks": ("day", "7"),
    "month": ("month", "1"), "months": ("month", "1"),
    "year": ("month", "12"), "years": ("month", "12"), "yr": ("month", "12"), "yrs": ("month", "12"),
    "hour": ("hour", "1"), "hours": ("hour", "1"), "hr": ("hour", "1"), "hrs": ("hour", "1"), "h": ("hour", "1"),
    "minute": ("min", "1"), "minutes": ("min", "1"), "min": ("min", "1"), "mins": ("min", "1"),
    "second": ("sec", "1"), "seconds": ("sec", "1"), "sec": ("sec", "1"), "secs": ("sec", "1"), "s": ("sec", "1"),
    "%": ("%", "1"), "percent": ("%", "1"),
}
_SINGLE_LETTER_CASE = {"A", "V", "W", "m", "d", "h", "s"}  # in a REPORT line, "5 a" or "3 S" is not a unit
_TIME_DIMS = {"day", "month", "hour", "min", "sec"}
_UNIT_RX = "|".join(sorted((re.escape(u) for u in _UNITS), key=len, reverse=True))
_QTY = re.compile(rf"(?<![\w.])({_NUM})([\s\u00a0-]?)({_UNIT_RX})(?![A-Za-z0-9])", re.I)
_QTY_RANGE = re.compile(rf"(?<![\w.])({_NUM})\s?(?:-|to)\s?({_NUM})([\s\u00a0-]?)({_UNIT_RX})(?![A-Za-z0-9])", re.I)

_KEY_UNITS = {  # a structured field called "slip_days" holds days: its number is held to that unit
    "day": "days", "days": "days", "week": "weeks", "weeks": "weeks", "month": "months", "months": "months",
    "year": "years", "years": "years", "hour": "hours", "hours": "hours", "percent": "%", "pct": "%",
}
_KEY_CURRENCY = {c.lower(): c for c in _CUR_CODE.split("|")}

_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\u201c\"'(\[])")


# ---------------------------------------------------------------- tokens
@dataclass(frozen=True)
class Token:
    kind: str  # date | id | money | qty
    raw: str  # exactly as written in the line
    keys: tuple = ()  # normalised forms; ambiguous dates have several, any one supports the token
    form: str = ""  # date: full | md | ym.   money: currency.   qty: dimension
    value: Decimal | None = None  # money / qty: normalised amount (qty: in the dimension's base unit)
    number: Decimal | None = None  # money / qty: the number as written, before any unit scaling


@dataclass(frozen=True)
class Issue:
    token: Token
    reason: str


def _dec(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None


def _iso(y: int, m: int, d: int) -> str | None:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def _span_free(taken: list[tuple[int, int]], a: int, b: int) -> bool:
    return not any(a < y and x < b for x, y in taken)


def _dates(text: str, strict: bool, taken: list[tuple[int, int]]) -> list[Token]:
    out: list[Token] = []

    def add(m: re.Match, tok: Token) -> None:
        taken.append(m.span())
        out.append(tok)

    for m in _ISO.finditer(text):
        y, mo, d = int(m[1]), int(m[3]), int(m[4])
        add(m, Token("date", m[0], (_iso(y, mo, d) or f"{y:04d}-{mo:02d}-{d:02d}",), "full"))
    for m in _DMY.finditer(text):
        if not _span_free(taken, *m.span()):
            continue
        a, b, y = int(m[1]), int(m[3]), int(m[4])
        keys = tuple(dict.fromkeys(k for k in (_iso(y, b, a), _iso(y, a, b)) if k))  # day/month, else month/day
        add(m, Token("date", m[0], keys or (f"{y:04d}-{b:02d}-{a:02d}",), "full"))
    for m in _D_MON.finditer(text):
        if not _span_free(taken, *m.span()) or (strict and not m[2][0].isupper()):
            continue
        d, mo = int(m[1]), _MONTHS[m[2][:3].lower()]
        if m[3]:
            add(m, Token("date", m[0], (_iso(int(m[3]), mo, d) or f"{m[3]}-{mo:02d}-{d:02d}",), "full"))
        elif _iso(2000, mo, d) or (mo == 2 and d == 29):
            add(m, Token("date", m[0], (f"{mo:02d}-{d:02d}",), "md"))
    for m in _MON_D.finditer(text):
        if not _span_free(taken, *m.span()) or (strict and not m[1][0].isupper()):
            continue
        mo, d = _MONTHS[m[1][:3].lower()], int(m[2])
        if m[3]:
            add(m, Token("date", m[0], (_iso(int(m[3]), mo, d) or f"{m[3]}-{mo:02d}-{d:02d}",), "full"))
        elif _iso(2000, mo, d) or (mo == 2 and d == 29):
            add(m, Token("date", m[0], (f"{mo:02d}-{d:02d}",), "md"))
    for m in _MON_Y.finditer(text):
        if not _span_free(taken, *m.span()) or (strict and not m[1][0].isupper()):
            continue
        add(m, Token("date", m[0], (f"{int(m[2]):04d}-{_MONTHS[m[1][:3].lower()]:02d}",), "ym"))
    return out


def squash_id(text: str) -> str:
    """PO-1006, po_1006 and PO1006 are the same record."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _ids(text: str, strict: bool, taken: list[tuple[int, int]]) -> list[Token]:
    out = []
    for rx in (_ID_INTERNAL, _ID_HYPHEN, _ID_FUSED):
        for m in rx.finditer(text):
            if not _span_free(taken, *m.span()):
                continue
            if strict and rx is not _ID_INTERNAL and not m[1].isupper():
                continue  # "e-12" or "mx100" in prose is not a record id
            taken.append(m.span())
            out.append(Token("id", m[0], (squash_id(m[0]),)))
    return out


def _money(text: str, taken: list[tuple[int, int]]) -> list[Token]:
    out = []

    def build(m: re.Match, cur: str, num: str, mult: str | None) -> None:
        if not _span_free(taken, *m.span()):
            return
        amount = _dec(num)
        if amount is None:
            return
        scale = _MULT_VALUE.get((mult or "").strip().lower(), 1)
        cur = _CUR_NAME.get(cur.upper(), cur.upper())
        taken.append(m.span())
        out.append(Token("money", m[0], (), cur, amount * scale, amount))

    for m in _MONEY_PRE.finditer(text):
        build(m, m[1], m[2], m[3])
    for m in _MONEY_POST.finditer(text):
        build(m, m[3], m[1], m[2])
    return out


def _quantities(text: str, strict: bool, taken: list[tuple[int, int]]) -> list[Token]:
    out = []

    def build(m: re.Match, nums: tuple[str, ...], sep: str, unit: str) -> None:
        if not _span_free(taken, *m.span()):
            return
        if strict and len(unit) == 1 and unit.isalpha() and unit not in _SINGLE_LETTER_CASE:
            return
        dim, size = _UNITS[unit.lower()]
        if sep == "-" and dim not in _TIME_DIMS:
            return  # "4-A" is not four amps; "16-day slip" is sixteen days
        taken.append(m.span())
        for num in nums:
            number = _dec(num)
            if number is not None:
                out.append(Token("qty", m[0], (), dim, number * Decimal(size), number))

    for m in _QTY_RANGE.finditer(text):  # "4-6 weeks": both ends are claims
        build(m, (m[1], m[2]), m[3], m[4])
    for m in _QTY.finditer(text):
        build(m, (m[1],), m[2], m[3])
    return out


def extract(text: str, strict: bool = True) -> list[Token]:
    """The checkable tokens of `text`. `strict` is for report lines (capitalised months, upper-case ids and single-
    letter units must look like the real thing); evidence is read leniently so that more of it can support a claim."""
    s = (text or "").replace("\u2013", "-").replace("\u2014", "-").replace("\u00a0", " ").replace("\u2212", "-")
    taken: list[tuple[int, int]] = []
    return _dates(s, strict, taken) + _ids(s, strict, taken) + _money(s, taken) + _quantities(s, strict, taken)


# ---------------------------------------------------------------- the facts a job had
@dataclass
class Support:
    """Every date, id, amount and quantity the job's evidence and records contain."""

    dates: set = field(default_factory=set)  # ISO dates
    md_full: set = field(default_factory=set)  # "MM-DD" of every full date
    md_part: set = field(default_factory=set)  # "MM-DD" mentioned WITHOUT a year
    months: set = field(default_factory=set)  # "YYYY-MM"
    ids: set = field(default_factory=set)
    money: set = field(default_factory=set)  # (currency, amount)
    qty: set = field(default_factory=set)  # (dimension, amount in base unit)
    bare: set = field(default_factory=set)  # numbers from structured data with no unit of their own
    size: int = 0  # how many facts (0 = the job had nothing to check against)

    def update(self, other: "Support") -> "Support":
        for name in ("dates", "md_full", "md_part", "months", "ids", "money", "qty", "bare"):
            getattr(self, name).update(getattr(other, name))
        self.size += other.size
        return self

    def add_token(self, t: Token) -> None:
        self.size += 1
        if t.kind == "date":
            for k in t.keys:
                if t.form == "full":
                    self.dates.add(k)
                    self.md_full.add(k[5:])
                    self.months.add(k[:7])
                elif t.form == "md":
                    self.md_part.add(k)
                else:
                    self.months.add(k)
        elif t.kind == "id":
            self.ids.add(t.keys[0])
        elif t.kind == "money":
            self.money.add((t.form, t.value))
        else:
            self.qty.add((t.form, t.value))

    def add_text(self, text: Any) -> "Support":
        if isinstance(text, str) and text:
            for t in extract(text, strict=False):
                self.add_token(t)
            n = _dec(text.strip()) if len(text) < 30 else None
            if n is not None:
                self.bare.add(n)
        return self

    def add_data(self, obj: Any, key: str = "", depth: int = 0) -> "Support":
        """Structured data: strings are read as text, numbers are facts, keys can bind a unit ("slip_days")."""
        if depth > 8 or obj is None or isinstance(obj, bool):
            return self
        if isinstance(obj, dict):
            unit = obj.get("unit") if isinstance(obj.get("unit"), str) else ""
            for k, v in obj.items():
                if unit and isinstance(v, (int, float)) and not isinstance(v, bool) and _is_value_key(str(k)):
                    self._add_with_unit(Decimal(str(v)), unit)  # {"value": 4000, "unit": "A"} is 4000 A
                else:
                    self.add_data(v, str(k), depth + 1)
        elif isinstance(obj, (list, tuple, set)):
            for v in obj:
                self.add_data(v, key, depth + 1)
        elif isinstance(obj, (int, float)):
            n = Decimal(str(obj))
            words = [w for w in re.split(r"[^a-z]+", key.lower()) if w]
            unit = next((_KEY_UNITS[w] for w in words if w in _KEY_UNITS), None)
            cur = next((_KEY_CURRENCY[w] for w in words if w in _KEY_CURRENCY), None)
            self.size += 1
            if unit:
                dim, size = _UNITS[unit]
                self.qty.add((dim, n * Decimal(size)))
            elif cur:
                self.money.add((cur, n))
            else:
                self.bare.add(n)
            if isinstance(obj, float) and 0 < n <= 1:  # 0.9 is shown to people as "90%"
                self.qty.add(("%", n * 100))
        elif isinstance(obj, (date,)):
            self.add_text(obj.isoformat())
        else:
            self.add_text(str(obj))
        return self

    def _add_with_unit(self, n: Decimal, unit: str) -> None:
        self.size += 1
        if unit.lower() in _UNITS:
            dim, size = _UNITS[unit.lower()]
            self.qty.add((dim, n * Decimal(size)))
        elif unit.upper() in _CUR_CODE.split("|"):
            self.money.add((unit.upper(), n))
        else:
            self.bare.add(n)

    # ------------------------------------------------------------ the lookup
    def explain(self, t: Token) -> str | None:
        """None when the token is supported, otherwise the reason it is not."""
        if t.kind == "date":
            return self._date(t)
        if t.kind == "id":
            return None if t.keys[0] in self.ids else f"record id {t.raw} is not in the evidence"
        if t.kind == "money":
            if (t.form, t.value) in self.money or t.value in self.bare or t.number in self.bare:
                return None
            other = sorted({c for c, v in self.money if v == t.value})
            if other:
                return f"{t.raw}: the evidence has that amount in {', '.join(other)}, not {t.form}"
            return f"amount {t.raw} is not in the evidence"
        if (t.form, t.value) in self.qty:
            return None
        other = sorted({d for d, v in self.qty if v == t.value})
        if other:
            return f"{t.raw}: the evidence has that number with a different unit ({', '.join(other)})"
        return f"{t.raw} is not in the evidence"

    def _date(self, t: Token) -> str | None:
        keys = t.keys
        if t.form == "full" and any(k in self.dates or k[5:] in self.md_part for k in keys):
            return None
        if t.form == "md" and keys[0] in (self.md_full | self.md_part):
            return None
        if t.form == "ym" and keys[0] in self.months:
            return None
        return f"date {t.raw} ({' or '.join(keys)}) is not in the evidence"


_VALUE_KEYS = {"value", "offered", "required", "min", "max", "actual", "amount", "limit", "threshold", "target",
               "minimum", "maximum", "expected", "stated", "found", "quantity", "qty"}


def _is_value_key(key: str) -> bool:
    k = key.lower()
    return k in _VALUE_KEYS or k.endswith("_value") or k.startswith(("offered_", "required_", "min_", "max_"))


def support_from(*sources: Any) -> Support:
    """A Support from strings (read as text) and dicts/lists (read as structured data). Handy in tests."""
    s = Support()
    for src in sources:
        s.add_text(src) if isinstance(src, str) else s.add_data(src)
    return s


# ---------------------------------------------------------------- checking text
def unsupported(text: str, support: Support) -> list[Issue]:
    """Every checkable token of `text` that the evidence does not back (empty = fine; no tokens = fine)."""
    out, seen = [], set()
    for t in extract(text, strict=True):
        why = support.explain(t)
        if why and (t.kind, t.keys, t.value, t.form) not in seen:
            seen.add((t.kind, t.keys, t.value, t.form))
            out.append(Issue(t, why))
    return out


def sentences(text: str) -> list[str]:
    return [p for p in _SENTENCE.split(text) if p.strip()]


def filter_text(text: str, support: Support) -> tuple[str, list[Issue]]:
    """(the text with unsupported sentences taken out, the issues found). Fully supported text is returned
    unchanged, byte for byte."""
    if not extract(text, strict=True):
        return text, []
    issues = unsupported(text, support)
    if not issues:
        return text, []
    kept, found = [], []
    for sent in sentences(text):
        bad = unsupported(sent, support)
        found += bad
        if not bad:
            kept.append(sent)
    if not found:  # the unsupported token straddles a sentence break: do not guess, drop the whole text
        return "", issues
    return " ".join(kept), found


# ---------------------------------------------------------------- the job's facts
_NOT_FACTS = {"answer", "tool_trail", "report_markdown", "verification"}  # narrative or model-chosen, never support


def _row(row: Any) -> dict:
    return {c.name: getattr(row, c.name, None) for c in row.__table__.columns}


def _add_evidence(db: Any, sup: Support, evidence: Iterable[dict]) -> None:
    from app.agents.verifier import EVIDENCE_TABLES
    from app.citations import pages
    from app.models import ProjectDocument, ScheduleActivity
    from sqlalchemy import select

    for e in evidence or []:
        for k in ("id", "label", "source", "quote"):
            sup.add_text(e.get(k))
        kind, rid = e.get("type"), e.get("id")
        if kind == "document":
            doc = db.get(ProjectDocument, rid)
            if doc is not None and e.get("page"):
                sup.add_text(pages(doc.content_text).get(int(e["page"]), ""))  # the cited page itself
        elif kind == "activity":
            row = db.scalar(select(ScheduleActivity).where(ScheduleActivity.activity_code == rid))
            if row is not None:
                sup.add_data(_row(row))
        elif kind in EVIDENCE_TABLES:
            row = db.get(EVIDENCE_TABLES[kind], rid)
            if row is not None:
                sup.add_data(_row(row))


def job_support(db: Any, job: Any) -> Support:
    """What the job read: its instruction and every tool result and agent observation it recorded."""
    from app.models import AgentTurn, ToolExecution
    from sqlalchemy import select

    sup = Support().add_text(job.instruction).add_text(job.title)
    for t in db.scalars(select(ToolExecution).where(ToolExecution.job_id == job.id)):
        sup.add_data(t.output)  # the output is what the tool returned; the input is what the model asked for
    for t in db.scalars(select(AgentTurn).where(AgentTurn.job_id == job.id)):
        sup.add_data(t.observation)
    return sup


def step_support(db: Any, step: Any, base: Support) -> Support:
    """The facts behind one step: the job's records + this step's cited evidence and structured results."""
    sup = Support().update(base)
    rd = step.result_data or {}
    _add_evidence(db, sup, step.evidence or rd.get("evidence"))
    sup.add_data({k: v for k, v in (rd.get("data") or {}).items() if k not in _NOT_FACTS})
    sup.add_data(step.params)
    return sup


# ---------------------------------------------------------------- what the reporter keeps a record of
@dataclass
class Removed:
    where: str  # a short place name that does not repeat the claim, e.g. "Step 2, finding 'AHU-01'"
    reasons: list[str]

    def as_dict(self) -> dict:
        return {"where": self.where, "reasons": self.reasons}


def describe(removed: list[Removed], limit: int = 12) -> list[str]:
    lines = [f"- {r.where}: " + "; ".join(r.reasons[:2]) for r in removed[:limit]]
    if len(removed) > limit:
        lines.append(f"- and {len(removed) - limit} more")
    return lines

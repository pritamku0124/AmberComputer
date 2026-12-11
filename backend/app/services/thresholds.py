"""Plain-English thresholds ("more than a week late", "at least 5 working days", "within 10 days").

One reader for the whole app, so the planner, the late-items ledger and the report all agree on what a
phrase means, and the report can say how it was read.

Rules, written so a person can check them:
  more than / over / greater than / above / beyond / exceeding / later than / longer than   ->  strictly more (">")
  at least / no less than / N or more / N+ / minimum of                                       ->  N or more (">=")
  less than / under / below / fewer than / shorter than                                       ->  strictly less ("<")
  within / up to / at most / no more than / not more than / N or less                         ->  N or fewer ("<=")
  "a week late" with no wording around it                                                     ->  N or more, and the
                                                                                                 report says so
  N+ ("3+ days late")                                                                         ->  N or more (">=")
  a week = 7 days, a fortnight = 14, a month = 30. "working" or "business" days are counted on the project working
  calendar (app/services/workcal.py): Monday to Friday with no holidays unless the project holds its own calendar,
  and the report says which. A working week is the calendar's working days in a week (5 on Monday to Friday, 6 on
  Monday to Saturday), a working fortnight twice that, a working month 22 on a 5-day week.
  Two bounds in one request ("more than 7 days but less than 14 days late") are both applied: the lower bound is
  `op`/`n`, the upper bound is `op2`/`n2`, and the report states both. A range ("between 7 and 14 days", "7 to 14
  days", "7-14 days") includes both ends.

Numbers: digits, decimals ("1.5 weeks" = 10.5 days, kept exactly) and number words. Compound words ("twenty-one",
"one hundred and twenty") are turned into digits BEFORE any pattern runs, so "twenty-one" is 21 and never the range
"20 to 1".

`min_exclusive` is the calendar-day lower bound for tools that only know "more than N days": it never drops an item
the exact rule would keep (it can keep a few extra, which the exact filter then removes).
"""
import math
import re
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta

WORDS = {"zero": 0, "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
         "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
         "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
         "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_UNITS_W = {k: v for k, v in WORDS.items() if 1 <= v <= 9 and k not in ("a", "an")}
_TENS_W = {k: v for k, v in WORDS.items() if v in (20, 30, 40, 50, 60, 70, 80, 90)}
_TEENS_W = {k: v for k, v in WORDS.items() if 10 <= v <= 19}
_BELOW_100 = (r"(?:(?:" + "|".join(_TENS_W) + r")(?:[\s-]+(?:" + "|".join(_UNITS_W) + r"))?|" + "|".join(_TEENS_W)
              + r"|" + "|".join(_UNITS_W) + r")")
_COMPOUND = re.compile(
    r"\b(?:(?:a|" + "|".join(_UNITS_W) + r")\s+hundred(?:\s+(?:and\s+)?" + _BELOW_100 + r")?|(?:" + "|".join(_TENS_W)
    + r")[\s-]+(?:" + "|".join(_UNITS_W) + r"))\b", re.I)


def _word_value(chunk: str) -> int:
    """Value of a number-word phrase of up to 999: "twenty-one" 21, "one hundred and twenty" 120."""
    total, current = 0, 0
    for w in re.split(r"[\s-]+", chunk.lower()):
        if w == "and":
            continue
        if w == "hundred":
            total += max(current, 1) * 100
            current = 0
        else:
            current += WORDS.get(w, 0)
    return total + current


def words_to_digits(text: str) -> str:
    """Compound number words ("twenty-one", "a hundred", "one hundred and twenty") as digits. Single words stay."""
    return _COMPOUND.sub(lambda m: str(_word_value(m.group(0))), text)
UNIT_DAYS = {"day": 1, "week": 7, "fortnight": 14, "month": 30}
WORKING_UNIT_DAYS = {"day": 1, "week": 5, "fortnight": 10, "month": 22}  # "a working week" is 5 working days


def unit_days(working: bool, per_week: int = 5) -> dict[str, float]:
    """Days in a day / week / fortnight / month. Working units follow the calendar's working days per week."""
    if not working:
        return UNIT_DAYS
    if per_week == 5:
        return WORKING_UNIT_DAYS
    return {"day": 1, "week": per_week, "fortnight": 2 * per_week, "month": round(per_week * 4.4)}

_NUM = r"(?<![\d.])(?P<n>\d+(?:\.\d+)?|" + "|".join(sorted(WORDS, key=len, reverse=True)) + r")"
_QTY = (_NUM + r"(?:\s*\(\d+\))?[\s-]*(?:(?P<kind>calendar|working|business|work)[\s-]+)?"
        r"(?P<unit>days?|weeks?|fortnights?|months?)\b")
_LEAD: tuple[tuple[str, str], ...] = (
    (">=", r"at\s+least|no\s+less\s+than|not\s+less\s+than|a\s+minimum\s+of|minimum\s+of|min\.?\s+of|>=|\u2265"),
    ("<=", r"at\s+most|no\s+more\s+than|not\s+more\s+than|up\s+to|maximum\s+of|max\.?\s+of|within|inside|"
           r"<=|\u2264"),
    (">", r"more\s+than|greater\s+than|longer\s+than|later\s+than|in\s+excess\s+of|exceeding|beyond|above|over|>"),
    ("<", r"less\s+than|fewer\s+than|shorter\s+than|under|below|<"),
)
_TRAIL: tuple[tuple[str, str], ...] = (
    (">=", r"or\s+(?:more|longer|greater)|and\s+(?:over|above|more)|\+"),
    ("<=", r"or\s+(?:less|fewer|shorter)|and\s+(?:under|below)"),
)
_LATE = re.compile(r"\b(?:late|overdue|behind|slip(?:s|ped|ping|page)?|delay(?:s|ed|ing)?|outstanding|past\s+due|"
                   r"in\s+arrears|(?:gone\s+)?quiet|silent|waiting|miss(?:ed|es)\s+(?:the|their|its)\s+\w+\s+date|"
                   r"(?:due|required|planned)\s+date\s+(?:has\s+)?(?:passed|lapsed))\b")


@dataclass(frozen=True)
class Threshold:
    op: str  # ">", ">=", "<", "<="  (the lower bound when there are two)
    n: float  # in `unit`s as written (a whole number stays an int; "1.5 weeks" is 1.5)
    unit: str  # day | week | fortnight | month
    working: bool
    phrase: str  # the words found, as written
    bare: bool = False  # no operator word: "a week late"
    op2: str = ""  # the second bound ("... but less than 14 days"), always an upper bound; "" when there is one
    n2: float = 0
    unit2: str = ""
    per_week: int = 5  # working days in a week of the project calendar (a "working week" is this many working days)

    @staticmethod
    def _to_days(n: float, unit: str, working: bool, per_week: int = 5) -> float:
        return _whole(n * unit_days(working, per_week)[unit])

    def with_calendar(self, cal) -> "Threshold":  # noqa: ANN001 - a workcal.WorkCalendar
        """The same rule with "a working week" counted on the project calendar's working days."""
        return replace(self, per_week=cal.per_week) if cal is not None and self.working else self

    @property
    def days(self) -> float:
        return self._to_days(self.n, self.unit, self.working, self.per_week)

    @property
    def days2(self) -> float | None:
        return self._to_days(self.n2, self.unit2 or self.unit, self.working, self.per_week) if self.op2 else None

    @property
    def edges(self) -> tuple[float, ...]:
        """The day counts the rule is written around: an item exactly on one of them is an edge case."""
        return (self.days,) + ((self.days2,) if self.op2 else ())

    @property
    def min_exclusive(self) -> int | None:
        """Calendar lower bound for 'more than X days' tools, or None when the rule has no lower bound."""
        if self.op == ">":
            return math.floor(self.days)  # "more than 10.5 days": more than 10 keeps everything the exact rule keeps
        if self.op == ">=":
            return max(math.ceil(self.days) - 1, 0)
        return None

    @staticmethod
    def _holds(op: str, value: float, limit: float) -> bool:
        return {">": value > limit, ">=": value >= limit, "<": value < limit, "<=": value <= limit}[op]

    def qualifies(self, calendar_days: int, working_days: int | None = None) -> bool:
        """Does an item this late meet the rule? Uses working days when the rule is in working days.
        With two bounds, both must hold."""
        value = calendar_days
        if self.working:
            value = working_days if working_days is not None else calendar_days
        return self._holds(self.op, value, self.days) and (not self.op2 or self._holds(self.op2, value, self.days2))

    @property
    def rule_text(self) -> str:
        """The rule in a few words: 'more than 7 days late'."""
        kind = "working days" if self.working else "days"
        d = _g(self.days)
        if self.op2:
            low = {">": "more than", ">=": "at least"}[self.op]
            high = {"<": "fewer than", "<=": "at most"}[self.op2]
            return f"{low} {d} and {high} {_g(self.days2)} {kind} late"
        return {">": f"more than {d} {kind} late", ">=": f"{d} {kind} late or more",
                "<": f"fewer than {d} {kind} late", "<=": f"{d} {kind} late or fewer"}[self.op]

    @staticmethod
    def _edge_text(op: str, days: float, kind: str) -> str:
        days = _g(days)
        return {">": f"more than {days} {kind} late (an item exactly {days} {kind} late is NOT included)",
                ">=": f"{days} {kind} late or more (an item exactly {days} {kind} late IS included)",
                "<": f"fewer than {days} {kind} late (an item exactly {days} {kind} late is NOT included)",
                "<=": f"{days} {kind} late or fewer (an item exactly {days} {kind} late IS included)"}[op]

    @property
    def interpretation(self) -> str:
        """The sentence the report shows, with the edge case spelled out (calendar not known here)."""
        return self.explain()

    def explain(self, cal=None) -> str:  # noqa: ANN001 - a workcal.WorkCalendar
        """`interpretation`, saying which working calendar the working days follow when one is given."""
        kind = "working days" if self.working else "calendar days"
        what = self._edge_text(self.op, self.days, kind)
        if self.op2:
            what += " and " + self._edge_text(self.op2, self.days2, kind)
        notes = []
        for n, unit in ((self.n, self.unit), (self.n2, self.unit2 or self.unit)):
            if unit != "day" and (n or not notes):
                per = unit_days(self.working, self.per_week)[unit]
                what_unit = f"working {unit}" if self.working else unit
                notes.append(f"{_g(n)} {what_unit}{'s' if n != 1 else ''} = {_g(n * per)} "
                             f"{'working ' if self.working else ''}days")
            if not self.op2:
                break
        unit_note = f" ({'; '.join(notes)})" if notes else ""
        bare = (" There was no 'more than' or 'at least' wording, so Amber read it this way; say so if you meant "
                "exactly that many.") if self.bare else ""
        hol = ""
        if self.working:
            hol = (" Weekends are skipped; public holidays are not known to Amber." if cal is None else
                   f" Working days follow the project calendar: {cal.short}." if not cal.assumed else
                   " Working days are counted Monday to Friday with no holidays (assumed, no project calendar found).")
        return f"\"{self.phrase}\" was read as: {what}{unit_note}.{bare}{hol}"

    def as_dict(self) -> dict:
        d = asdict(self)
        d["days"], d["min_exclusive"], d["days2"] = self.days, self.min_exclusive, self.days2
        return d

    @classmethod
    def from_dict(cls, d: dict | None) -> "Threshold | None":
        if not d:
            return None
        try:
            t = cls(op=d["op"], n=_whole(float(d["n"])), unit=d["unit"], working=bool(d["working"]),
                    phrase=str(d.get("phrase") or ""), bare=bool(d.get("bare")), op2=str(d.get("op2") or ""),
                    n2=_whole(float(d.get("n2") or 0)), unit2=str(d.get("unit2") or ""),
                    per_week=int(d.get("per_week") or 5))
            t.days  # an unknown unit or operator is refused here, not later
            if t.op2:
                t.days2
            t._holds(t.op, 0, 0)
            return t
        except (KeyError, TypeError, ValueError):
            return None


def _whole(x: float) -> float:
    """A whole number as an int ("14.0" is 14), anything else rounded to 6 places so 1.1 * 7 stays 7.7."""
    x = round(float(x), 6)
    return int(x) if x == int(x) else x


def _g(x: float) -> str:
    return f"{x:g}"


def _number(token: str) -> float | None:
    if re.fullmatch(r"\d+(?:\.\d+)?", token):
        return _whole(float(token))
    return WORDS.get(token)


_UPPER, _LOWER = ("<", "<="), (">", ">=")
_CONJ = r"(?:\s*[,;]\s*|\s+)(?:(?:but|and|yet|while|though|however)\s+)?"
_LATEWORD = (r"(?:late|overdue|behind|delay(?:s|ed|ing)?|slip(?:s|ped|ping|page)?|pushed(?:\s+(?:back|out))?|"
             r"moved\s+(?:back|out)|past\s+due|outstanding|in\s+arrears|running\s+late)")
# words that say a number is a REPLY AGE or a LOOK-AHEAD, not lateness: "not replied in more than 3 days",
# "arrive within 10 days", "due in the next 14 days"
_NOT_LATENESS = re.compile(r"\b(?:repl(?:y|ied|ies|ying)|respon(?:d|ded|se|ses)|answer(?:ed|s)?|heard|hear|contact(?:ed)?|"
                           r"in\s+touch|arriv\w*|due\s+(?:in|within)|in\s+the\s+next|silent|quiet|waiting)\b")


def _build(op: str, m: re.Match, text: str, start: int, bare: bool = False) -> Threshold | None:
    n = _number(m.group("n"))
    if n is None:
        return None
    unit = m.group("unit").rstrip("s")
    kind = m.group("kind") or ""
    return Threshold(op, n, unit, kind in ("working", "business", "work"), text[start:m.end()].strip(), bare)


_RANGE_UNIT = r"days?|weeks?|fortnights?|months?"
_RANGE_N = r"\d+(?:\.\d+)?|" + "|".join(sorted(WORDS, key=len, reverse=True))
_RANGE = re.compile(
    rf"(?<![\w.\-/])(?:(?P<between>between)\s+|from\s+)?(?P<a>{_RANGE_N})\s*"
    rf"(?:(?P<kinda>calendar|working|business|work)\s+)?(?P<ua>{_RANGE_UNIT})?\s*(?P<join>and|to|-|\u2013)\s*"
    rf"(?P<b>{_RANGE_N})[\s-]*(?:(?P<kindb>calendar|working|business|work)[\s-]+)?(?P<ub>{_RANGE_UNIT})\b")


def _ranges(text: str) -> list[tuple[int, int, Threshold]]:
    """"between 7 and 14 days", "7 to 14 days", "7-14 days": both ends included. "and" needs "between"."""
    out = []
    for m in _RANGE.finditer(text):
        if (m["join"] == "and") != bool(m["between"]):
            continue
        a, b = _number(m["a"]), _number(m["b"])
        if a is None or b is None:
            continue
        ub = m["ub"].rstrip("s")
        ua = (m["ua"] or ub).rstrip("s")
        working = (m["kindb"] or m["kinda"] or "") in ("working", "business", "work")
        lo, hi = sorted(((a, ua), (b, ub)), key=lambda x: Threshold._to_days(x[0], x[1], working))
        out.append((m.start(), m.end(), Threshold(">=", lo[0], lo[1], working, m.group(0).strip(), False,
                                                  "<=", hi[0], hi[1])))
    return out


def _candidates(text: str) -> list[tuple[int, int, Threshold]]:
    """Every duration rule in the text as (start, end, rule), the earliest wording first."""
    found: list[tuple[int, int, Threshold]] = []
    for op, lead in _LEAD:
        for m in re.finditer(rf"(?<![\w])(?:{lead})\s*(?:an?\s+)?{_QTY}", text):
            if t := _build(op, m, text, m.start()):
                found.append((m.start(), m.end(), t))
    for op, trail in _TRAIL:
        for m in re.finditer(rf"{_QTY}\s*(?:{trail})", text):
            if t := _build(op, m, text, m.start()):
                found.append((m.start(), m.end(), t))
    # "3+ days late": the plus sits between the number and the unit
    plus = (_NUM + r"\s*\+\s*(?:(?P<kind>calendar|working|business|work)[\s-]+)?(?P<unit>days?|weeks?|fortnights?|months?)\b")
    for m in re.finditer(plus, text):
        if t := _build(">=", m, text, m.start()):
            found.append((m.start(), m.end(), t))
    found += _ranges(text)
    # the earliest wording wins ("no more than" starts before the "more than" inside it)
    found.sort(key=lambda c: (c[0], -len(c[2].phrase)))
    return found


def _second_bound(text: str, start: int, end: int, first: Threshold) -> tuple[int, int, Threshold] | None:
    """A second bound next to the first, in the opposite direction: "... but less than 14 days", or
    "more than 7 but less than 14 days" (the first has no unit of its own). Returns (start, end, merged rule)."""
    lower_first = first.op in _LOWER
    wanted = _UPPER if lower_first else _LOWER
    unit_pat = r"(?:(?P<kind>calendar|working|business|work)[\s-]+)?(?P<unit>days?|weeks?|fortnights?|months?)\b"
    # after: "more than 7 days [late] but less than 14 days"
    for op, lead in _LEAD:
        if op not in wanted:
            continue
        m = re.compile(rf"(?:\s*{_LATEWORD})?{_CONJ}(?:{lead})\s*(?:an?\s+)?{_QTY}").match(text, end)
        if m and (n2 := _number(m.group("n"))) is not None:
            unit2 = m.group("unit").rstrip("s")
            working = first.working or (m.group("kind") or "") in ("working", "business", "work")
            lo, hi = ((first.op, first.n, first.unit), (op, n2, unit2)) if lower_first else (
                (op, n2, unit2), (first.op, first.n, first.unit))
            return start, m.end(), Threshold(lo[0], lo[1], lo[2], working, text[start:m.end()].strip(),
                                             False, hi[0], hi[1], hi[2])
    # before: "more than 7 but less than 14 days": the earlier bound may have no unit, it shares the later one
    for op, lead in _LEAD:
        if op not in wanted:
            continue
        pat = re.compile(rf"(?<![\w])(?:{lead})\s*(?:an?\s+)?{_NUM}(?:\s*\(\d+\))?[\s-]*(?:{unit_pat})?"
                         rf"(?:\s*{_LATEWORD})?{_CONJ}$")
        for m in pat.finditer(text, 0, start):
            n2 = _number(m.group("n"))
            if n2 is None:
                continue
            unit2 = (m.group("unit") or first.unit).rstrip("s")
            working = first.working or (m.group("kind") or "") in ("working", "business", "work")
            lo, hi = ((first.op, first.n, first.unit), (op, n2, unit2)) if lower_first else (
                (op, n2, unit2), (first.op, first.n, first.unit))
            return m.start(), end, Threshold(lo[0], lo[1], lo[2], working, text[m.start():end].strip(), False,
                                             hi[0], hi[1], hi[2])
    return None


def _sits_with_lateness(text: str, start: int, end: int) -> bool:
    """Is the quantity written next to a lateness word? One rule, three places the word can be:
      after   "7 days late", "10 days behind schedule", "7 days in arrears"
      before  "slipped by more than 10 days", "a delay of more than 10 days", "outstanding for more than 10 days",
              "overdue since more than a week", "required date passed more than 7 days ago",
              "missed their due date by more than 7 days"
      before a bracket  "overdue submittals (more than 7 days)"
    A reply-age or look-ahead word between the lateness word and the bracket ("late submittals not replied to
    (more than 3 days)") cancels the bracket reading; the nearer readings need no such check because the lateness
    word touches the number."""
    if re.match(rf"\s*(?:(?:and|or)\s+)?(?:{_LATEWORD}|past\s+(?:the|their|its)\s+\w+\s+date)\b", text[end:]):
        return True
    before = text[max(0, start - 60):start]
    if re.search(rf"\b{_LATEWORD}(?:\s+(?:by|for|of|since|than|over|in))?\s*[,:-]?\s*$", before):
        return True
    if re.search(r"\b(?:passed|lapsed|expired|elapsed)\s*$", before):
        return True
    if re.search(r"\bmiss(?:ed|es)?\b[^.;,]{0,40}\bby\s*$", before):
        return True
    if m := re.search(rf"\b{_LATEWORD}\b([^.;:()]{{0,40}})\(\s*$", before):
        if not _NOT_LATENESS.search(m.group(1)):
            return True
    return bool(re.search(rf"\b{_LATEWORD}\b", text[start:end]))


def parse_threshold(instruction: str, *, late_only: bool = False) -> Threshold | None:
    """The first duration rule in the instruction, or None. Only used where the request is about being late.
    `late_only`: take a rule only when its number sits with a lateness word (late, overdue, behind, delay, slip,
    outstanding, "missed ... by", "passed ... ago"), so "not replied in more than 3 days" or "arrive within 10 days"
    is not read as "3 days late" or "10 days late"."""
    text = words_to_digits(re.sub(r"\s+", " ", (instruction or "").lower()))
    for start, end, t in _candidates(text):
        pair = None if t.op2 else _second_bound(text, start, end, t)
        if pair:
            start, end, t = pair
        if not late_only or _sits_with_lateness(text, start, end):
            return t
    # no operator word: "a week late", "ten days overdue", "5-day delay"
    for m in re.finditer(_QTY + r"(?:\s+of)?\s*(?=(?:late|overdue|behind|delay|slip|past\s+due|outstanding))", text):
        t = _build(">=", m, text, m.start(), bare=True)
        if t:
            return t
    return None


def mentions_lateness(instruction: str) -> bool:
    return bool(_LATE.search((instruction or "").lower()))


# ---------------------------------------------------------------- counting days
def working_days_between(start: date, end: date, cal=None) -> int:  # noqa: ANN001 - a workcal.WorkCalendar
    """Working days after `start` up to and including `end` (0 when end is not later than start). Without a calendar:
    Monday to Friday, no holidays."""
    if cal is not None:
        return cal.working_between(start, end)
    if end <= start:
        return 0
    days = (end - start).days
    full, extra = divmod(days, 7)
    count = full * 5
    d = start + timedelta(days=full * 7)
    for _ in range(extra):
        d += timedelta(days=1)
        if d.weekday() < 5:
            count += 1
    return count

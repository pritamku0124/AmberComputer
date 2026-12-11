"""Dates written by people, read by rules.

Meeting minutes and action logs write due dates in many ways:

    by Fri 26th February        5th March 2027        26/02/2027        2027-03-05        Mar 5        w/c 8 March

`find_dates(text, ref)` returns every date it can read, with where it sits in the text. Rules:
  * A date with a year is taken as written.
  * A date with no year takes its year from the weekday if one is written ("Fri 26th February" is the year
    in which 26 February is a Friday, the one nearest the reference date). Without a weekday it is the year
    that puts the date nearest the reference date (the meeting date, or today). When the weekday written does not
    fit that day in any nearby year, the date is read without it and the reading is flagged in `note`.
  * 5/3/2027 is read day first (5 March). If the day is 13 or more, it can only be day first. If both numbers are
    12 or less the reading is flagged `ambiguous`, so the caller can say so.
  * 05.03.2027 and 05.03.27 (dots) are always day first. 26-Feb-2027, 26.Feb.2027, "Feb 26, 2027" and 2027/03/05 are
    read as written. `order` ("dmy" | "mdy") settles 5/3/2027 when the caller knows the locale; without it the date is
    read day first and flagged `ambiguous`.
  * A week number is a week, not a day: "week 51", "wk 51/2027", "KW 51", "CW51", "2027-W51" are ISO weeks. The date
    returned is the Friday of that week, `period` is "week" and `note` says so, so a caller can say the vendor gave a
    week. "end of the month", "end of March", "month end", "EOM" are the last day of that month (`period` "month_end").
Nothing is guessed silently: a phrase that cannot be read is simply not returned.
"""
import re
from dataclasses import dataclass
from datetime import date, timedelta

_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"), 1)}
_MON = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
        r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_DOW = r"(?:(mon|tues?|wed|thu(?:rs?)?|fri|sat|sun)[a-z]*\.?,?\s+)?"

_ISO = re.compile(r"(?<![\d./-])(\d{4})([-/.])(\d{1,2})\2(\d{1,2})(?![\d/])")
_NUMERIC = re.compile(r"(?<![\d./-])(\d{1,2})([/.-])(\d{1,2})\2(\d{2}|\d{4})(?![\d/])")
_YEAR_AFTER = r"(?:\.?,?\s+(\d{4})(?!\d)|[-/.](\d{4})(?!\d)|\s*['\u2019](\d{2})(?!\d))"
_D_MON = re.compile(rf"(?<![\w/]){_DOW}(\d{{1,2}})(?:st|nd|rd|th)?(?:\s+(?:of\s+)?|[-.])" + _MON
                    + rf"\b(?:{_YEAR_AFTER}|\.)?", re.I)
_D_MON_YY = re.compile(rf"(?<![\w/]){_DOW}(\d{{1,2}})-{_MON}-(\d{{2}})(?![\d-])", re.I)  # 26-Feb-27
_MON_D = re.compile(rf"(?<![\w/]){_DOW}\b{_MON}\b\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?![\d:])(?:,?\s+(\d{{4}})(?!\d))?", re.I)
WEEK_COMMENCING = re.compile(r"\b(?:w/c|wc|w\.c\.|week\s+commencing|week\s+of)\s*$", re.I)


_MON_NAME = _MON.replace("(", "(?:", 1)  # the same months without a capture group (for look-aheads)
_MON_NAMED = _MON.replace("(", "(?P<mon>", 1)
_WEEK = re.compile(
    rf"(?<![\w/])(?:(?:calendar\s+)?(?:week|wk|kw|cw)\.?\s*(?:no\.?|number|nr\.?|#)?\s*(?P<w>\d{{1,2}})(?!\d)"
    rf"(?!\s*(?:st|nd|rd|th)\b)(?!\s+(?:of\s+)?{_MON_NAME}\b)(?!\s+(?:pallets?|units?|pcs|pieces|items?|crates?|boxes|trucks?|loads?|lots?)\b)(?:\s*[/,'\u2019-]\s*(?P<wy>\d{{4}})(?!\d))?"
    rf"|(?P<iy>\d{{4}})[-\s]?W(?P<iw>\d{{2}})(?!\d))", re.I)
_EOM = re.compile(
    rf"(?<![\w/])(?:(?:the\s+)?end\s+of\s+(?:(?:(?P<next>next|this|the)\s+)?month|{_MON_NAMED}(?:,?\s+(?P<y>\d{{4}})(?!\d))?)"
    r"|(?:the\s+)?month[- ]end|EOM)(?![\w])", re.I)


@dataclass(frozen=True)
class FoundDate:
    value: date
    raw: str
    start: int
    end: int
    has_year: bool
    ambiguous: bool = False  # 5/3/2027 could be 5 March or 3 May: read as 5 March
    week_commencing: bool = False  # "w/c 8 March": the date is the Monday the week starts, not a deadline day
    note: str = ""  # how the date was read when that needs saying ("weekday does not fit", "read day first")
    period: str = ""  # "week" or "month_end" when the text gave a period, not a day: `value` is its last day used
    period_start: date | None = None
    period_end: date | None = None


WINDOW_DAYS = 400  # a weekday only fixes the year when that year is close to the reference date


def _make(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _year_for(month: int, day: int, ref: date, weekday: int | None) -> tuple[date | None, str]:
    """(the date, a note) for a day and month written without a year: right weekday if given, else nearest to `ref`."""
    candidates = [c for y in range(ref.year - 2, ref.year + 3) if (c := _make(y, month, day))
                  if abs((c - ref).days) <= WINDOW_DAYS]
    candidates = candidates or [c for y in range(ref.year - 2, ref.year + 3) if (c := _make(y, month, day))]
    note = ""
    if weekday is not None:
        fitting = [c for c in candidates if c.weekday() == weekday]
        if fitting:
            candidates = fitting
        else:
            note = "the weekday written does not fit that date in nearby years; read without it"
    return (min(candidates, key=lambda c: abs((c - ref).days)) if candidates else None), note


def _add_named(add, m: re.Match, y: str | None, mon: int, d: int, ref: date, wd: int | None) -> None:
    if y:
        add(m, _make(int(y), mon, d), True)
    else:
        value, note = _year_for(mon, d, ref, wd)
        add(m, value, False, note=note)


def _year2(y: int) -> int:
    return y + 2000 if y < 100 else y


def _iso_week_monday(year: int, week: int) -> date | None:
    try:
        return date.fromisocalendar(year, week, 1)
    except ValueError:
        return None


def _week_year(week: int, ref: date) -> int:
    """The year in which ISO week `week` falls nearest to `ref` (a week written without a year)."""
    best = None
    for y in (ref.year - 1, ref.year, ref.year + 1):
        mon = _iso_week_monday(y, week)
        if mon and (best is None or abs((mon - ref).days) < abs((best[1] - ref).days)):
            best = (y, mon)
    return best[0] if best else ref.year


def _month_end(y: int, m: int) -> date:
    return date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)


def find_dates(text: str, ref: date, order: str | None = None) -> list[FoundDate]:
    """Every date written in `text`, in reading order. `ref` is the day the text was written (or today).
    `order` ("dmy" or "mdy") is how 5/3/2027 is read when the caller knows the locale; None reads day first and
    flags the date `ambiguous` when both numbers could be the month."""
    s = (text or "").replace("\u2013", "-").replace("\u2014", "-").replace("\u00a0", " ")
    taken: list[tuple[int, int]] = []
    out: list[FoundDate] = []
    mdy = order == "mdy"

    def free(a: int, b: int) -> bool:
        return not any(a < y and x < b for x, y in taken)

    def add(m: re.Match, value: date | None, has_year: bool, ambiguous: bool = False, note: str = "",
            **period) -> None:
        if value is None or not free(*m.span()):
            return
        taken.append(m.span())
        wc = bool(WEEK_COMMENCING.search(s[max(0, m.start() - 16):m.start()]))
        if ambiguous and not note:
            note = "written as day/month: read day first"
        out.append(FoundDate(value, m[0].strip(), m.start(), m.end(), has_year, ambiguous, wc, note, **period))

    for m in _ISO.finditer(s):
        add(m, _make(int(m[1]), int(m[3]), int(m[4])), True)
    for m in _NUMERIC.finditer(s):
        a, sep, b, y = int(m[1]), m[2], int(m[3]), _year2(int(m[4]))
        if a > 12:  # can only be day first
            add(m, _make(y, b, a), True)
        elif b > 12:  # can only be month first
            add(m, _make(y, a, b), True)
        elif sep == "." or not mdy:  # dotted dates are day first everywhere
            add(m, _make(y, b, a), True, ambiguous=a != b and sep != ".")
        else:
            add(m, _make(y, a, b), True, note="read month first (the locale writes month first)")
    for m in _D_MON_YY.finditer(s):
        wd = _WEEKDAYS.get(m[1].lower()[:3]) if m[1] else None
        add(m, _make(_year2(int(m[4])), _MONTHS[m[3][:3].lower()], int(m[2])), True)
    for m in _D_MON.finditer(s):
        dow, d, mon = m[1], int(m[2]), _MONTHS[m[3][:3].lower()]
        y = m[4] or m[5] or (_year2(int(m[6])) if m[6] else None)
        wd = _WEEKDAYS.get(dow.lower()[:3]) if dow else None
        _add_named(add, m, str(y) if y else None, mon, d, ref, wd)
    for m in _MON_D.finditer(s):
        dow, mon, d, y = m[1], _MONTHS[m[2][:3].lower()], int(m[3]), m[4]
        wd = _WEEKDAYS.get(dow.lower()[:3]) if dow else None
        _add_named(add, m, y, mon, d, ref, wd)
    for m in _EOM.finditer(s):
        if m.group("next") and m.group("next").lower() == "next":
            y, mo = ref.year + (ref.month == 12), ref.month % 12 + 1
            has_year = True
        elif not m.group("mon"):  # "end of (this|the) month", "month end", "EOM"
            y, mo, has_year = ref.year, ref.month, True
        else:
            mo = _MONTHS[m.group("mon")[:3].lower()]
            if m.group("y"):
                y, has_year = int(m.group("y")), True
            else:
                # no year: the first such month end that is not more than a month in the past (a promise looks forward)
                y, has_year = next((c for c in (ref.year - 1, ref.year, ref.year + 1)
                                    if (_month_end(c, mo) - ref).days >= -31), ref.year + 1), False
        last = _month_end(y, mo)
        add(m, last, has_year, note=f"end of the month: the last day, {last.day} {last:%B %Y}, is used",
            period="month_end", period_start=date(y, mo, 1), period_end=last)
    for m in _WEEK.finditer(s):
        week = int(m.group("w") or m.group("iw") or 0)
        year = int(m.group("wy") or m.group("iy") or 0) or None
        if not 1 <= week <= 53:
            continue
        y = year or _week_year(week, ref)
        mon = _iso_week_monday(y, week)
        if mon is None:
            continue
        fri, sun = mon + timedelta(days=4), mon + timedelta(days=6)
        add(m, fri, bool(year), note=(f"week {week} of {y} ({mon.day} {mon:%b} to {sun.day} {sun:%b %Y}): the vendor "
                                      f"gave a week, not a day; its Friday, {fri.day} {fri:%b %Y}, is used"
                                      + ("" if year else f"; no year was written, {y} is the nearest")),
            period="week", period_start=mon, period_end=sun)
    return sorted(out, key=lambda f: f.start)


_CUE = re.compile(r"\b(?:by|due|before|until|till|deadline|no later than|NLT|target|w/c|wc|week commencing)\b", re.I)


def deadline_of(text: str, ref: date) -> FoundDate | None:
    """The due date in a piece of text. A date that follows "by / due / before / deadline" wins; otherwise the LAST
    date written is the deadline ("raised 3 Feb, 26 Feb"). A "w/c" date counts as the end of that week (Friday)."""
    found = find_dates(text, ref)
    if not found:
        return None
    cued = [f for f in found if _CUE.search(text[max(0, f.start - 14):f.start])]
    pick = (cued or found)[-1]
    if pick.week_commencing:
        return FoundDate(pick.value + timedelta(days=4), pick.raw, pick.start, pick.end, pick.has_year,
                         pick.ambiguous, True, pick.note or "week commencing: the Friday of that week is used")
    return pick


def fmt(d: date | str | None) -> str:
    """5 Mar 2027 (the form people read; the claims checker reads it back as the same date)."""
    if d is None:
        return "no date"
    if isinstance(d, str):
        d = date.fromisoformat(d)
    return f"{d.day} {d:%b %Y}"


# ---------------------------------------------------------------- which order does a numeric date use?
_MDY_PLACES = re.compile(r"\b(?:usa|u\.s\.a?\.?|united\s+states|america|philippines|micronesia|palau)\b|, ?us\b|\.us\b|"
                         r"\b(?:texas|california|florida|new\s+york|illinois|ohio|georgia|virginia|washington|nevada|"
                         r"arizona|colorado|massachusetts|pennsylvania|houston|dallas|chicago|boston|seattle|atlanta|"
                         r"denver|phoenix|los\s+angeles|san\s+francisco|san\s+diego|miami|manila)\b", re.I)
_DMY_PLACES = re.compile(r"\b(?:uk|u\.k\.|united\s+kingdom|england|scotland|wales|ireland|india|uae|emirates|dubai|"
                         r"abu\s+dhabi|saudi|qatar|doha|kuwait|bahrain|oman|australia|new\s+zealand|singapore|malaysia|"
                         r"indonesia|thailand|vietnam|pakistan|bangladesh|sri\s+lanka|nepal|south\s+africa|kenya|nigeria|"
                         r"egypt|jordan|turkey|germany|france|spain|italy|netherlands|belgium|poland|sweden|norway|"
                         r"denmark|finland|portugal|austria|switzerland|czech|greece|brazil|argentina|chile|mexico|"
                         r"hong\s+kong|london|manchester|mumbai|delhi|bangalore|chennai|pune|riyadh|jeddah|sydney|"
                         r"melbourne|auckland|johannesburg|nairobi)\b", re.I)


def locale_order(hint: str | None) -> str | None:
    """"dmy" or "mdy" from a place name (a project location, a country), or None when the place says nothing.
    Used only to settle 5/3/2027 when the text itself has no clue (see `detect_order`)."""
    text = hint or ""
    if _MDY_PLACES.search(text):
        return "mdy"
    return "dmy" if _DMY_PLACES.search(text) else None


def detect_order(text: str) -> str | None:
    """"dmy" or "mdy" when the numeric dates in `text` can only be read one way (a 25/12/2026 is day first, a
    12/25/2026 month first, a 25.12.2026 day first), or None when none does or they disagree."""
    seen = set()
    for m in _NUMERIC.finditer(text or ""):
        a, sep, b = int(m[1]), m[2], int(m[3])
        if sep == "." or a > 12 >= b:
            seen.add("dmy")
        elif b > 12 >= a:
            seen.add("mdy")
    return seen.pop() if len(seen) == 1 else None

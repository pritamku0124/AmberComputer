"""The project working calendar: which days of the week are worked and which dates are project holidays.

Every count of working days in the app (days overdue, "more than 10 working days", review periods, float) goes through
one `WorkCalendar`, so the answers agree and the report can say once which calendar was used.

    cal = load_calendar(db, project_id)       the project's own calendar, else Monday to Friday with no holidays
    cal.working_between(start, end)           working days after `start` up to and including `end`
    cal.add_working_days(start, n)            the date n working days after `start`
    cal.statement()                           one sentence for the report ("assumed Monday to Friday, no holidays")

Where the calendar comes from (first one found wins, and the report names it):
  1. a setting for the project: the app setting "calendar:<project id>" or "calendar", e.g.
     {"workdays": ["sun","mon","tue","wed","thu"], "holidays": ["2027-01-01", "2027-03-20"]}
  2. a project document whose type, title, file name or tags say calendar / working days / working week / holidays
     (or whose first lines do): the working week and the holiday dates are read from its text
  3. the project description, only for an explicit "working week: ..." statement
  4. nothing found: Monday to Friday, no holidays, and the report says it was assumed.

Reading the text (plain rules a person can check):
  working week   "Monday to Saturday", "Mon-Sat", "Sunday through Thursday", "working days: Sun, Mon, Tue, Wed, Thu",
                 "Friday and Saturday are non-working", "weekend: Fri-Sat", "6-day week" (Monday to Saturday, said so),
                 "Saturdays are working days"
  holidays       every date in a line that names a holiday, closure or non-working day, and every dated line under a
                 "Holidays" heading until the next blank line; "24-26 December 2026" and "24 Dec to 1 Jan" are ranges.
  date order     day first unless the project location says otherwise or an unambiguous date in the document shows month
                 first; when nothing settles an all-numeric date the calendar says so.
A calendar that cannot be read is not guessed: the default is used and the report says the document was not understood.
"""
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AppSetting, Project, ProjectDocument
from app.textdates import detect_order, find_dates, locale_order

DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MON_FRI = (0, 1, 2, 3, 4)
_DAY_RX = r"(mon(?:day)?s?|tue(?:s(?:day)?)?s?|wed(?:nesday)?s?|thu(?:r(?:s(?:day)?)?)?s?|fri(?:day)?s?|sat(?:urday)?s?|sun(?:day)?s?)"
_DAY_INDEX = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
MAX_LISTED_HOLIDAYS = 8


def _day(token: str) -> int:
    return _DAY_INDEX[token.lower()[:3]]


@dataclass(frozen=True)
class WorkCalendar:
    workdays: tuple[int, ...] = MON_FRI
    holidays: frozenset = frozenset()
    source: str = ""  # "" = nothing found, the default is assumed
    document_id: str | None = None
    notes: tuple[str, ...] = ()  # things the reader had to decide ("holiday dates read day first")

    # ------------------------------------------------------------ the days
    @property
    def assumed(self) -> bool:
        return not self.source

    @property
    def per_week(self) -> int:
        return len(self.workdays) or 5

    def is_working(self, d: date) -> bool:
        return d.weekday() in self.workdays and d not in self.holidays

    def working_between(self, start: date, end: date) -> int:
        """Working days after `start` up to and including `end` (0 when `end` is not later than `start`)."""
        if end <= start:
            return 0
        days = (end - start).days
        full, extra = divmod(days, 7)
        count = full * len(self.workdays)
        d = start + timedelta(days=full * 7)
        for _ in range(extra):
            d += timedelta(days=1)
            if d.weekday() in self.workdays:
                count += 1
        count -= sum(1 for h in self.holidays if start < h <= end and h.weekday() in self.workdays)
        return max(count, 0)

    def add_working_days(self, start: date, n: int) -> date:
        """The date `n` working days after `start` (n = 0 gives `start`). With no working day in the week the
        calendar is treated as Monday to Friday, so this always ends."""
        wd = self.workdays or MON_FRI
        d, left = start, n
        for _ in range(max(n, 0) * 14 + 400):
            if left <= 0:
                break
            d += timedelta(days=1)
            if d.weekday() in wd and d not in self.holidays:
                left -= 1
        return d

    def subtract_working_days(self, end: date, n: int) -> date:
        """The date `n` working days before `end`."""
        wd = self.workdays or MON_FRI
        d, left = end, n
        for _ in range(max(n, 0) * 14 + 400):
            if left <= 0:
                break
            d -= timedelta(days=1)
            if d.weekday() in wd and d not in self.holidays:
                left -= 1
        return d

    def last_working_day_of(self, start: date, end: date) -> date:
        """The last working day in [start, end] (`end` itself if none)."""
        d = end
        while d >= start:
            if self.is_working(d):
                return d
            d -= timedelta(days=1)
        return end

    def calendar_days_for_working(self, start: date, n: int) -> int:
        """How many calendar days `n` working days after `start` span."""
        return (self.add_working_days(start, n) - start).days

    # ------------------------------------------------------------ the words
    @property
    def week_text(self) -> str:
        days = sorted(self.workdays)
        if not days:
            return "no working days"
        if len(days) == 7:
            return "every day of the week"
        for first in days:  # one run of days (a week that wraps past Sunday counts: Sunday to Thursday)
            run = [(first + i) % 7 for i in range(len(days))]
            if sorted(run) == days:
                return DAY_NAMES[run[0]] if len(run) == 1 else f"{DAY_NAMES[run[0]]} to {DAY_NAMES[run[-1]]}"
        return ", ".join(DAY_NAMES[i] for i in days)

    def holiday_text(self, limit: int = MAX_LISTED_HOLIDAYS) -> str:
        hs = sorted(self.holidays)
        if not hs:
            return "no holidays"
        shown = ", ".join(f"{h.day} {h:%b %Y}" for h in hs[:limit])
        more = f" and {len(hs) - limit} more" if len(hs) > limit else ""
        return f"{len(hs)} holiday{'s' if len(hs) != 1 else ''} ({shown}{more})"

    def statement(self) -> str:
        """The one sentence the report carries about the calendar."""
        if self.assumed:
            return ("Working calendar: assumed Monday to Friday, no holidays (the project records hold no working "
                    "calendar; add one as a project document or setting if the site works other days).")
        text = f"Working calendar used: {self.week_text}, {self.holiday_text()}, from {self.source}."
        return text + ("" if not self.notes else " " + " ".join(n if n.endswith(".") else n + "." for n in self.notes))

    @property
    def short(self) -> str:
        return (f"{self.week_text}, no holidays (assumed)" if self.assumed
                else f"{self.week_text}, {self.holiday_text()}")

    def as_dict(self) -> dict:
        return {"workdays": [DAY_NAMES[i] for i in sorted(self.workdays)], "week": self.week_text,
                "holidays": [h.isoformat() for h in sorted(self.holidays)], "assumed": self.assumed,
                "source": self.source or "assumed: no calendar in the project records",
                "document_id": self.document_id, "notes": list(self.notes), "statement": self.statement()}


DEFAULT_CALENDAR = WorkCalendar()


# ---------------------------------------------------------------- reading text
_RANGE = re.compile(rf"\b{_DAY_RX}\.?\s*(?:-|to|through|thru|until|till|–)\s*{_DAY_RX}\b", re.I)
_SEP = r"(?:\s*(?:,|/|&|\+|and)\s*|\s+|$)"
_LIST_AFTER_WORKING = re.compile(
    rf"(?:working|work|operating|business)\s+(?:days?|week)\s*(?:is|are|:|=|-)\s*((?:{_DAY_RX}{_SEP}){{2,7}})", re.I)
_NONWORK_BEFORE = re.compile(
    rf"(?<![\w-])((?:{_DAY_RX}{_SEP}){{1,3}})\s*(?:are|is|=)?\s*(?:the\s+)?(?:non[- ]?working|weekend|rest\s+days?|"
    r"days?\s+off|off\s+days?|not\s+(?:a\s+)?(?:working|worked))", re.I)
_NONWORK_AFTER = re.compile(
    rf"(?:weekends?|non[- ]?working\s+days?|rest\s+days?|days?\s+off|off\s+days?)\s*(?:is|are|:|=|-)\s*"
    rf"((?:{_DAY_RX}{_SEP}){{1,3}}|{_DAY_RX}\s*(?:-|to|through|thru)\s*{_DAY_RX})", re.I)
_N_DAY_WEEK = re.compile(r"\b(\d|one|two|three|four|five|six|seven)[- ]day\s+(?:working\s+|work\s+)?week\b", re.I)
_SAT_WORKS = re.compile(r"\bsaturdays?\s+(?:is|are|will\s+be|=)?\s*(?:a\s+)?(?:normal\s+)?working(?:\s+days?)?\b|"
                        r"\bworking\s+(?:on\s+)?saturdays?\b", re.I)
_SUN_OFF = re.compile(r"\bsundays?\s+(?:is|are)?\s*(?:a\s+)?(?:non[- ]?working|rest\s+day|day\s+off)\b", re.I)
_HOLIDAY_WORD = re.compile(r"\b(?:holidays?|non[- ]?working\s+days?|bank\s+holidays?|public\s+holidays?|closures?|"
                           r"shut\s?downs?|site\s+closed|closed|days?\s+off|festivals?|national\s+day|eid|diwali|"
                           r"christmas|new\s+year)\b", re.I)
_HEADING = re.compile(r"^\W*(?:(?:public|bank|national|project|site|statutory|official)\s+)?"
                      r"(?:holidays?|non[- ]?working\s+days?|days?\s+off|closures?|shut\s?downs?)\b[^.\n]{0,40}$", re.I)
_MON = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
        r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_DAY_RANGE = re.compile(rf"(?<![\w/])(\d{{1,2}})(?:st|nd|rd|th)?\s*(?:-|to|through|thru|–)\s*(\d{{1,2}})(?:st|nd|rd|th)?"
                        rf"\s+(?:of\s+)?({_MON})\b\.?(?:,?\s+(\d{{4}}))?", re.I)
_META_BEFORE = re.compile(r"\b(?:issued|dated|revision|rev\.?|valid|updated|prepared|effective|version|printed|"
                          r"approved|signed)\b[^.\n]{0,20}$", re.I)
_DATE_GAP_RANGE = re.compile(r"^\s*(?:to|until|till|through|thru|-)\s*$", re.I)
_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def _days_in(text: str) -> list[int]:
    return [_day(m.group(1)) for m in re.finditer(_DAY_RX, text, re.I)]


def _run(a: int, b: int) -> tuple[int, ...]:
    """The days from a to b going forward through the week (Sunday to Thursday wraps)."""
    out, d = [a], a
    while d != b and len(out) < 7:
        d = (d + 1) % 7
        out.append(d)
    return tuple(out)


def parse_workdays(text: str) -> tuple[tuple[int, ...] | None, str]:
    """(the working week or None, a note about how it was read). Only explicit statements count."""
    t = re.sub(r"[ \t]+", " ", text or "")
    note = ""
    work: tuple[int, ...] | None = None
    for line in re.split(r"[\n.;]+", t):
        if not re.search(r"\b(?:work\w*|week|operat\w*|business|weekend|rest\s+days?|days?\s+off|off\s+days?)\b", line, re.I):
            continue
        if (m := _LIST_AFTER_WORKING.search(line)):
            days = tuple(dict.fromkeys(_days_in(m.group(1))))
            if len(days) >= 2:
                work = days
                break
        rng = _RANGE.search(line)
        if rng and re.search(r"\b(?:work\w*|operat\w*|business|week)\b", line[:rng.start()], re.I) \
                and not re.search(r"\b(?:weekend|non[- ]?working|rest|days?\s+off)\W*$", line[:rng.start()], re.I):
            work = _run(_day(rng.group(1)), _day(rng.group(2)))
            break
        if (m := _NONWORK_AFTER.search(line)) or (m := _NONWORK_BEFORE.search(line)):
            span = m.group(1)
            r2 = _RANGE.search(span)
            off = set(_run(_day(r2.group(1)), _day(r2.group(2)))) if r2 else set(_days_in(span))
            if off and len(off) < 7:
                work = tuple(d for d in range(7) if d not in off)
                break
    if work is None:
        if (m := _N_DAY_WEEK.search(t)):
            n = int(m.group(1)) if m.group(1).isdigit() else _NUM_WORDS[m.group(1).lower()]
            if n == 5:
                work, note = MON_FRI, ""
            elif n == 6:
                work, note = MON_FRI + (5,), "a 6-day week was read as Monday to Saturday"
            elif n == 7:
                work = tuple(range(7))
    if work is not None:
        if _SAT_WORKS.search(t) and 5 not in work and len(work) < 7:
            work = tuple(sorted(set(work) | {5}))
        if _SUN_OFF.search(t) and 6 in work:
            work = tuple(d for d in work if d != 6)
    elif _SAT_WORKS.search(t):
        work = MON_FRI + (5,)
    return work, note


def _expand_range(a: date, b: date) -> list[date]:
    if b < a or (b - a).days > 45:
        return [a, b] if b >= a else [a]
    return [a + timedelta(days=i) for i in range((b - a).days + 1)]


def parse_holidays(text: str, ref: date, order: str | None = None) -> tuple[list[date], bool]:
    """(the holiday dates in the text, True when an all-numeric date had to be read day first without any clue).
    A date counts when its line names a holiday or closure, or sits under a "Holidays" heading (until a blank line)."""
    found: set[date] = set()
    guessed = False
    in_section = False
    section_year: int | None = None
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            in_section, section_year = False, None
            continue
        header = bool(_HEADING.match(stripped))
        is_holiday_line = bool(_HOLIDAY_WORD.search(stripped)) or in_section
        if header:
            in_section = True
            y = re.search(r"\b(20\d\d)\b", stripped)
            section_year = int(y.group(1)) if y else None
        if not is_holiday_line:
            continue
        work = stripped
        for m in _DAY_RANGE.finditer(stripped):  # "24-26 December 2026"
            mon = _MONTHS[m.group(3)[:3].lower()]
            yr = int(m.group(4)) if m.group(4) else None
            for day in range(int(m.group(1)), int(m.group(2)) + 1):
                d = _try(yr or section_year or ref.year, mon, day)
                if d:
                    found.add(d)
            work = work.replace(m.group(0), " " * len(m.group(0)), 1)
        dates = find_dates(work, ref, order)
        guessed = guessed or any(f.ambiguous for f in dates)
        dates = [f for f in dates if not f.period and not _META_BEFORE.search(work[max(0, f.start - 25):f.start])]
        if section_year:  # "Public holidays 2027" then "1 Jan - New Year": the heading gives the year
            dates = [f if f.has_year else _with_year(f, section_year) for f in dates]
        i = 0
        while i < len(dates):
            f = dates[i]
            if i + 1 < len(dates) and _DATE_GAP_RANGE.match(work[f.end:dates[i + 1].start]):
                found.update(_expand_range(f.value, dates[i + 1].value))
                i += 2
                continue
            found.add(f.value)
            i += 1
    return sorted(found), guessed


def _with_year(f, year: int):  # noqa: ANN001, ANN202
    from dataclasses import replace

    try:
        return replace(f, value=f.value.replace(year=year), has_year=True)
    except ValueError:
        return f


def _try(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _calendar_like(doc: ProjectDocument) -> bool:
    ident = f"{doc.doc_type} {doc.title} {doc.filename} {' '.join(doc.tags or [])}"
    if re.search(r"calendar|working[\s_-]*(?:days?|week|time|hours)|work[\s_-]*week|holiday|non[\s_-]*working|"
                 r"shift[\s_-]*pattern|work[\s_-]*pattern", ident, re.I):
        return True
    head = (doc.content_text or "")[:300]
    return bool(re.match(r"\s*(?:project\s+|site\s+|working\s+)?(?:working\s+)?calendar\b|\s*(?:public\s+|project\s+)?holidays?\b"
                         r"|\s*working\s+(?:days|week)\b", head, re.I))


def _from_setting(db: Session, project_id: str) -> WorkCalendar | None:
    for key in (f"calendar:{project_id}", "calendar"):
        row = db.get(AppSetting, key)
        v = row.value if row and isinstance(row.value, dict) else None
        if not v:
            continue
        work = _setting_days(v.get("workdays") or v.get("working_days"))
        holidays = frozenset(d for h in v.get("holidays") or [] if (d := _setting_date(h)))
        if work or holidays:
            return WorkCalendar(tuple(work) if work else MON_FRI, holidays, f"the project calendar setting '{key}'")
    return None


def _setting_days(raw) -> list[int]:  # noqa: ANN001
    out = []
    for x in raw or []:
        if isinstance(x, int) and 0 <= x <= 6:
            out.append(x)
        elif isinstance(x, str) and re.fullmatch(_DAY_RX, x.strip(), re.I):
            out.append(_day(x.strip()))
    return sorted(set(out))


def _setting_date(raw) -> date | None:  # noqa: ANN001
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None


def _from_documents(db: Session, project_id: str, ref: date, order_hint: str | None) -> WorkCalendar | None:
    docs = [d for d in db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == project_id)
                                  .order_by(ProjectDocument.uploaded_at.desc())) if _calendar_like(d)]
    for doc in docs:
        text = doc.content_text or ""
        if not text.strip():
            continue
        order = detect_order(text) or order_hint
        work, wnote = parse_workdays(text)
        holidays, guessed = parse_holidays(text, ref, order)
        if work is None and not holidays:
            continue
        notes = [n for n in (wnote,) if n]
        if work is None:
            notes.append("the document gives no working week, so Monday to Friday is used")
        if guessed and not order:
            notes.append("holiday dates written only in numbers were read day first, as nothing in the document or "
                         "the project location says otherwise")
        return WorkCalendar(tuple(work) if work else MON_FRI, frozenset(holidays),
                            f"the project document '{doc.title or doc.filename}'", doc.id, tuple(notes))
    return None


def load_calendar(db: Session, project_id: str, ref: date | None = None) -> WorkCalendar:
    """The project's working calendar (see the module doc), or the assumed Monday to Friday default."""
    if ref is None:
        from app import clock

        ref = clock.today(db)
    if (cal := _from_setting(db, project_id)):
        return cal
    project = db.get(Project, project_id)
    order_hint = locale_order(f"{project.location} {project.name}" if project else "")
    if (cal := _from_documents(db, project_id, ref, order_hint)):
        return cal
    if project and project.description:
        work, note = parse_workdays(project.description)
        if work is not None and re.search(r"working\s+(?:week|days?)|work\s+week", project.description, re.I):
            return WorkCalendar(tuple(work), frozenset(), "the project description", None,
                                (note,) if note else ())
    return DEFAULT_CALENDAR


def working_between(start: date, end: date, cal: WorkCalendar | None = None) -> int:
    return (cal or DEFAULT_CALENDAR).working_between(start, end)

"""Late items -> the schedule activities they feed.

A late submittal or a late delivery matters only through the work waiting for it. This module finds, for each
late item, the activities that depend on it and says what the delay does to them:

    "PO-2041 busway arrives 12 Mar 2027, 20 days after B2010 starts (20 Feb 2027); float 3, so the critical path
     slips about 17 days."

How an item is tied to an activity (strongest first, and the strength is always shown):
  record link      the schedule row names the delivery (depends_on_delivery_id)
  stated in text   the activity code is written in the item's notes, title or description
  name match       the item's own words (title, item, PO description) share a distinctive word with the activity
                   name. The trade alone is never enough. Shown as "matched by name: please confirm".

Working calendar: float is the programme's own number. When the project holds a working calendar
(app/services/workcal.py) the float is read as working days of that calendar and converted to calendar days from the
activity's start before it is compared with the gap; with no calendar the float is read as calendar days and the report
says the calendar was assumed. A late submittal is followed past the vendor's promised date by the review time when one
is stated (in the submittal's notes or a project document); when none is stated the approval date is not computed and
the item says so. Risk is ranked by float remaining after the delay (the smallest, or most negative, first).

What it will NOT do: invent logic. When the schedule holds no predecessor links, the end date cannot be recomputed;
the result says so (`limits`) and still reports each item's gap against its activity's own float.
"""
import re
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.models import DeliveryRecord, ProjectDocument, ScheduleActivity, Submittal
from app.services.workcal import WorkCalendar, load_calendar
from app.textdates import find_dates, fmt

FLOAT_BASIS = ("Gaps are counted in calendar days and compared with each activity's float as stored in the schedule, "
               "read as calendar days too. The project holds no working calendar, so if the programme's float is in "
               "working days the real float is longer in calendar days (about 7/5 of it) and the impact shown here "
               "is overstated: confirm the float unit with the planner.")


def float_basis(cal: WorkCalendar) -> str:
    """How float was read against the gap, for the report."""
    if cal.assumed:
        return FLOAT_BASIS
    return ("Gaps are counted in calendar days. Each activity's float is read as working days of the project calendar "
            f"({cal.short}) and converted to calendar days from the activity's start before it is compared with the gap. "
            "Confirm with the planner if the programme counts float another way.")

GENERIC = frozenset(
    "the and for with from this that new item items unit units package packages supply supplier install installation "
    "delivery deliveries deliver submittal submittals shop drawing drawings approval approve approved review system "
    "systems works work main equipment material materials final first second level phase pending revised resubmit "
    "vendor general project site rev revision draft data sheet sheets product spec specification section part parts "
    "required requirement order orders purchase all any are but can has have its not one per two nos was were will "
    "your our out off per via use used sets set batch lot load".split())
_WORD = re.compile(r"[a-z][a-z0-9]{2,}")
MAX_NAME_LINKS = 3


def words(text: str) -> set[str]:
    """Distinctive lower-case words of a text (plural 's' dropped, generic construction words removed)."""
    out = set()
    for w in _WORD.findall((text or "").lower()):
        w = w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w
        if w not in GENERIC:
            out.add(w)
    return out


def code_in(text: str, code: str) -> bool:
    """The activity code is written in the text (A1040, a1040 or A-1040), not as part of a longer word."""
    flat = re.sub(r"[-\s]", "", code)
    pat = r"[-\s]?".join(re.escape(c) for c in flat)
    return bool(re.search(rf"(?<![A-Za-z0-9]){pat}(?![A-Za-z0-9])", text or "", re.I))


# ---------------------------------------------------------------- delivery notes: partial deliveries, balance dates
_UNIT = r"([a-z][a-z-]{2,20}(?:\s+[a-z-]{3,20})?)"
_NUMB = r"(\d+(?:,\d{3})*(?:\.\d+)?)"
_OF = re.compile(rf"{_NUMB}\s*(?:of|/|out of)\s*{_NUMB}\s+{_UNIT}", re.I)
_SHORT = re.compile(rf"(?:short(?:\s+by|age(?:\s+of)?)?|missing|outstanding|remaining|balance(?:\s+of)?|rest\s+of|"
                    rf"still\s+owed)\s*:?\s*{_NUMB}\s*([a-z-]{{3,20}})?", re.I)
_SHORT_AFTER = re.compile(rf"{_NUMB}\s+{_UNIT}\s+(?:are\s+|is\s+)?(?:short|missing|outstanding|remaining|still to "
                          rf"(?:come|follow|arrive|deliver)|to follow|owed|not (?:yet )?(?:delivered|received|arrived))",
                          re.I)
_GOT = re.compile(rf"(?:delivered|received|arrived|on site|shipped|dispatched)\s*:?\s*{_NUMB}\s+{_UNIT}", re.I)
_BALANCE_CUE = re.compile(r"\b(?:balance|remaining|remainder|rest|outstanding|to follow|follows?|second\s+(?:load|"
                          r"shipment|delivery)|short|still to come|owed)\b", re.I)
_UNIT_STOP = {"delivered", "arrived", "received", "shipped", "on", "have", "were", "was", "are", "will", "due", "to",
              "and", "the", "with", "for", "in", "of", "by", "expected", "promised", "is", "so", "far", "at", "from",
              "short", "missing", "balance", "remaining", "outstanding"}


_DATE_AFTER = re.compile(r"\s*(?:st|nd|rd|th)?\s*(?:of\s+)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b|"
                         r"[/.-]\d", re.I)


def _first_qty(rx: re.Pattern, text: str, group: int = 1) -> re.Match | None:
    """The first match whose number is a quantity, not the day of a date ("balance 12 March")."""
    for m in rx.finditer(text):
        if not _DATE_AFTER.match(text, m.end(group)):
            return m
    return None


def _num(text: str) -> float:
    return float(text.replace(",", ""))


def _clean_unit(raw: str | None) -> str:
    parts = [p for p in re.split(r"\s+", (raw or "").strip().lower()) if p]
    keep = []
    for p in parts:
        if p in _UNIT_STOP:
            break
        keep.append(p)
    return " ".join(keep[:2])


def delivery_details(notes: str, planned: date | None, revised: date | None, today: date) -> dict:
    """What a delivery's own notes add to its dates: a part-delivery ("2 of 16 pallets"), the promised date for
    the balance, and any earlier promises. Read only from the text; nothing is filled in."""
    text = notes or ""
    ref = planned or today
    out: dict = {"partial": False, "delivered_qty": None, "total_qty": None, "balance_qty": None, "unit": "",
                 "balance_date": None, "balance_date_in_notes": False, "promised_dates": [], "note": text.strip()}
    m = _first_qty(_OF, text, 2)
    if m:
        got, total = _num(m[1]), _num(m[2])
        if total >= got and total > 0:
            out.update(partial=got < total, delivered_qty=got, total_qty=total, unit=_clean_unit(m[3]),
                       balance_qty=total - got if got < total else 0.0)
    if re.search(r"\bpart(?:ial)?[- ](?:delivery|shipment|load|delivered|shipped)|\bsplit (?:delivery|shipment)|"
                 r"\bdelivered in (?:parts|batches|instalments|installments)", text, re.I):
        out["partial"] = True
    if out["balance_qty"] is None:
        s = _first_qty(_SHORT, text)
        a = _first_qty(_SHORT_AFTER, text)
        if s:
            out["balance_qty"] = _num(s[1])
            out["unit"] = out["unit"] or _clean_unit(s[2])
            out["partial"] = True
        elif a:
            out["balance_qty"] = _num(a[1])
            out["unit"] = out["unit"] or _clean_unit(a[2])
            out["partial"] = True
        g = _first_qty(_GOT, text)
        if g and out["partial"] and out["delivered_qty"] is None:
            out["delivered_qty"] = _num(g[1])
            out["unit"] = out["unit"] or _clean_unit(g[2])
        if out["delivered_qty"] is not None and out["balance_qty"] is not None:
            out["total_qty"] = out["delivered_qty"] + out["balance_qty"]
    # dates written in the notes: the one next to a balance cue is the promise for the balance
    prev_end = 0
    for f in find_dates(text, ref):
        window = text[max(prev_end, f.start - 50):f.start]
        prev_end = f.end
        cue = _BALANCE_CUE.search(window)
        out["promised_dates"].append({"date": f.value.isoformat(), "text": f.raw,
                                      "for": "balance" if cue and out["partial"] else "delivery"})
        if cue and out["partial"] and out["balance_date"] is None and f.value >= (planned or f.value):
            out["balance_date"], out["balance_date_in_notes"] = f.value.isoformat(), True
    if out["partial"] and out["balance_date"] is None and revised:
        out["balance_date"] = revised.isoformat()  # the record's revised date is the date for the rest
        out["balance_date_source"] = "the delivery record's revised date"
    for key in ("delivered_qty", "total_qty", "balance_qty"):
        if isinstance(out[key], float) and out[key].is_integer():
            out[key] = int(out[key])
    return out


def delivery_phrase(d: dict) -> str:
    """'2 of 16 pallets delivered, balance of 14 due 12 Mar 2027' - only what the notes say."""
    if not d.get("partial"):
        return ""
    unit = f" {d['unit']}" if d.get("unit") else ""
    if d.get("delivered_qty") is not None and d.get("total_qty") is not None:
        text = f"part delivery: {d['delivered_qty']} of {d['total_qty']}{unit} delivered"
    elif d.get("balance_qty") is not None:
        text = f"part delivery: {d['balance_qty']}{unit} still to come"
    else:
        text = "part delivery (the notes do not give the quantities)"
    if d.get("balance_qty") and d.get("delivered_qty") is not None:
        text += f", balance of {d['balance_qty']}{unit}"
    if d.get("balance_date"):
        src = d.get("balance_date_source")
        text += f" due {fmt(d['balance_date'])}" + (f" ({src})" if src else "")
    else:
        text += ", no date promised for the balance"
    return text


# ---------------------------------------------------------------- review time of a submittal
_REVIEW_N = r"(\d{1,3})[\s-]*(working|business|calendar|work)?[\s-]*(days?|weeks?)"
_REVIEW_RX = (
    re.compile(rf"(?:review|approval|turn[- ]?around|response)\s+(?:period|time|duration|cycle|window|takes?|will\s+take|"
               rf"is|of|:)?\s*(?:is|of|:|=|takes?|will\s+take|up\s+to|within|-)?\s*(?:up\s+to\s+|within\s+|about\s+)?"
               rf"{_REVIEW_N}", re.I),
    re.compile(rf"{_REVIEW_N}\s+(?:for\s+)?(?:the\s+)?(?:engineer|consultant|architect|designer|client|reviewer)?\s*"
               rf"(?:to\s+)?(?:review|approve|approval)", re.I),
    re.compile(rf"(?:reviewed|approved|returned)\s+within\s+{_REVIEW_N}", re.I),
    re.compile(rf"within\s+{_REVIEW_N}\s+(?:of|from|after)\s+(?:receipt|submission|submittal)", re.I),
)
_REVIEW_DOC = re.compile(r"submittal|shop\s+drawing|review", re.I)


def _review_from(text: str, per_week: int, source: str) -> dict | None:
    for rx in _REVIEW_RX:
        m = rx.search(text or "")
        if not m:
            continue
        n, kind, unit = int(m.group(1)), (m.group(2) or "").lower(), m.group(3).lower().rstrip("s")
        if n <= 0 or n > 200:
            continue
        working = kind in ("working", "business", "work")
        days = n * per_week if unit == "week" and working else n * 7 if unit == "week" else n
        return {"n": n, "unit": unit, "working": working, "days": days, "source": source, "quote": m.group(0).strip(),
                "stated_kind": kind or "unstated"}
    return None


def review_time(db: Session, project_id: str, notes: str, cal: WorkCalendar) -> dict | None:
    """The review time stated for a submittal: first in its own notes, then in a project document that talks about
    submittal review ("review period 10 working days", "reviewed within 14 days of receipt"). None when nobody states
    one. `days` counts working days when the text says working (or business) days, calendar days otherwise."""
    if (hit := _review_from(notes, cal.per_week, "the submittal's notes")):
        return hit
    docs = db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == project_id)
                      .order_by(ProjectDocument.uploaded_at.desc()))
    for d in docs:
        text = d.content_text or ""
        if _REVIEW_DOC.search(text) and (hit := _review_from(text, cal.per_week, f"the project document '{d.title}'")):
            return hit
    return None


def approval_date(promised: date, review: dict, cal: WorkCalendar) -> date:
    """The promised submission date plus the stated review time (working days on the project calendar when the text
    says working days, calendar days otherwise)."""
    return cal.add_working_days(promised, review["days"]) if review["working"] else promised + timedelta(
        days=review["days"])


def review_phrase(review: dict) -> str:
    kind = {"working": "working ", "business": "working ", "work": "working "}.get(review["stated_kind"], "")
    note = "" if kind or review["stated_kind"] == "calendar" else " (read as calendar days: the text does not say working)"
    return f"{review['n']} {kind}{review['unit']}{'s' if review['n'] != 1 else ''}{note}"


# ---------------------------------------------------------------- late items
NOT_YET_SENT = ("not_submitted", "revise_resubmit")


def late_items(db: Session, project_id: str, today: date | None = None, cal: WorkCalendar | None = None) -> list[dict]:
    """Every late delivery and late submittal, with the date it is now expected and how late it is. A submittal also
    carries the review time stated for it (`review`) and the approval date that follows from it (`approval_date`)."""
    today = today or clock.today(db)
    cal = cal or load_calendar(db, project_id, today)
    out: list[dict] = []
    for d in db.scalars(select(DeliveryRecord).where(DeliveryRecord.project_id == project_id)):
        det = delivery_details(d.notes, d.planned_date, d.revised_date, today)
        balance_open = det["partial"] and (det["balance_qty"] is None or det["balance_qty"] > 0)
        if (d.status == "delivered" or d.actual_date) and not balance_open:
            continue
        sources = {}
        if d.revised_date:
            sources["delivery record, revised date"] = d.revised_date
        if balance_open and det["balance_date_in_notes"]:
            sources["delivery notes, balance date"] = date.fromisoformat(det["balance_date"])
        current = max(sources.values()) if sources else d.planned_date
        conflict = ""
        if len(set(sources.values())) > 1:
            conflict = ("the record and its notes give different dates (" + "; ".join(
                f"{k}: {fmt(v)}" for k, v in sources.items()) + "); the later one is used")
        slip = (current - d.planned_date).days
        passed = (today - current).days if current < today else 0
        no_new_date = d.status == "delayed" and not sources
        if slip <= 0 and passed <= 0 and d.status != "delayed" and not balance_open:
            continue
        po = d.purchase_order
        known = current >= today and not no_new_date and (not balance_open or bool(sources))
        out.append({
            "kind": "delivery", "id": d.id, "ref": po.po_number if po else d.id, "label": d.item,
            "vendor": po.vendor.name if po and po.vendor else None, "vendor_id": po.vendor_id if po else None,
            "waiting_on": po.vendor.name if po and po.vendor else None,
            "planned_date": d.planned_date.isoformat(), "revised_date": d.revised_date.isoformat() if d.revised_date else None,
            "expected_date": max(current, today).isoformat(), "arrival_known": known,
            "slip_days": slip, "days_past_expected": passed, "status": d.status, "notes": d.notes,
            "date_conflict": conflict, "details": det, "partial": bool(det["partial"]),
            "_text": f"{d.item} {po.description if po else ''} {d.notes}",
            "_title": f"{d.item} {po.description if po else ''}", "_trade": po.vendor.trade if po and po.vendor else "",
            "_refs": [po.po_number] if po else []})
    for s in db.scalars(select(Submittal).where(Submittal.project_id == project_id)):
        if s.status not in NOT_YET_SENT:
            continue  # sent, under review or approved: not owed by the vendor (the reviewer is covered in briefing)
        overdue = (today - s.required_by).days if s.required_by < today else 0
        promised_late = bool(s.committed_date and s.committed_date > s.required_by)
        if not (overdue > 0 or promised_late):
            continue
        promise = s.committed_date
        # not sent yet: the earliest it can arrive is today, or the date the vendor promised if that is still ahead
        expected = max(promise, today) if promise else today
        review = review_time(db, project_id, s.notes, cal)
        approval = approval_date(expected, review, cal) if review else None
        out.append({
            "kind": "submittal", "id": s.id, "ref": s.number, "label": s.title,
            "vendor": s.vendor.name if s.vendor else None, "vendor_id": s.vendor_id,
            "waiting_on": s.vendor.name if s.vendor else None,
            "planned_date": s.required_by.isoformat(), "revised_date": promise.isoformat() if promise else None,
            "expected_date": expected.isoformat(), "arrival_known": bool(promise and promise >= today),
            "slip_days": (expected - s.required_by).days, "days_past_expected": overdue, "status": s.status,
            "notes": s.notes, "date_conflict": "", "details": {"partial": False}, "partial": False,
            "review": review, "approval_date": approval.isoformat() if approval else None,
            "_text": f"{s.title} {s.notes}", "_title": s.title, "_trade": s.vendor.trade if s.vendor else "",
            "_refs": [s.number]})
    return out


# ---------------------------------------------------------------- tying items to activities
def _activities_for(item: dict, acts: list[ScheduleActivity]) -> list[tuple[ScheduleActivity, str]]:
    found: list[tuple[ScheduleActivity, str]] = []
    seen: set[str] = set()
    if item["kind"] == "delivery":
        for a in acts:
            if a.depends_on_delivery_id == item["id"]:
                found.append((a, "record link"))
                seen.add(a.activity_code)
    for a in acts:  # the item's own reference (PO-2041, SUB-007) written in the activity's name
        if a.activity_code not in seen and any(code_in(a.name, r) for r in item["_refs"] if r):
            found.append((a, "named in schedule"))
            seen.add(a.activity_code)
    for a in acts:
        if a.activity_code not in seen and code_in(item["_text"], a.activity_code):
            found.append((a, "stated in text"))
            seen.add(a.activity_code)
    if not found:  # name match only when nothing stronger exists, so a loose match never dilutes a firm link
        mine = words(item["_title"])
        scored = sorted(((len(mine & words(a.name)), a) for a in acts), key=lambda x: -x[0])
        scored = [(n, a) for n, a in scored if n > 0]
        top = scored[0][0] if scored else 0
        for n, a in scored[:MAX_NAME_LINKS]:
            if n == top:
                found.append((a, "name match"))
    return found


def _tidy_item(item: dict) -> dict:
    return {k: v for k, v in item.items() if not k.startswith("_")}


def _link(a: ScheduleActivity, how: str, arrival: date, cal: WorkCalendar) -> dict:
    """One activity an item feeds: its start, its float (in calendar days too), and what the arrival date does to it.
    With a project calendar the activity's float is read as working days of that calendar and converted to calendar
    days from the activity's start; without one it is read as calendar days (the report says so)."""
    float_days = a.total_float_days or 0
    float_cal = float_days if cal.assumed else cal.calendar_days_for_working(a.start_date, float_days)
    gap = (arrival - a.start_date).days
    impact = max(0, gap - float_cal)
    return {"code": a.activity_code, "name": a.name, "start_date": a.start_date.isoformat(),
            "finish_date": a.finish_date.isoformat(), "float_days": float_days, "float_calendar_days": float_cal,
            "float_remaining_days": float_cal - gap, "is_critical": bool(a.is_critical),
            "percent_complete": a.percent_complete, "gap_days": gap, "days_early": max(0, -gap),
            "impact_days": impact, "method": how, "successors": [], "end_delay_days": impact}


def _arrival_for_gap(it: dict) -> date:
    """The date the activity is waiting for: for a submittal with a stated review time, when the approval lands;
    otherwise when the item itself arrives."""
    return date.fromisoformat(it.get("approval_date") or it["expected_date"])


def analyse(db: Session, project_id: str, today: date | None = None) -> dict:
    """The full linkage: every late item, the activities it feeds, the gap, and the effect, ranked by float remaining."""
    from app.tools.schedule import forward_pass  # local: tools import this module's neighbours

    today = today or clock.today(db)
    cal = load_calendar(db, project_id, today)
    acts = list(db.scalars(select(ScheduleActivity).where(ScheduleActivity.project_id == project_id)
                           .order_by(ScheduleActivity.start_date)))
    deliveries = {d.id: d for d in db.scalars(select(DeliveryRecord).where(DeliveryRecord.project_id == project_id))}
    items = late_items(db, project_id, today, cal)
    has_logic = any(a.predecessors for a in acts)
    limits: list[str] = []
    if not items:
        pass  # nothing is late, so nothing needs the schedule: no limit to state
    elif not acts:
        limits.append("no_schedule: the project has no schedule activities, so late items cannot be tied to any work.")
    elif not has_logic:
        limits.append("no_logic_links: no activity lists a predecessor, so the effect on later activities and on the "
                      "project end date cannot be recomputed. Only each item's gap against its own activity's start "
                      "and float is shown. A person with the full programme should confirm the end-date effect.")
    by_code = {a.activity_code: a for a in acts}
    successors: dict[str, list[str]] = {}
    for a in acts:
        for p in a.predecessors:
            successors.setdefault(p, []).append(a.activity_code)
    base_all = forward_pass(acts, deliveries, cal=cal)[0] if has_logic else {}

    ranked: list[dict] = []
    for it in items:
        arrival = _arrival_for_gap(it)
        links = []
        for a, how in _activities_for(it, acts):
            link = _link(a, how, arrival, cal)
            gap, impact = link["gap_days"], link["impact_days"]
            if has_logic and gap > 0 and a.percent_complete == 0:
                base = base_all
                if it["kind"] == "delivery":  # the same world with THIS delivery on its planned date
                    base = forward_pass(acts, deliveries, {it["id"]: date.fromisoformat(it["planned_date"])}, cal=cal)[0]
                ns = forward_pass(acts, deliveries, None, {a.activity_code: (arrival, f"late {it['ref']}")}, cal)[0]
                shift = {c: (ns[c] - base[c]).days for c in ns}
                moved = [{"code": c, "name": by_code[c].name, "shift_days": shift[c],
                          "float_days": by_code[c].total_float_days or 0, "is_critical": bool(by_code[c].is_critical),
                          "exceeds_float": shift[c] > _float_cal(by_code[c], cal)}
                         for c in successors.get(a.activity_code, []) if shift[c] > 0]
                downstream = [c for c in ns if c != a.activity_code and shift[c] > 0
                              and c not in {m["code"] for m in moved}]
                link["successors"] = moved
                link["downstream_moved"] = len(downstream)
                link["end_delay_days"] = max([impact] + [shift[c] - _float_cal(by_code[c], cal)
                                                         for c in ns if c != a.activity_code and shift[c] > 0])
            link["headline"] = _headline(it, link, has_logic, cal)
            links.append(link)
        links.sort(key=lambda l: (-(l["is_critical"] and l["impact_days"] > 0), -l["end_delay_days"],
                                  -l["impact_days"], l["float_remaining_days"]))
        top = links[0] if links else None
        out = _tidy_item(it)
        phrase = delivery_phrase(it["details"]) if it["kind"] == "delivery" else ""
        headline = top["headline"] if top else _unlinked_headline(it)
        cannot = _cannot_compute(it, top)
        out.update(links=links, linked=bool(links), impact_days=top["end_delay_days"] if top else 0,
                   float_remaining_days=top["float_remaining_days"] if top else None,
                   on_critical_path=bool(top and top["is_critical"] and top["gap_days"] > 0),
                   cannot_compute=cannot,
                   delivery_text=phrase, headline=headline + (f" ({phrase[0].upper() + phrase[1:]}.)" if phrase else ""))
        ranked.append(out)
    # risk is ranked by what is left of the float once the item arrives (smallest, or most negative, first)
    ranked.sort(key=lambda r: (-(r["on_critical_path"] and r["impact_days"] > 0), -r["impact_days"],
                               r["float_remaining_days"] if r["float_remaining_days"] is not None else 9999,
                               -r["days_past_expected"]))
    for n, r in enumerate(ranked, 1):
        r["rank"] = n
    unlinked = [r for r in ranked if not r["linked"]]
    if unlinked and acts:
        limits.append(f"unlinked_items: {len(unlinked)} late item(s) ({', '.join(r['ref'] for r in unlinked[:6])}) "
                      "could not be tied to any schedule activity (no record link, no activity code in their notes, no "
                      "shared name). A person should say which activity each one feeds.")
    undated = [r for r in ranked if not r["arrival_known"]]
    if undated:
        limits.append(f"no_firm_date: {len(undated)} late item(s) ({', '.join(r['ref'] for r in undated[:6])}) have no "
                      "date promised for their arrival (or the promised date has passed). Their effect is shown as "
                      "if they arrived today, which is the earliest possible; the real effect needs a new date from "
                      "the vendor.")
    guessed = [r["ref"] for r in ranked if any(l["method"] == "name match" for l in r["links"])]
    if guessed:
        limits.append(f"name_match_only: {', '.join(guessed[:6])} {'is' if len(guessed) == 1 else 'are'} tied to "
                      "activities by name only. A person should confirm those links.")
    no_review = [r["ref"] for r in ranked if r["kind"] == "submittal" and r["links"] and not r.get("review")]
    if no_review:
        limits.append(f"no_review_time: no review time is stated for {', '.join(no_review[:6])} (not in the "
                      "submittal's notes or any project document), so when approval would land cannot be computed. The "
                      "gap uses the date the vendor submits, which is the earliest the work could be released.")
    assumptions: list[str] = [cal.statement()]
    if any(r["links"] for r in ranked):  # the gap is calendar days: say how the float is read against it
        assumptions.append(float_basis(cal))
    return {"items": ranked, "unlinked": [r["ref"] for r in unlinked], "has_logic": has_logic, "limits": limits,
            "assumptions": assumptions, "today": today.isoformat(), "n_activities": len(acts),
            "calendar": cal.as_dict()}


def check_promise(db: Session, project_id: str, kind: str, record_id: str, promised: date,
                  today: date | None = None, cal: WorkCalendar | None = None) -> dict | None:
    """Where a date a vendor has just promised lands against the schedule. `kind`: "submittal" | "delivery".
    Returns {"promised", "required", "late_vs_required_days", "working_late_vs_required", "approval_date", "review",
    "links": [...], "worst": the link with the least float left or None, "text": one sentence, "cannot_compute": [...]},
    or None when the record does not exist. Nothing is changed."""
    today = today or clock.today(db)
    cal = cal or load_calendar(db, project_id, today)
    if kind == "delivery":
        d = db.get(DeliveryRecord, record_id)
        if d is None:
            return None
        po = d.purchase_order
        item = {"kind": "delivery", "id": d.id, "ref": po.po_number if po else d.id, "label": d.item,
                "_refs": [po.po_number] if po else [], "_text": f"{d.item} {po.description if po else ''} {d.notes}",
                "_title": f"{d.item} {po.description if po else ''}"}
        required, review = d.planned_date, None
    else:
        s = db.get(Submittal, record_id)
        if s is None:
            return None
        item = {"kind": "submittal", "id": s.id, "ref": s.number, "label": s.title, "_refs": [s.number],
                "_text": f"{s.title} {s.notes}", "_title": s.title}
        required, review = s.required_by, review_time(db, project_id, s.notes, cal)
    approval = approval_date(promised, review, cal) if review else None
    acts = list(db.scalars(select(ScheduleActivity).where(ScheduleActivity.project_id == project_id)
                           .order_by(ScheduleActivity.start_date)))
    reach = approval or promised
    links = []
    for a, how in _activities_for(item, acts):
        links.append(_link(a, how, reach, cal))
    links.sort(key=lambda l: (l["float_remaining_days"], l["start_date"]))
    worst = links[0] if links else None
    late_by = (promised - required).days
    cannot = []
    if kind == "submittal" and not review:
        cannot.append("approval date: no review time is stated for this submittal, so only the submission date is used")
    if worst is None:
        cannot.append("schedule effect: no activity could be tied to this item" if acts else
                      "schedule effect: the project has no schedule activities")
    what = "is approved" if approval else "arrives" if kind == "delivery" else "is submitted"
    head = f"Promised {fmt(promised)}"
    if approval:
        head += f" plus a review of {review_phrase(review)}, so approval is about {fmt(approval)}"
    head += (f"; {_days(late_by)} after the date it was due ({fmt(required)})" if late_by > 0 else
             f"; on or before the date it was due ({fmt(required)})")
    if worst:
        fl = _float_text(worst, cal)
        if worst["gap_days"] <= 0:
            tail = (f"{worst['code']} {worst['name']} starts {fmt(worst['start_date'])}, {_days(worst['days_early'])} "
                    f"after the item {what}: no effect on it (float {fl})")
        elif worst["impact_days"] > 0:
            tail = (f"{worst['code']} {worst['name']} starts {fmt(worst['start_date'])}, {_days(worst['gap_days'])} "
                    f"before the item {what}; float {fl} is used up, so it is late by about "
                    f"{_days(worst['impact_days'])}" + (" and it is critical" if worst["is_critical"] else ""))
        else:
            tail = (f"{worst['code']} {worst['name']} starts {fmt(worst['start_date'])}, {_days(worst['gap_days'])} "
                    f"before the item {what}; float {fl} absorbs it, leaving {_days(worst['float_remaining_days'])}")
        if worst["method"] == "name match":
            tail += " (the activity is tied to this item by name only: please confirm)"
        text = f"{head}. {tail}."
    else:
        text = f"{head}. {cannot[-1].split(': ', 1)[1].capitalize()}."
    return {"promised": promised.isoformat(), "required": required.isoformat(), "late_vs_required_days": late_by,
            "working_late_vs_required": cal.working_between(required, promised) if late_by > 0 else 0,
            "approval_date": approval.isoformat() if approval else None, "review": review, "links": links,
            "worst": worst, "text": text, "cannot_compute": cannot}


def _float_cal(a: ScheduleActivity, cal: WorkCalendar) -> int:
    f = a.total_float_days or 0
    return f if cal.assumed else cal.calendar_days_for_working(a.start_date, f)


def _cannot_compute(it: dict, top: dict | None) -> list[str]:
    """What this item's effect cannot be worked out from, in plain words."""
    out = []
    if not it["arrival_known"]:
        out.append("no firm arrival date: the vendor has given no date, or the date given has passed")
    if it["kind"] == "submittal" and not it.get("review"):
        out.append("approval date: no review time is stated for this submittal")
    if top is None:
        out.append("schedule effect: no activity could be tied to this item")
    return out


def _days(n: int) -> str:
    return f"{n} day" if abs(n) == 1 else f"{n} days"


def _float_text(link: dict, cal: WorkCalendar) -> str:
    if cal.assumed:
        return str(link["float_days"])
    w, c = link["float_days"], link["float_calendar_days"]
    return f"{w} working day{'' if w == 1 else 's'} (about {c} calendar day{'' if c == 1 else 's'})"


def _headline(it: dict, link: dict, has_logic: bool, cal: WorkCalendar | None = None) -> str:
    """One plain sentence: when it arrives, the gap to the activity's start, the float, and what that means."""
    cal = cal or WorkCalendar()
    kind = "arrives" if it["kind"] == "delivery" else "is needed from the vendor by"
    when = fmt(it["expected_date"])
    if not it["arrival_known"]:
        when = (f"has no firm date (the last promise has passed or none was given; earliest is today, {when})"
                if it["kind"] == "delivery" else f"has no promised date (earliest is today, {when})")
        kind = ""
    review = it.get("review")
    if review and it.get("approval_date"):
        when += f", and with a review of {review_phrase(review)} it is approved about {fmt(it['approval_date'])}"
    start = fmt(link["start_date"])
    lead = f"{it['ref']} {it['label']} {kind} {when}".replace("  ", " ")
    gap, fl, code = link["gap_days"], _float_text(link, cal), link["code"]
    where = f"{code} {link['name']}"
    how = {"record link": "", "named in schedule": " (the schedule names this item)",
           "stated in text": " (code written in the item's notes)",
           "name match": " (matched by name, please confirm)"}[link["method"]]
    if link["percent_complete"] > 0:
        return (f"{lead}. {where} has already started ({link['percent_complete']}% complete), so check whether work "
                f"is waiting on this item{how}.")
    if gap <= 0:
        return f"{lead}, {_days(link['days_early'])} before {where} starts ({start}); no effect on that activity{how}."
    if link["impact_days"] > 0:
        if link["is_critical"]:
            base = (f"{lead}, {_days(gap)} after {where} starts ({start}); float {fl}, so the critical path slips "
                    f"about {_days(link['impact_days'])}{how}.")
        elif has_logic:
            base = (f"{lead}, {_days(gap)} after {where} starts ({start}); float {fl} (not critical) is used up, so "
                    f"{code} moves {_days(gap)} and the end date slips about {_days(link['end_delay_days'])}{how}.")
        else:
            base = (f"{lead}, {_days(gap)} after {where} starts ({start}); float {fl} (not critical) is used up by "
                    f"{_days(link['impact_days'])}, so {code} is late; with no logic links in the schedule the effect on "
                    f"later work and the end date cannot be computed{how}.")
    else:
        crit = "critical" if link["is_critical"] else "not critical"
        base = (f"{lead}, {_days(gap)} after {where} starts ({start}); float {fl} absorbs it ({crit}), leaving "
                f"{_days(link['float_remaining_days'])} of float{how}.")
    pushed = [x for x in link["successors"] if x["exceeds_float"] or x["is_critical"]]
    if pushed and not link["is_critical"]:
        sx = pushed[0]
        base += (f" Its successor {sx['code']} {sx['name']} moves {_days(sx['shift_days'])}, past its float of "
                 f"{sx['float_days']}" + (" and is critical." if sx["is_critical"] else "."))
    elif link["successors"] and not link["is_critical"] and link["impact_days"] > 0:
        sx = link["successors"][0]
        base += f" Its successor {sx['code']} {sx['name']} moves {_days(sx['shift_days'])}."
    return base


def _unlinked_headline(it: dict) -> str:
    when = fmt(it["expected_date"])
    return (f"{it['ref']} {it['label']} is late (expected {when}); no schedule activity could be tied to it, so its "
            "effect on the programme cannot be stated.")

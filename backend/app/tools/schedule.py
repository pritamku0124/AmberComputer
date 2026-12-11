"""Schedule tools: read the programme and calculate the effect of late deliveries.

`calculate_delay_impact` runs a simple *forward pass* (the core of the Critical
Path Method): an activity can start only after all its predecessors finish AND
after the equipment it needs has arrived. Comparing the new dates with the
baseline shows exactly which activities - and the project end - move.
"""
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DeliveryRecord, ProjectDocument, ScheduleActivity
from app.services.workcal import WorkCalendar, load_calendar
from app.tools.runner import tool


def _activities(db: Session, project_id: str) -> list[ScheduleActivity]:
    return list(db.scalars(select(ScheduleActivity).where(ScheduleActivity.project_id == project_id)
                           .order_by(ScheduleActivity.start_date)))


@tool("read_schedule", "Read the construction schedule", "schedule")
def read_schedule(db: Session, project_id: str) -> dict:
    acts = [{"code": a.activity_code, "name": a.name, "start": a.start_date.isoformat(),
             "finish": a.finish_date.isoformat(), "predecessors": a.predecessors, "is_critical": a.is_critical,
             "float_days": a.total_float_days, "percent_complete": a.percent_complete,
             "depends_on_delivery_id": a.depends_on_delivery_id} for a in _activities(db, project_id)]
    doc = db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == project_id,
                                                   ProjectDocument.doc_type == "schedule")
                     .order_by(ProjectDocument.uploaded_at.desc())).first()
    source = doc.filename if doc else "the project schedule (no schedule file is stored)"
    from app.services.workcal import load_calendar

    cal = load_calendar(db, project_id)
    return {"activities": acts, "source": source, "calendar": cal.as_dict(), "calendar_statement": cal.statement(),
            "_summary": f"{len(acts)} activities", "_message": f"Read the master schedule ({len(acts)} activities)"}


def forward_pass(acts: list[ScheduleActivity], deliveries: dict[str, DeliveryRecord],
                 override: dict[str, date] | None = None,
                 not_before: dict[str, tuple[date, str]] | None = None,
                 cal: WorkCalendar | None = None) -> tuple[dict, dict, dict]:
    """The forward pass. `override` {delivery id: date} replaces recorded delivery dates; `not_before`
    {activity code: (date, reason)} says an activity cannot start before a date (e.g. a late submittal that
    feeds it). Returns (new start, new finish, cause) by activity code.
    With the project calendar `cal`, an activity's duration is its length in WORKING days: when it starts later, it
    finishes the same number of working days after its new start (a weekend or holiday in between adds days), and
    a start that was pushed never lands on a day nobody works. An activity that is not pushed keeps its dates."""
    override = override or {}
    not_before = not_before or {}
    by_code = {a.activity_code: a for a in acts}
    new_start: dict[str, date] = {}
    new_finish: dict[str, date] = {}
    cause: dict[str, str] = {}

    def workday(d: date) -> date:  # the day work can start: `d` itself, or the next working day
        return d if cal is None or cal.is_working(d) else cal.add_working_days(d, 1)

    def visit(code: str, trail: tuple = ()) -> None:  # depth-first so predecessors are computed first
        if code in new_start or code in trail:  # (a loop in the links is ignored, never followed forever)
            return
        a = by_code[code]
        preds = [p for p in a.predecessors if p in by_code]  # a link to an unknown activity is skipped
        for p in preds:
            visit(p, trail + (code,))
        start = a.start_date
        reason = None
        if a.percent_complete == 0:  # started work keeps its dates
            for p in preds:
                if p in new_finish and new_finish[p] + timedelta(days=1) > start:
                    start, reason = workday(new_finish[p] + timedelta(days=1)), cause.get(p) or f"predecessor {p}"
            d = deliveries.get(a.depends_on_delivery_id or "")
            arrives = override.get(d.id, d.revised_date) if d else None
            if d and d.status != "delivered" and arrives and arrives > start:
                start, reason = workday(arrives), f"late delivery: {d.item}"
            if code in not_before and not_before[code][0] > start:
                start, reason = workday(not_before[code][0]), not_before[code][1]
        if cal is None:
            finish = start + timedelta(days=(a.finish_date - a.start_date).days)
        elif start == a.start_date:
            finish = a.finish_date
        else:  # the same number of working days after the new start
            finish = cal.add_working_days(start, cal.working_between(a.start_date, a.finish_date))
        new_start[code], new_finish[code] = start, finish
        if reason:
            cause[code] = reason

    for a in acts:
        visit(a.activity_code)
    return new_start, new_finish, cause


@tool("calculate_delay_impact", "Forward-pass the schedule using revised delivery dates", "schedule")
def calculate_delay_impact(db: Session, project_id: str, delivery_dates: dict | None = None) -> dict:
    """`delivery_dates` {delivery id: ISO date} replaces the recorded dates - e.g. the P80 forecast,
    to see the schedule in the pessimistic-but-plausible case."""
    acts = _activities(db, project_id)
    if not acts:
        raise ValueError("no_schedule: this project has no schedule activities, so no delay impact can be calculated")
    deliveries = {d.id: d for d in db.scalars(select(DeliveryRecord).where(DeliveryRecord.project_id == project_id))}
    override = {k: date.fromisoformat(v) for k, v in (delivery_dates or {}).items()}
    cal = load_calendar(db, project_id)
    new_start, new_finish, cause = forward_pass(acts, deliveries, override, cal=cal)

    affected = []
    for a in acts:
        shift = (new_start[a.activity_code] - a.start_date).days
        if shift > 0:
            affected.append({
                "code": a.activity_code, "name": a.name, "baseline_start": a.start_date.isoformat(),
                "new_start": new_start[a.activity_code].isoformat(), "shift_days": shift,
                "float_days": a.total_float_days, "is_critical": a.is_critical,
                "driven_by": cause.get(a.activity_code), "direct": bool(a.depends_on_delivery_id),
            })
    last = max(acts, key=lambda a: a.finish_date)
    end_delay = (new_finish[last.activity_code] - last.finish_date).days
    return {
        "affected": affected, "end_activity": {"code": last.activity_code, "name": last.name},
        "baseline_end": last.finish_date.isoformat(), "forecast_end": new_finish[last.activity_code].isoformat(),
        "project_end_delay_days": end_delay,
        "calendar": cal.as_dict(), "calendar_statement": cal.statement(),
        "_summary": f"{len(affected)} activities move; end date slips {end_delay} days",
        "_message": f"Recalculated the schedule with revised delivery dates: {len(affected)} activities affected",
    }


@tool("forecast_deliveries", "Forecast each open delivery as a range (P50/P80) from the vendor's track record",
      "schedule")
def forecast_deliveries(db: Session, project_id: str) -> dict:
    """Monte Carlo over each vendor's past slips (app/forecast.py), starting from the latest promised date."""
    from app.forecast import as_json, forecast, vendor_slips

    out = {}
    for d in db.scalars(select(DeliveryRecord).where(DeliveryRecord.project_id == project_id,
                                                     DeliveryRecord.status != "delivered")):
        slips, synthetic = vendor_slips(db, d.purchase_order.vendor_id)
        out[d.id] = as_json(forecast(d.revised_date or d.planned_date, slips, seed=hash_seed(d.id)), synthetic)
    return {"forecasts": out, "_summary": f"{len(out)} delivery forecast(s)",
            "_message": f"Forecast {len(out)} open deliveries as P50/P80 ranges from each vendor's history"}


def hash_seed(text: str) -> int:
    """A stable number from text (Python's hash() changes between runs)."""
    return sum((i + 1) * ord(c) for i, c in enumerate(text))

from app import general_skills
from app.agents.specialists.base import Specialist, ev
from app.agents.types import SpecialistResult, StepContext
from app.tools import ToolError

# limits that stop a schedule-impact answer from being complete (a person must supply or confirm something)
BLOCKING_LIMITS = ("no_schedule", "no_logic_links", "unlinked_items", "no_firm_date")


class ScheduleIntelligenceAgent(Specialist):
    key = "schedule"
    name = "Schedule Intelligence Agent"
    purpose = "Reviews project schedules, identifies delays, checks task dependencies and analyses schedule impact."
    capabilities = ["Read project schedules", "Compare planned vs revised dates", "Trace dependencies",
                    "Calculate end-date impact", "Propose recovery options",
                    "Tie late submittals and deliveries to the activities they feed",
                    "Read action items from meeting minutes", "Prepare a decision-first briefing"]

    def skill_analyse_schedule_impact(self, ctx: StepContext) -> SpecialistResult:
        sched = ctx.tools.run("read_schedule")
        source = sched.get("source") or "the project schedule"
        try:
            impact = ctx.tools.run("calculate_delay_impact")
        except ToolError as e:
            if "no_schedule" not in str(e):
                raise
            return SpecialistResult(
                status="partial", summary="The project has no schedule activities, so the effect of late items on "
                                          "the programme cannot be worked out.",
                missing_information=["The project programme (activity list with start, finish, float and links)"],
                data={"needs_human": True, "limits": ["no_schedule: the project has no schedule activities."]})
        affected = impact["affected"]
        end = impact["project_end_delay_days"]
        # Phase 6: the same forward pass with every open delivery at its P80 date - the plausible bad case
        ranges = ctx.tools.run("forecast_deliveries")["forecasts"]
        p80 = ctx.tools.run("calculate_delay_impact", delivery_dates={k: f["p80"] for k, f in ranges.items()})
        linked = ctx.tools.run("link_late_items")  # late submittals AND deliveries, tied to the activities they feed
        by_code = {a["code"]: a for a in sched["activities"]}
        end_preds = [by_code[p]["name"] for p in by_code.get(impact["end_activity"]["code"], {}).get("predecessors", [])
                     if p in by_code]
        impact = {**impact, "p80_project_end_delay_days": max(end, p80["project_end_delay_days"]),
                  "p80_forecast_end": p80["forecast_end"], "delivery_forecasts": ranges, "late_items": linked,
                  "end_predecessor_names": end_preds}
        summary = (f"{len(affected)} activities move. Forecast finish of '{impact['end_activity']['name']}' moves "
                   f"{end} days ({impact['baseline_end']} \u2192 {impact['forecast_end']})." if end > 0 else
                   f"{len(affected)} activities move, but available float absorbs it - the end date is unchanged."
                   if affected else "No activities are affected by the current delivery dates.")
        if impact["p80_project_end_delay_days"] > end:
            summary += (f" If deliveries slip as their vendors' history suggests (P80), the end could move up to "
                        f"{impact['p80_project_end_delay_days']} days ({impact['p80_forecast_end']}).")
        findings = [{"label": f"{a['code']} {a['name']}",
                     "detail": f"Starts {a['shift_days']} days later ({a['baseline_start']} \u2192 {a['new_start']}) "
                               f"because of {a['driven_by']}"} for a in affected]
        evidence = [ev("activity", a["code"], f"{a['code']} {a['name']}", source) for a in affected]
        late = general_skills.link_result(linked)
        findings += [{"label": f"Late item {f['label']}", "detail": f["detail"]} for f in late.findings[:6]]
        evidence += late.evidence
        blocking = [x for x in linked["limits"] if x.split(":", 1)[0] in BLOCKING_LIMITS]
        # stated for the reader, but they do not lower Amber's confidence: how days were counted, and that a review
        # time is not on file (the gap then uses the earliest date, which the text says)
        no_review = [general_skills.limit_text(x) for x in linked["limits"] if x.startswith("no_review_time")]
        disclosures = [*linked.get("assumptions", []), *no_review]
        if linked["items"]:
            summary += (f" {len(linked['items'])} late submittal(s) and deliveries were tied to the activities they "
                        f"feed; the most serious is {linked['items'][0]['ref']}.")
        # With no logic links the end-date effect, the answer this step exists to give, cannot be recomputed: the
        # result is partial (and Amber asks) whatever the other gaps are. A missing promised date or an unlinked item
        # leaves the rest of the answer standing, so they only count as missing information.
        no_logic = any(x.startswith("no_logic_links") for x in blocking)
        return SpecialistResult(
            status="partial" if no_logic else "completed",
            summary=summary, findings=findings, evidence=list({(e["type"], e["id"]): e for e in evidence}.values()),
            assumptions=["Activity durations stay as planned (counted in working days of the project calendar).",
                         "The P80 case uses each vendor's past deliveries (synthetic in the demo).",
                         "Work cannot start before its equipment arrives or its predecessors finish.",
                         *linked.get("assumptions", [])],
            missing_information=[general_skills.limit_text(x) for x in blocking] + no_review,
            data={**impact, "needs_human": bool(blocking), "limits": linked["limits"], "disclosures": disclosures,
                  "calendar_statement": linked.get("calendar_statement", "")},
        )

    def skill_link_late_items(self, ctx: StepContext) -> SpecialistResult:
        """Each late submittal and late or revised delivery, the activities it feeds, the gap, the float, critical or
        not, ranked by impact. Says what cannot be computed (no logic links, no promised date)."""
        return general_skills.link_result(ctx.tools.run("link_late_items"))

    def skill_project_briefing(self, ctx: StepContext) -> SpecialistResult:
        """What the person needs to know this week, decisions first."""
        days = ctx.params.get("days") or 7
        return general_skills.briefing_result(ctx.tools.run("project_briefing", days=int(days)))

    def skill_meeting_actions(self, ctx: StepContext) -> SpecialistResult:
        """Action items from meeting minutes: owner, action, due date, done / due today / overdue / future."""
        out = ctx.tools.run("read_meeting_actions", document=str(ctx.params.get("document") or ""))
        return general_skills.actions_result(ctx.db, out)

    def skill_recovery_plan(self, ctx: StepContext) -> SpecialistResult:
        impact = ctx.prior.get("analyse_schedule_impact", {})
        review = ctx.prior.get("review_delivery_status", {})
        delayed, undated = review.get("delayed", []), review.get("past_due", [])
        end = impact.get("project_end_delay_days", 0)
        affected = impact.get("affected", [])
        direct = [a for a in affected if a["direct"]]
        options = [f"Get a firm delivery date from {d['vendor'] or 'the vendor'} for '{d['item']}' ({d['po_number']}, "
                   f"{d['days_late']} days overdue): until then its effect on the programme is unknown." for d in undated]
        for a in direct:
            d = next((x for x in delayed if x["item"] in (a["driven_by"] or "")), None)
            who = f"{d['vendor']} " if d else ""
            options.append(f"Ask {who}to expedite or part-ship '{a['driven_by'].replace('late delivery: ', '')}': "
                           f"each day gained removes a day of the {a['shift_days']}-day slip on {a['code']}.")
        if end > 0:
            preds = impact.get("end_predecessor_names") or []
            options.append(f"Add a second shift to '{impact['end_activity']['name']}'"
                           + (f" or its predecessor ({preds[0]})" if preds else "")
                           + f" to recover the {end}-day end-date slip.")
            options.append("Re-sequence work so units that arrive first are installed first, keeping crews busy.")
        elif not undated:
            options.append("No end-date impact today. Watch the remaining float on the affected activities weekly.")
        return SpecialistResult(
            summary=(f"{len(options)} recovery options to recover the {end}-day slip. These are options for the "
                     "project team to decide on - Amber has not changed the schedule." if end > 0 else
                     f"{len(undated)} overdue deliver{'y has' if len(undated) == 1 else 'ies have'} no new date, so the "
                     "end date cannot be confirmed. Get firm dates first." if undated else
                     "No recovery needed for the end date; monitoring actions are suggested."),
            findings=[{"label": f"Option {i}", "detail": o} for i, o in enumerate(options, 1)],
            evidence=[ev("activity", a["code"], f"{a['code']} {a['name']}", "Schedule impact analysis") for a in direct]
            + [ev("delivery", d["id"], d["po_number"], "Delivery records") for d in undated],
            missing_information=[f"A firm delivery date for {d['po_number']} ({d['item']})" for d in undated],
            assumptions=["Vendors may be able to expedite; this has not been confirmed with them."],
            recommendations=options, data={"options": options},
        )

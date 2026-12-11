from app.agents.specialists.base import Specialist, ev
from app.agents.types import SpecialistResult, StepContext
from app.tools import ToolError

from app.textdates import fmt

LEVEL = {1: "Low", 2: "Medium", 3: "High"}


def _left(n: int) -> str:
    """Float left once the item arrives: "3 days of float left" or "float used up by 2 days"."""
    return f"{n} day{'s' if n != 1 else ''} of float left" if n >= 0 else f"float used up by {-n} day{'s' if n != -1 else ''}"


class RiskIntelligenceAgent(Specialist):
    key = "risk"
    name = "Risk Intelligence Agent"
    purpose = "Identifies project risks, evaluates their potential impact and prepares risk summaries."
    capabilities = ["Identify risks", "Score likelihood × impact", "Prepare risk registers", "Suggest mitigations"]

    def skill_assess_risks(self, ctx: StepContext) -> SpecialistResult:
        p = ctx.prior
        risks = []
        for s in p.get("find_overdue_submittals", {}).get("overdue", []):
            likelihood = 3 if s["days_overdue"] > 14 else 2
            risks.append({"title": f"{s['number']} {s['title']} overdue {s['days_overdue']} days",
                          "owner": s["vendor"], "likelihood": likelihood, "impact": 2,
                          "mitigation": f"Escalate with {s['vendor']} and agree a firm submission date.",
                          "evidence": ev("submittal", s["id"], s["number"], "Submittal tracker")})
        impact = p.get("analyse_schedule_impact", {})
        linked = impact.get("late_items")
        if linked is None:  # each late item is tied to the activity it feeds, so risk can be ranked by float left
            try:
                linked = ctx.tools.run("link_late_items")
            except (ToolError, AttributeError):
                linked = None
        by_id = {i["id"]: i for i in (linked or {}).get("items", [])}
        for d in p.get("review_delivery_status", {}).get("delayed", []):
            end = impact.get("project_end_delay_days", 0)
            p80 = (d.get("forecast") or {}).get("p80")
            risks.append({"title": f"{d['item']} delayed {d['slip_days']} days"
                                   + (f" (could reach {p80} at P80)" if p80 and p80 > d["revised_date"] else ""),
                          "owner": d["vendor"],
                          "likelihood": 3, "impact": 3 if end > 0 else 2,
                          "mitigation": "Request expedited or partial shipment; confirm a firm date in writing.",
                          "evidence": ev("delivery", d["id"], d["po_number"], "Delivery records")})
        critical = {i["id"] for i in (impact.get("late_items") or {}).get("items", []) if i.get("on_critical_path")}
        for d in p.get("review_delivery_status", {}).get("past_due", []):  # overdue, and nobody has given a new date
            risks.append({"title": f"{d['item']} overdue {d['days_late']} days with no new delivery date",
                          "owner": d["vendor"], "likelihood": 3, "impact": 3 if d["id"] in critical else 2,
                          "mitigation": f"Get a firm delivery date for {d['po_number']} in writing; the effect on the "
                                        "programme cannot be worked out without one.",
                          "evidence": ev("delivery", d["id"], d["po_number"], "Delivery records")})
        if impact.get("project_end_delay_days", 0) > 0:
            risks.append({"title": f"Project end date at risk (+{impact['project_end_delay_days']} days)",
                          "owner": "Project team", "likelihood": 3, "impact": 3,
                          "mitigation": "Review recovery options with the site team this week.",
                          "evidence": ev("activity", impact["end_activity"]["code"], impact["end_activity"]["name"],
                                         "Schedule impact analysis")})
        for m in p.get("check_missing_documents", {}).get("missing_documents", []):
            risks.append({"title": f"{m['number']} file missing from register", "owner": m["vendor"],
                          "likelihood": 2, "impact": 1, "mitigation": "File the emailed copy or request it again.",
                          "evidence": ev("submittal", m["id"], m["number"], "Submittal tracker")})
        for r in risks:
            r["score"] = r["likelihood"] * r["impact"]
            r["level"] = "High" if r["score"] >= 6 else "Medium" if r["score"] >= 3 else "Low"
            item = by_id.get(r["evidence"]["id"]) if r.get("evidence") else None
            top = (item or {}).get("links", [None])[0] if item and item.get("links") else None
            r["float_remaining_days"] = top["float_remaining_days"] if top else None
            r["schedule_note"] = (
                f"feeds {top['code']} {top['name']} (starts {fmt(top['start_date'])}, float {top['float_days']}), "
                f"{_left(top['float_remaining_days'])} after the delay" if top else
                "schedule effect cannot be computed: no activity is tied to this item" if item else "")
        # same score: the item with the least float left (or already past it) comes first
        risks.sort(key=lambda r: (-r["score"], r["float_remaining_days"] if r["float_remaining_days"] is not None
                                  else 9999))
        high = sum(r["level"] == "High" for r in risks)
        return SpecialistResult(
            summary=f"{len(risks)} risks identified, {high} rated high." if risks else
                    "No risks were found in the information gathered so far.",
            findings=[{"label": r["title"], "detail": f"{r['level']} (likelihood {LEVEL[r['likelihood']]}, "
                                                      f"impact {LEVEL[r['impact']]}) · owner: {r['owner']} · {r['mitigation']}"
                                                      + (f" · {r['schedule_note']}" if r.get("schedule_note") else "")}
                      for r in risks],
            evidence=[r["evidence"] for r in risks],
            assumptions=["Scores use a simple 3×3 likelihood × impact matrix; items with the same score are ordered by "
                         "the float left on the activity they feed (least first)."]
            + ([linked["calendar_statement"]] if linked and linked.get("calendar_statement") else []),
            recommendations=[r["mitigation"] for r in risks if r["level"] == "High"][:4],
            data={"risks": risks, "disclosures": [linked["calendar_statement"]]
                  if linked and linked.get("calendar_statement") else []},
        )

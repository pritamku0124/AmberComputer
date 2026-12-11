"""An overdue delivery with no new date must reach the risk list and the recovery plan."""
from types import SimpleNamespace

from app.agents.specialists.risk import RiskIntelligenceAgent
from app.agents.specialists.schedule import ScheduleIntelligenceAgent

ROW = {"id": "dlv_x", "item": "Pump set", "po_number": "PO-77", "vendor": "Acme", "vendor_id": "v", "days_late": 9,
       "revised_date": None}


def _ctx(past_due, **impact):
    return SimpleNamespace(params={}, prior={"review_delivery_status": {"delayed": [], "past_due": past_due},
                                             "analyse_schedule_impact": impact})


def test_risk_list_names_the_overdue_delivery_and_rates_a_critical_one_higher():
    agent = RiskIntelligenceAgent.__new__(RiskIntelligenceAgent)
    plain = agent.skill_assess_risks(_ctx([ROW])).data["risks"]
    critical = agent.skill_assess_risks(
        _ctx([ROW], late_items={"items": [{"id": "dlv_x", "on_critical_path": True}]})).data["risks"]
    assert len(plain) == 1 and "overdue 9 days with no new delivery date" in plain[0]["title"]
    assert critical[0]["score"] > plain[0]["score"]


def test_recovery_plan_does_not_say_the_end_date_is_safe_when_a_date_is_missing():
    agent = ScheduleIntelligenceAgent.__new__(ScheduleIntelligenceAgent)
    out = agent.skill_recovery_plan(_ctx([ROW]))
    text = out.summary + " ".join(out.data["options"])
    assert "cannot be confirmed" in out.summary and "PO-77" in text and "No end-date impact" not in text
    assert out.missing_information
    assert "No end-date impact today" in " ".join(agent.skill_recovery_plan(_ctx([])).data["options"])

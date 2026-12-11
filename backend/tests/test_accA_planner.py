"""Accuracy A: what the planner does with thresholds, coverage questions, inbox requests and vague requests.
Pure planner calls (no database, no model)."""
from app.agents.planner import plan_instruction, plan_with_llm


def keys(text):
    return [s.skill.key for s in plan_instruction(text, "P").steps]


def params(text, skill):
    return next(s.params for s in plan_instruction(text, "P").steps if s.skill.key == skill)


def test_the_tool_bound_never_drops_an_item_the_exact_rule_keeps():
    assert params("Find submittals more than a week late", "find_overdue_submittals")["min_days_overdue"] == 7
    assert params("Find submittals at least 7 days overdue", "find_overdue_submittals")["min_days_overdue"] == 6


def test_the_reading_is_a_stated_constraint_of_the_plan():
    c = plan_instruction("Find submittals more than a week late", "P").constraints
    assert any("exactly 7 calendar days late is NOT included" in x for x in c)


def test_a_threshold_the_tools_cannot_apply_goes_to_the_exact_ledger():
    assert "check_late_items" in keys("Which submittals are within 10 days late?")
    assert "review_delivery_status" not in keys("Which delayed deliveries have slipped by more than 10 days?")
    p = params("Which delayed deliveries have slipped by more than 10 days?", "check_late_items")
    assert p["scope"] == "deliveries" and p["measure"] == "slip" and p["threshold_rule"]["days"] == 10


def test_chase_steps_carry_the_rule():
    p = params("Chase vendors whose submittals are at least 5 working days late", "identify_responsible_vendors")
    assert p["threshold_rule"]["working"] is True and p["threshold_rule"]["op"] == ">="


def test_coverage_questions_get_the_coverage_skill_and_nothing_that_could_change_the_answer():
    assert keys("Which POs have no matching delivery record?") == ["check_record_coverage", "final_report"]
    assert params("Which vendors have no purchase orders?", "check_record_coverage") == {
        "subject": "vendor", "related": "purchase_order", "mode": "without"}
    assert "check_record_coverage" not in keys("Review the delivery status of every purchase order")


def test_an_inbox_request_triages_and_does_not_draft():
    assert keys("Check the inbox for new vendor emails") == ["triage_inbound_emails", "final_report"]
    assert "draft_vendor_emails" in keys("Check the inbox and then chase the vendors who have not replied")


def test_a_vague_request_with_no_item_named_looks_at_both_kinds():
    k = keys("Chase whoever has gone quiet")
    assert "find_overdue_submittals" in k and "review_delivery_status" in k


def test_the_model_cannot_change_the_edge_of_a_threshold():
    class Model:
        label = "stub"

        def complete_json(self, system, prompt):
            return {"skills": [{"key": "find_overdue_submittals", "reason": "x"}],
                    "parameters": {"min_days_overdue": 7}}  # the model read "at least 7" as "more than 7"

    plan = plan_with_llm(Model(), "Find submittals at least 7 days overdue", "P")
    assert next(s.params for s in plan.steps if s.skill.key == "find_overdue_submittals")["min_days_overdue"] == 6


def test_the_model_cannot_pick_the_coverage_skill_for_a_question_that_is_not_one():
    class Model:
        label = "stub"

        def complete_json(self, system, prompt):
            return {"skills": [{"key": "check_record_coverage", "reason": "x"},
                               {"key": "review_delivery_status", "reason": "y"}], "parameters": {}}

    plan = plan_with_llm(Model(), "Review the deliveries", "P")
    assert "check_record_coverage" not in [s.skill.key for s in plan.steps]
    assert any("check_record_coverage" in m for m in plan.missing_information)

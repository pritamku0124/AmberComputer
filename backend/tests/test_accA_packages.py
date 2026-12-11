"""Accuracy A: which package a plain-English goal is about, and a quotation the goal names but does not attach.

Everything is checked from the plain-English goal to the step report (offline, rules mode, no model). The package
and the document are found from the PROJECT'S OWN records (package names, document titles, purchase orders), not
from a word list, so the unit tests below use invented packages that appear nowhere in the app.
"""
import io

import pytest

import accb_docs as D
from conftest import answer_questions, job, start_job

from app.agents.contracts import CONTRACTS, ContractError
from app.agents.planner import plan_instruction

# a project the app has never seen: none of these words are in the planner
RECORDS = {"packages": ["Cooling Tower Fill", "Standby Generator Set", "Fire Alarm Panels", "Main LV Switchgear"],
           "documents": ["Specification 23 65 00 - Cooling tower"], "purchase_orders": ["Rooftop crane hire"],
           "vendor_words": ["orion", "harbour"], "named_document": None}


def _plan(text: str, records: dict | None = RECORDS):
    return plan_instruction(text, "P", records=records)


def _param(plan, skill: str, key: str = "package"):
    return next((s.params.get(key) for s in plan.steps if s.skill.key == skill), None)


# ---------------------------------------------------------------- 1. the package, whatever the word order
@pytest.mark.parametrize("goal, expected", [
    ("Compare the bids for the standby generator package", "standby generator"),
    ("Standby generator package bids please", "standby generator"),
    ("Get me quotes for the standby generators and compare them", "standby generator"),
    ("Compare quotes from the vendors for the cooling tower", "cooling tower"),
    ("Evaluate the fire alarm panels quotations", "fire alarm panels"),
    ("Which supplier is best for the cooling towers? Compare their offers.", "cooling tower"),
    ("Rank the LV switchgear quotations", "lv switchgear"),
    ("Compare the Orion bids for the standby generator package", "standby generator"),  # a vendor is not a package
])
def test_the_package_is_found_in_any_word_order(goal, expected):
    plan = _plan(goal)
    assert _param(plan, "compare_quotations") == expected, goal
    assert any(c == f"Package: {expected}" for c in plan.constraints)


def test_a_package_in_no_record_is_reported_in_the_users_own_words_never_swapped_for_another():
    plan = _plan("Compare the bids for the zorbax package")
    assert _param(plan, "compare_quotations") == "zorbax"  # no quotation will match: the report says so


def test_no_fixed_word_list_decides_it():
    # "generator" is in no record of this project, so it is not invented as the package of an unrelated request
    plan = _plan("Compare the bids", {**RECORDS, "packages": ["Cooling Tower Fill"]})
    assert _param(plan, "compare_quotations") is None
    assert any("No equipment package named" in m for m in plan.missing_information)


def test_a_package_known_only_from_documents_or_purchase_orders_is_still_found():
    docs_only = {"packages": [], "documents": ["Hydrodyne quotation HD-5521 - booster pump set"],
                 "purchase_orders": [], "vendor_words": [], "named_document": None}
    assert _param(_plan("Compare the bids for the booster pump package", docs_only), "compare_quotations") == \
        "booster pump"
    pos_only = {"packages": [], "documents": [], "purchase_orders": ["Rooftop crane hire"], "vendor_words": [],
                "named_document": None}
    assert _param(_plan("Compare quotes for the rooftop crane", pos_only), "compare_quotations") == "rooftop crane"


def test_a_goal_with_a_date_and_budget_still_gets_its_package():
    plan = _plan("Get the cooling tower package ordered by 2027-03-15 within budget USD 420,000")
    assert _param(plan, "purchase_recommendation") == "cooling tower"
    assert _param(plan, "draft_purchase_order", "budget") == 420000.0


def test_the_ai_planners_package_is_checked_against_the_records_too():
    from app.agents.planner import plan_with_llm

    class Model:
        label = "stub"

        def complete_json(self, system, prompt):
            return {"skills": [{"key": "compare_quotations", "reason": "x"}],
                    "parameters": {"package": "Standby Generators (400 V)"}}

    plan = plan_with_llm(Model(), "Compare the bids for the standby generator package", "P", records=RECORDS)
    assert _param(plan, "compare_quotations") == "standby generator"


# ---------------------------------------------------------------- 2. the contract
def test_the_package_contract_takes_optional_dates_and_transport():
    c = CONTRACTS["compare_quotations"]
    assert c.check_input({"package": "booster pump"}).order_date is None  # absent: read from the instruction
    ok = c.check_input({"package": "x", "order_date": "2027-03-15", "decision_date": "2027-03-01", "transport_days": 21})
    assert ok.order_date.isoformat() == "2027-03-15" and ok.transport_days == 21
    with pytest.raises(ContractError):
        c.check_input({"package": "x", "transport_days": -1})
    assert CONTRACTS["purchase_recommendation"].check_input({"budget": 5, "order_date": "2027-03-15"})


# ---------------------------------------------------------------- 3. goal -> step report, on the uploaded bids
def _upload(client, name: str, data: bytes, title: str, doc_type: str = "quotation") -> dict:
    r = client.post("/api/projects/prj_alpha/documents", files={"file": (name, io.BytesIO(data))},
                    data={"title": title, "doc_type": doc_type})
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def pumps(client):
    _upload(client, "Spec_43-21-13_Booster_Pumps.pdf", D.SPEC, "Specification 43 21 13 - Booster pump set",
            "specification")
    return {
        "A": _upload(client, "Hydrodyne_HD-5521.pdf", D.BID_A, "Hydrodyne quotation HD-5521 - booster pump set"),
        "B": _upload(client, "Nordwerk_NW-2027-118.xlsx", D.BID_B, "Nordwerk offer NW-2027-118 - booster pump set"),
        "C": _upload(client, "DeltaFlow_DF-0099.pdf", D.BID_C, "Delta Flow offer DF-0099 - booster pump set"),
    }


def _step(j: dict, skill: str) -> dict:
    return next(s for s in j["steps"] if s["skill"] == skill)


def _params(j: dict, skill: str) -> dict:
    """The parameters the planner gave the step (the job view does not show them, the database does)."""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import JobStep

    with SessionLocal() as db:
        return dict(db.scalars(select(JobStep).where(JobStep.id == _step(j, skill)["id"])).one().params)


@pytest.mark.parametrize("goal, package", [
    ("Compare the bids for the booster pump package", "booster pump"),
    ("Booster pump package bids side by side, please", "booster pump"),
    ("Show me the quotes for the booster pump set against the specification", "booster pump set"),
])
def test_a_plain_goal_finds_the_package_and_compares_its_bids(client, pumps, goal, package):
    j = start_job(client, goal)
    step = _step(j, "compare_quotations")
    assert _params(j, "compare_quotations")["package"] == package
    assert f"Package: {package}" in j["plan"]["constraints"]
    refs = {r["reference"] for r in step["result"]["data"]["comparison"]}
    assert {"HD-5521", "NW-2027-118", "DF-0099"} <= refs
    assert "HD-5521" in (j.get("final_report") or "")
    assert not any("No equipment package named" in m for m in j["plan"]["missing_information"])


# ---------------------------------------------------------------- 4. a quotation named, not attached
def test_a_named_quotation_is_found_and_read_without_an_attachment(client, pumps):
    j = start_job(client, "Pull the commercial terms from the Hydrodyne quote")
    skills = [s["skill"] for s in j["steps"]]
    assert skills == ["review_attachments", "final_report"]  # no comparison, no search, no guessing
    read = _step(j, "review_attachments")
    assert _params(j, "review_attachments")["document_ids"] == [pumps["A"]["id"]]
    assert read["status"] == "completed"
    detail = " ".join(f"{f['label']} {f['detail']}" for f in read["result"]["findings"])
    for term in ("118,500", "24 months", "5%"):  # price, warranty, retention: each read from the bid itself
        assert term in detail
    assert "Hydrodyne" in (j.get("final_report") or "")


def test_several_matching_documents_make_one_question_that_lists_them(client, pumps):
    _upload(client, "Hydrodyne_HD-5521_revB.pdf", D.BID_A, "Hydrodyne quotation HD-5521 rev B - booster pump set")
    j = start_job(client, "Pull the commercial terms from the Hydrodyne quote")
    assert [s["skill"] for s in j["steps"]] == ["locate_document", "final_report"]
    assert j["status"] == "waiting_input"
    qs = [q for q in client.get("/api/clarifications?status=pending").json() if q["job_id"] == j["id"]]
    assert len(qs) == 1  # one question, not one per document
    assert "Hydrodyne quotation HD-5521 - booster pump set" in qs[0]["question"]
    assert "rev B" in qs[0]["question"]
    assert "Delta Flow" not in qs[0]["question"] and "Nordwerk" not in qs[0]["question"]
    after = answer_questions(client, j["id"], "The rev B one.")
    assert after["status"] != "waiting_input"


def test_no_matching_document_is_said_plainly_and_nothing_is_guessed(client, pumps):
    j = start_job(client, "Pull the commercial terms from the Zephyrion quote")
    assert [s["skill"] for s in j["steps"]] == ["locate_document", "final_report"]
    step = _step(j, "locate_document")
    assert step["result"]["data"]["matches"] == []
    assert "No quotation" in step["result_summary"]
    assert j["status"] != "waiting_input"  # nothing to choose between: it is stated, not asked
    report = j.get("final_report") or ""
    assert "No quotation" in report
    assert "118,500" not in report  # no other vendor's terms were offered in its place


def test_an_attached_file_still_wins_over_a_name_in_the_goal(client, pumps):
    j = start_job(client, "Pull the commercial terms from the Hydrodyne quote", attachment_ids=[pumps["C"]["id"]])
    read = _step(j, "review_attachments")
    assert _params(j, "review_attachments")["document_ids"] == [pumps["C"]["id"]]
    assert "locate_document" not in [s["skill"] for s in j["steps"]]


def test_a_goal_that_compares_is_not_mistaken_for_a_named_document(client, pumps):
    j = start_job(client, "Compare the Hydrodyne quote with the Delta Flow quote for the booster pump package")
    assert "compare_quotations" in [s["skill"] for s in j["steps"]]
    assert "locate_document" not in [s["skill"] for s in j["steps"]]

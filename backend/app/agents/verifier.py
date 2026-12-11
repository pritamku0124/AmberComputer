"""VERIFY: Amber checks a specialist's answer before trusting it.

Three kinds of checks:
1. Evidence integrity - every piece of evidence must point at a record that really exists in this
   project, and a quote must really be on its cited page (catches invented sources).
2. Invariants (invariants.py) - totals add up, dates are in order, nothing is over budget.
3. Independent RE-DERIVATIONS - for key skills the verifier works the answer out again with its OWN
   method (own query, the database's date maths, own definition) and compares item by item.
   Phase 4 lesson (R8): a check that shares the producer's logic, or compares only a count, cannot
   catch a wrong rule - tests T4-08 show the old count-only check passing a broken rule.

Outcome: passed | warning (usable, but flagged) | failed (not trusted).
"""
import re
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import clock
from app.agents.invariants import RULES, violations
from app.agents.types import SpecialistResult, StepContext
from app.citations import EvidenceRef, check_quote, normalise
from app.models import (
    DeliveryRecord, EmailMessage, ProjectDocument, PurchaseOrder, Quotation, ScheduleActivity, SpecialistConflict,
    Submittal, Vendor,
)

EVIDENCE_TABLES = {
    "submittal": Submittal, "document": ProjectDocument, "delivery": DeliveryRecord,
    "quotation": Quotation, "email": EmailMessage, "vendor": Vendor,
    "purchase_order": PurchaseOrder, "schedule_activity": ScheduleActivity,
}


def _evidence_exists(db: Session, project_id: str, e: dict) -> bool:
    if e["type"] == "activity":
        return db.scalar(select(ScheduleActivity.id).where(
            ScheduleActivity.project_id == project_id, ScheduleActivity.activity_code == e["id"])) is not None
    model = EVIDENCE_TABLES.get(e["type"])
    if model is None:
        return True  # unknown evidence types are not checkable; reported as-is
    row = db.get(model, e["id"])
    return row is not None and getattr(row, "project_id", project_id) == project_id


_STOPWORDS = frozenset(
    "the and for are with that this shall from not all any per but was were has have its may can will into than then "
    "such each which there their of to in on at by as an or be is it a".split())


def _substantive(quote: str) -> bool:
    """A quote must say something: a number, or at least two real words. 'of the' or 'Main' proves nothing."""
    tokens = re.findall(r"[a-z0-9]+", normalise(quote))
    return any(t.isdigit() or any(c.isdigit() for c in t) for t in tokens) or \
        sum(1 for t in tokens if t not in _STOPWORDS and len(t) >= 2) >= 2


def _whole_words_in(text: str, quote: str) -> bool:
    """The quote sits in `text` on token edges ('busbar 40' is not in 'busbar 4000'). Uses the same strict matcher the
    readers cite with (app/citations.check_quote): table bars, markdown, ligatures and line-end hyphens are ignored."""
    return check_quote(text, 1, quote).ok


def _real_passage(text: str, page: int | None, quote: str) -> bool:
    """check_quote is strict on token edges and accepts a quote that spans two adjacent pages (a 'joined' quote)."""
    return page is not None and check_quote(text, page, quote).ok and _substantive(quote)


def _quote_supported(db: Session, project_id: str, e: dict) -> bool:
    """Re-read the source and look for the quoted words (independent of whoever produced the evidence)."""
    if e["type"] == "document":
        try:
            EvidenceRef(**{k: v for k, v in e.items() if k in EvidenceRef.model_fields})
        except ValueError:
            return False  # a document citation without page + quote is not a citation
        d = db.get(ProjectDocument, e["id"])
        return d is not None and d.project_id == project_id and _real_passage(d.content_text, e["page"], e["quote"])
    if e["type"] == "email":
        m = db.get(EmailMessage, e["id"])
        return m is not None and _substantive(e["quote"]) and _whole_words_in(m.body, e["quote"])
    return True  # other record types carry no quote to check


def rederive_overdue(db: Session, project_id: str, threshold: int, today: date) -> dict[str, int]:
    """The verifier's OWN overdue rule: a submittal is outstanding unless something acceptable is on file
    (approved, submitted, under review), and the database itself counts the days. -> {id: days overdue}"""
    days = (func.julianday(today.isoformat()) - func.julianday(Submittal.required_by)).label("days")
    rows = db.execute(select(Submittal.id, days).where(
        Submittal.project_id == project_id, Submittal.status.not_in(("approved", "submitted", "under_review"))))
    return {sid: round(d) for sid, d in rows if round(d) > threshold}


def rederive_delayed(db: Session, project_id: str) -> dict[str, int]:
    """Deliveries not yet delivered whose revised date is later than planned. -> {id: days of slip}"""
    slip = (func.julianday(DeliveryRecord.revised_date) - func.julianday(DeliveryRecord.planned_date)).label("slip")
    rows = db.execute(select(DeliveryRecord.id, slip).where(
        DeliveryRecord.project_id == project_id, DeliveryRecord.revised_date.is_not(None),
        DeliveryRecord.status != "delivered"))
    return {did: round(s) for did, s in rows if round(s) > 0}


def _differences(truth: dict, said: dict, names: dict, what: str) -> list[str]:
    out = [f"{names.get(i, i)} is missing" for i in truth if i not in said]
    out += [f"{names.get(i, i)} should not be there" for i in said if i not in truth]
    out += [f"{names.get(i, i)}: {said[i]} {what}, re-derived {truth[i]}" for i in truth
            if i in said and said[i] != truth[i]]
    return out


def verify(ctx: StepContext, skill: str, r: SpecialistResult) -> dict:
    db, pid = ctx.db, ctx.project_id
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str, severity: str = "error") -> None:
        checks.append({"check": name, "passed": ok, "detail": detail, "severity": severity})

    # 1. Evidence integrity
    bad = [e for e in r.evidence if not _evidence_exists(db, pid, e)]
    check("Evidence points to real records", not bad,
          f"All {len(r.evidence)} references found" if not bad else f"{len(bad)} reference(s) not found: "
          + ", ".join(e["label"] for e in bad))
    # 1b. Citation grounding: a quote must really be on the cited page (documents) or in the email body.
    #     "The record exists" is not enough - it must SAY what we claim.
    quoted = [e for e in r.evidence if e.get("quote") or e["type"] == "document"]
    ungrounded = [e for e in quoted if not _quote_supported(db, pid, e)]
    check("Quotes are found on the cited page", not ungrounded,
          f"All {len(quoted)} quoted passage(s) found in their sources" if not ungrounded else
          f"{len(ungrounded)} citation(s) not supported by the source: "
          + "; ".join(f"{e['label']} (p.{e.get('page', '?')})" for e in ungrounded[:5]))
    if skill == "final_report":  # 1c. Claim check: dates, ids, amounts and numbers of every report line (claims.py)
        gone = r.data.get("unverified_claims") or []
        check("Report claims are backed by their evidence", not gone,
              f"{r.data.get('claims_checked', 0)} line(s) with dates, ids, amounts or numbers were checked, all found"
              if not gone else f"{len(gone)} report line(s) were not shown because they could not be verified: "
              + "; ".join(f"{g['where']} ({g['reasons'][0]})" for g in gone[:2]), "warning")
    check("Findings are backed by evidence", not r.findings or bool(r.evidence) or skill in (
        "recovery_plan", "draft_vendor_emails", "track_vendor_replies", "send_approved_emails",
        "update_project_records"),
          f"{len(r.findings)} findings, {len(r.evidence)} evidence items", "warning")

    # 2. Invariants: things that must always be true (totals add up, dates in order, nothing over budget)
    if skill in RULES and not r.status.startswith("waiting"):
        broken = violations(skill, r.data)
        check("Invariants hold", not broken, "Totals, dates and budget are consistent" if not broken else
              "Impossible result: " + " ".join(broken[:4]))

    # 3. Independent re-derivations: the verifier works the answer out AGAIN with its own method (its own
    #    query, the database's own date maths, its own definition) and compares ITEM BY ITEM - not just the
    #    count, which a wrong rule can easily match by accident (see tests T4-08).
    today = clock.today(db)
    if skill == "find_overdue_submittals":
        t = int(ctx.params.get("min_days_overdue", 0))
        truth = rederive_overdue(db, pid, t, today)
        said = {i["id"]: i["days_overdue"] for i in r.data.get("overdue", [])}
        diff = _differences(truth, said, {s.id: s.number for s in db.scalars(
            select(Submittal).where(Submittal.project_id == pid))}, "days overdue")
        check("Overdue items re-derived independently", not diff,
              f"Same {len(truth)} item(s) and the same days overdue" if not diff else
              f"The verifier re-derived the overdue list itself and disagrees: {'; '.join(diff[:5])}")
    elif skill == "review_delivery_status":
        truth = rederive_delayed(db, pid)
        said = {d["id"]: d["slip_days"] for d in r.data.get("delayed", [])}
        diff = _differences(truth, said, {d.id: d.item for d in db.scalars(
            select(DeliveryRecord).where(DeliveryRecord.project_id == pid))}, "days of slip")
        check("Delayed deliveries re-derived independently", not diff,
              f"Same {len(truth)} delayed deliver{'y' if len(truth) == 1 else 'ies'} and the same slips" if not diff
              else f"The verifier re-derived the delayed deliveries itself and disagrees: {'; '.join(diff[:5])}")
    elif skill == "analyse_schedule_impact":
        # Cross-check two specialists: every delayed delivery feeding an unstarted
        # activity before its new date should appear as an affected activity.
        delayed = ctx.prior.get("review_delivery_status", {}).get("delayed", [])
        affected_codes = {a["code"] for a in r.data.get("affected", [])}
        missed = []
        for d in delayed:
            for a in db.scalars(select(ScheduleActivity).where(ScheduleActivity.depends_on_delivery_id == d["id"])):
                if a.percent_complete == 0 and a.start_date.isoformat() < d["revised_date"] and a.activity_code not in affected_codes:
                    missed.append(a.activity_code)
        check("Schedule agrees with delivery findings", not missed,
              "Every delayed delivery is reflected in the schedule" if not missed else
              f"Disagreement: {', '.join(missed)} should be affected but were not reported")
    elif skill == "compare_quotations":
        reqs = len(r.data.get("requirements", []))
        incomplete = [c["reference"] for c in r.data.get("comparison", []) if len(c["checks"]) != reqs]
        check("Every quotation checked against every requirement", not incomplete,
              f"{len(r.data.get('comparison', []))} quotations × {reqs} requirements")
    elif skill == "purchase_recommendation":
        qid = r.data.get("recommended_quotation_id")
        comp = {c["id"]: c for c in ctx.prior.get("compare_quotations", {}).get("comparison", [])}
        check("Recommended supplier is compliant", qid is None or comp.get(qid, {}).get("compliant", False),
              "Recommendation matches the comparison results")
    elif skill == "check_lead_times":
        # Every disagreement must be on record and, if it decides anything, in front of a person.
        disputed = [b for b in r.data.get("bids", []) if b.get("verdict") == "disputed"]
        unrecorded = [b["reference"] for b in disputed if not b.get("conflict_id")
                      or db.get(SpecialistConflict, b["conflict_id"]) is None]
        check("Every disagreement is recorded", not unrecorded,
              f"{len(r.data.get('conflict_ids', []))} conflict(s) on record" if not unrecorded else
              f"Disputed but not recorded: {', '.join(unrecorded)}")
        check("Disputed results are handed to a person", not disputed or r.data.get("needs_human") is True,
              "A person is asked" if disputed else "Nothing disputed")

    # 4. Every disagreement between sources is on record, with at least two cited sides
    sc = r.data.get("source_conflicts") or []
    if sc:
        rows = {c.id: c for c in db.scalars(select(SpecialistConflict).where(SpecialistConflict.id.in_(
            [s["conflict_id"] for s in sc])))}
        thin = [s["conflict_id"] for s in sc if s["conflict_id"] not in rows
                or len([cl for cl in rows[s["conflict_id"]].claims if cl.get("source")]) < 2]
        check("Source disagreements are recorded with both sources", not thin,
              f"{len(sc)} disagreement(s) on record, each citing its sources" if not thin else
              f"Not recorded with two cited sources: {', '.join(thin)}")
        check("Source disagreements are handed to a person", r.data.get("needs_human") is True,
              "A person is asked")

    errors = [c for c in checks if not c["passed"] and c["severity"] == "error"]
    warnings = [c for c in checks if not c["passed"] and c["severity"] == "warning"]
    status = "failed" if errors else "warning" if warnings else "passed"
    return {"status": status, "checks": checks,
            "summary": {"passed": "All checks passed", "warning": f"{len(warnings)} warning(s)",
                        "failed": f"{len(errors)} check(s) failed"}[status]}

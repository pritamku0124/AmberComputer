"""Amber as the CONDUCTOR: asking several specialists, and catching them when they disagree.

    for each offer:
        ask the Lead-Time Estimator      (remote, deliberately imperfect)  --- same contract ---
        ask the Delivery History Analyst (remote, independent method)      --- same contract ---
        compare:  same verdict AND overlapping date ranges  ->  agreed, nobody is bothered (T4-04)
                  otherwise -> TIE-BREAK: Amber re-reads the bid's own lead-time sentence itself
                               -> a conflict is RECORDED (who said what, what the tie-break found)
                               -> if the decision depends on it, a PERSON is asked (T4-03)

Never passed on silently: an unreachable specialist, a contract mismatch or an unsettled conflict all end
in `needs_human`, with the reason in plain words. The job itself always moves on (T4-05).

The conductor reaches the specialists ONLY through app.remote.client (a test enforces this).
"""
import re
from datetime import date, timedelta

from sqlalchemy import select

from app.models.common import utcnow
from app import clock
from app.agents.types import SpecialistResult, StepContext
from app.citations import evidence as evidence_ref
from app.citations import grounded
from app.agents.specialists.bid_compare import (describe_need, earliest_need, need_candidates,
                                                need_disagreement)
from app.extraction.offers import commercial
from app.models import AgentExecution, DeliveryRecord, PurchaseOrder, SpecialistConflict
from app.remote import client as remote
from app.remote.contracts import REMOTE_CONTRACTS, LeadTimeIn
from app.services.journal import add_event, log_activity

ESTIMATORS = ("leadtime_quick", "leadtime_history")
EXPECTED_VERSIONS = {name: c.version for name, c in REMOTE_CONTRACTS.items()}  # what Amber speaks
APPROVAL_DAYS = 21  # assumed drawing-approval time when a lead time starts "after approval" (shown as assumption)

# What follows "Lead time 12 weeks" when the clock DOES start at the order
_STARTS_AT_ORDER = re.compile(r"^(?:ex[- ]?works\s*)?(?:(?:from|after|of)\s+(?:the\s+)?(?:receipt\s+of\s+(?:the\s+)?)?"
                              r"(?:order|po|purchase order|award)\b.*)?$", re.I)
_LEAD_CORE = re.compile(r"^.*?\d+(?:\.\d+)?\s*(?:weeks?|wks?|days?|months?)\b", re.I | re.S)


# ---------------------------------------------------------------- one call, fully recorded
def consult(ctx: StepContext, name: str, inp: LeadTimeIn) -> dict:
    """Ask one remote specialist. Returns {"ok", "out" | "error", "kind"} - never raises for remote trouble."""
    c = REMOTE_CONTRACTS[name]
    label = f"{c.contract}@{EXPECTED_VERSIONS[name]}"
    agx = AgentExecution(job_id=ctx.job.id, step_id=ctx.step.id, specialist=name, reason_selected=c.purpose,
                         input_summary=f"{inp.vendor} {inp.reference}: {inp.lead_time_weeks:g} weeks, ordered "
                                       f"{inp.order_date.isoformat()}",
                         input_data={"contract": label, "transport": remote.transport(),
                                     "input": inp.model_dump(mode="json"), "attempts": 0})
    ctx.db.add(agx)
    ctx.db.flush()
    try:
        res = remote.call(name, inp, version=EXPECTED_VERSIONS[name])
    except remote.RemoteError as e:
        kind = ("version" if isinstance(e, remote.ContractMismatch) else
                "unavailable" if isinstance(e, remote.SpecialistUnavailable) else "refused")
        agx.input_data = {**agx.input_data, "attempts": e.attempts}
        agx.output, agx.status, agx.finished_at = {"summary": f"No answer: {e.message}"}, "failed", utcnow()
        log_activity(ctx.db, job_id=ctx.job.id, step_id=ctx.step.id, action_id=agx.id, category="agent",
                     specialist=name, status="failed", action=f"Asked the {c.title} - no usable answer",
                     input_summary=agx.input_summary, error_details=e.message)
        return {"ok": False, "kind": kind, "error": e.message}
    out = res.output
    agx.input_data = {**agx.input_data, "transport": res.transport, "attempts": res.attempts, "ms": res.ms}
    agx.output = {"summary": f"Likely {out.likely.isoformat()} (range {out.earliest.isoformat()} to "
                             f"{out.latest.isoformat()}). {out.method}", **out.model_dump(mode="json")}
    agx.status, agx.finished_at = "completed", utcnow()
    log_activity(ctx.db, job_id=ctx.job.id, step_id=ctx.step.id, action_id=agx.id, category="agent",
                 specialist=name, action=f"Asked the {c.title} ({res.transport}, {label})",
                 input_summary=agx.input_summary, output_summary=agx.output["summary"])
    return {"ok": True, "out": out}


# ---------------------------------------------------------------- the tie-break: re-read the source
def tie_break(doc_text: str | None, lead: dict | None, inp: LeadTimeIn, ests: dict) -> dict:
    """An INDEPENDENT re-check: not a third estimate, but a look at the evidence both estimates rest on.
    Question: does the bid's own lead-time sentence start the clock at the order, or later?"""
    method = "Amber re-read the bid's own lead-time sentence on its page and checked when the lead time starts."
    if not lead or not doc_text or not grounded(doc_text, lead["page"], lead["quote"]):
        return {"method": method, "finding": "The lead-time sentence could not be found in the bid, so the "
                                             "disagreement cannot be settled from the document.",
                "sides_with": None, "quote": (lead or {}).get("quote"), "page": (lead or {}).get("page")}
    rest = _LEAD_CORE.sub("", lead["quote"], count=1).strip(" .,;:-")
    order_day = inp.order_date + timedelta(days=round(inp.lead_time_weeks * 7))
    if _STARTS_AT_ORDER.match(rest):
        finding = "The bid counts the lead time from the order."
        fits = [n for n, e in ests.items() if e.earliest <= order_day]  # who did NOT push the start back
        if len(fits) == len(ests):  # both read the start right: the gap is the supplier's track record
            finding += " Both estimates start there; they differ only on the supplier's delivery history."
            fits = ["leadtime_history"] if inp.vendor_slip_days else []
    else:
        finding = f"The bid says the lead time runs '{rest}', so it does NOT start on the order date."
        fits = [n for n, e in ests.items() if e.earliest > order_day]  # who allowed time before the start
    return {"method": method, "finding": finding, "sides_with": fits[0] if len(fits) == 1 else None,
            "quote": lead["quote"], "page": lead["page"]}


# ---------------------------------------------------------------- inputs gathered from Amber's own records
def _slips(ctx: StepContext, vendor_id: str | None) -> list[int]:
    if not vendor_id:
        return []
    rows = ctx.db.scalars(select(DeliveryRecord).join(PurchaseOrder).where(
        PurchaseOrder.vendor_id == vendor_id, DeliveryRecord.project_id == ctx.project_id))
    return [((d.actual_date or d.revised_date) - d.planned_date).days for d in rows
            if d.actual_date or d.revised_date]


def _need_dates(ctx: StepContext, requirements: list[dict], order: date) -> list[dict]:
    """Every need date the sources give, each {date, kind, quote, page, ...}: your instruction, the specification
    (a stated date, or 'N weeks after purchase order' counted from the order date) and a schedule document.
    The comparison step has already gathered the document ones; they are read from there."""
    prior = ctx.prior.get("compare_quotations", {})
    found = [c for c in (prior.get("bid_review") or {}).get("need_dates") or [] if c.get("kind") != "instruction"]
    if not found:  # an older comparison result: the specification's own requirement rows say the same
        for r in requirements:
            if r.get("key") == "commercial:need_date" and r.get("value"):
                found = [{"date": str(r["value"]), "kind": "specification", "quote": r["quote"], "page": r["page"]}]
                break
    relative = next((r for r in requirements if r.get("dimension") == "time" and r.get("operator") == "<="
                     and r.get("base") is not None), None)  # "Delivery ... no later than 14 weeks after purchase order"
    given = ctx.params.get("need_by")
    return (need_candidates(date.fromisoformat(str(given)) if given else None, None, None)
            + found + need_candidates(None, None, None, relative, order))


def _need_by(ctx: StepContext, requirements: list[dict], order: date) -> tuple[date | None, str]:
    """The date the goods are needed on site, and where it came from. When the sources give different dates the
    earlier one is used and the answer names both."""
    cands = _need_dates(ctx, requirements, order)
    best = earliest_need(cands)
    if best is None:
        return None, ""
    if len({c["date"] for c in cands}) > 1:
        return date.fromisoformat(best["date"]), ("the earlier of " + " and ".join(
            f"{c['date']} ({describe_need(c)})" for c in cands))
    return date.fromisoformat(best["date"]), describe_need(best)


def _verdict(est, need: date | None) -> str:
    if need is None:
        return "unknown"
    return "meets" if est.likely <= need else "misses"


def agrees(ests: dict, need: date | None) -> bool:
    """Two estimates AGREE when they reach the same verdict (meets / misses the need-by date) AND their date
    ranges overlap. Same verdict with ranges far apart is still a disagreement (one of them is reasoning
    wrongly, even if it does not matter this time); overlapping ranges with different verdicts is one too."""
    a, b = ests.values()
    same_verdict = _verdict(a, need) == _verdict(b, need)
    overlap = a.earliest <= b.latest and b.earliest <= a.latest
    return same_verdict and overlap


def _name(key: str) -> str:
    return REMOTE_CONTRACTS[key].title


# ---------------------------------------------------------------- the skill
def check_lead_times(ctx: StepContext) -> SpecialistResult:
    comparison = ctx.prior.get("compare_quotations", {}).get("comparison", [])
    requirements = ctx.prior.get("compare_quotations", {}).get("requirements", [])
    order = clock.today(ctx.db)
    need, need_source = _need_by(ctx, requirements, order)
    clash = need_disagreement(_need_dates(ctx, requirements, order))
    bids, findings, evidence, conflicts, recs, missing, conflict_ids = [], [], [], [], [], [], []
    needs_human, escalated, agreed = False, 0, 0
    assumptions = [f"The purchase order is placed today ({order.isoformat()})."]
    if clash:  # sources disagree: both are shown, the earlier is used, and a person is asked to confirm
        conflicts.append(clash)
        needs_human = True
    if need:
        assumptions.append(f"Needed on site by {need.isoformat()}, from {need_source}.")
    else:
        missing.append("No delivery need-by date (none in your instruction or the specification).")
    order_by = ctx.params.get("order_by")
    if order_by and date.fromisoformat(str(order_by)) < order:
        missing.append(f"Your order-by date {order_by} has already passed.")
        needs_human = True

    for q in comparison:
        who = f"{q['vendor']} ({q['reference']})"
        row = {"quotation_id": q["id"], "vendor": q["vendor"], "reference": q["reference"],
               "lead_time_weeks": q.get("lead_time_weeks"), "estimates": {}, "verdict": "unknown",
               "conflict_id": None}
        doc_text, lead = None, None
        if q.get("document_id"):
            doc = ctx.tools.run("read_document", document_id=q["document_id"])
            doc_text, lead = doc["text"], commercial(doc["text"])["lead_quote"]
            if lead:
                evidence.append(evidence_ref("document", q["document_id"], f"{who}: lead time", doc["filename"],
                                             page=lead["page"], quote=lead["quote"], grounded=True))
        if not q.get("lead_time_weeks"):
            missing.append(f"{who}: no lead time stated, so no delivery date can be estimated.")
            bids.append(row)
            continue
        inp = LeadTimeIn(vendor=q["vendor"], reference=q["reference"], order_date=order,
                         lead_time_weeks=float(q["lead_time_weeks"]), lead_time_quote=(lead or {}).get("quote", ""),
                         vendor_slip_days=_slips(ctx, q.get("vendor_id")), approval_days=APPROVAL_DAYS)
        answers = {n: consult(ctx, n, inp) for n in ESTIMATORS}
        failed = {n: a for n, a in answers.items() if not a["ok"]}
        for n, a in answers.items():
            row["estimates"][n] = ({"error": a["error"], "kind": a["kind"]} if not a["ok"] else
                                   {**a["out"].model_dump(mode="json"), "verdict": _verdict(a["out"], need)})
        if failed:
            needs_human = True
            for n, a in failed.items():
                what = ("speaks a different contract version" if a["kind"] == "version" else
                        "is unavailable" if a["kind"] == "unavailable" else "refused the request")
                missing.append(f"{who}: the {_name(n)} {what} ({a['error']}). No delivery date was assumed.")
            findings.append({"label": who, "detail": "Delivery date not checked: a specialist did not answer."})
            bids.append(row)
            continue

        ests = {n: a["out"] for n, a in answers.items()}
        verdicts = {n: _verdict(e, need) for n, e in ests.items()}
        a_, b_ = ests[ESTIMATORS[0]], ests[ESTIMATORS[1]]
        if agrees(ests, need):
            agreed += 1
            row["verdict"] = verdicts[ESTIMATORS[0]]
        else:
            tb = tie_break(doc_text, lead, inp, ests)
            decision_split = len(set(verdicts.values())) > 1
            escalate = decision_split or tb["sides_with"] is None
            claims = [{"specialist": n, "name": _name(n),
                       "says": f"likely {e.likely.isoformat()} ({e.earliest.isoformat()} to {e.latest.isoformat()})"
                               + (f" - {verdicts[n]} the need-by date {need.isoformat()}" if need else ""),
                       "basis": e.basis} for n, e in ests.items()]
            right = tb["sides_with"]
            outcome = ((f"A person must decide: whether {who} meets the date depends on which estimate is right. "
                        + (f"The bid supports the {_name(right)}." if right else "The bid does not settle it."))
                       if escalate else
                       f"Settled by re-reading the bid: the {_name(right)} is right, and the decision does not change.")
            c = SpecialistConflict(job_id=ctx.job.id, step_id=ctx.step.id, topic="Delivery date", subject=who,
                                   claims=claims, tie_break=tb, resolution="escalated" if escalate else "resolved",
                                   outcome=outcome)
            ctx.db.add(c)
            ctx.db.flush()
            conflict_ids.append(c.id)
            row["conflict_id"] = c.id
            add_event(ctx.db, ctx.job.id, "specialists_disagreed", f"Specialists disagreed about {who}: {outcome}",
                      ctx.step.id, {"conflict_id": c.id})
            text = (f"{who} delivery: the {_name(ESTIMATORS[0])} says {a_.likely.isoformat()}, the "
                    f"{_name(ESTIMATORS[1])} says {b_.likely.isoformat()}. {tb['finding']}"
                    + (f" (p.{tb['page']}: \"{tb['quote']}\")" if tb.get("quote") else "") + f" {outcome}")
            if escalate:
                escalated += 1
                needs_human = True
                row["verdict"] = "disputed"
                conflicts.append(text)
                recs.append(f"Ask {q['vendor']} to confirm the delivery date for {q['reference']} counted from the "
                            f"order date" + (f" (the bid says \"{lead['quote']}\")." if lead else "."))
            else:
                row["verdict"] = verdicts[right]
                assumptions.append(text)
        e_hist = ests["leadtime_history"]
        findings.append({"label": who, "detail": " · ".join(
            f"{_name(n)}: {e.likely.isoformat()}" for n, e in ests.items())
            + f" · could be as late as {e_hist.latest.isoformat()}"
            + (f" · need by {need.isoformat()}: {row['verdict']}" if need else "")})
        bids.append(row)

    asked = sum(1 for b in bids if b["estimates"])
    if any(b["conflict_id"] for b in bids):
        assumptions.append(f"Where a lead time starts after drawing approval, approval is assumed to take "
                           f"{APPROVAL_DAYS} days. Please confirm with the supplier.")
    return SpecialistResult(
        summary=(f"Asked two independent specialists about {asked} offer(s): {agreed} agreed"
                 + (f", {len(conflict_ids)} disagreed ({escalated} need your decision)" if conflict_ids else "")
                 + "." if asked else "No offer could be checked for its delivery date."),
        findings=findings, evidence=evidence, conflicts=conflicts, recommendations=recs, assumptions=assumptions,
        missing_information=missing,
        data={"bids": bids, "order_date": order.isoformat(), "need_by": need.isoformat() if need else None,
              "needs_human": needs_human, "conflict_ids": conflict_ids},
    )


CONDUCTOR_SKILLS = {"check_lead_times": check_lead_times}

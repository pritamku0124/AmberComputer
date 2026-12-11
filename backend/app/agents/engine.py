"""The execution engine - Amber's main loop.

    UNDERSTAND → GATHER CONTEXT → PLAN → [ EXECUTE → VERIFY → ADAPT → SAVE ] per step → REPORT

Design rules that make jobs safe to resume:
* Each step's result is saved on its JobStep row, so after a restart the engine
  simply continues with the first step that is not 'completed'.
* Steps are re-entrant: re-running a waiting step re-checks the database
  (approvals, replies) instead of redoing work.
* External actions go through ToolRunner with idempotency keys.
* Confidence is computed here (app/agents/confidence.py), never by a specialist. Below the
  threshold in Settings, Amber stops and asks a person ("waiting_input"); the answer lets the
  step finish from its saved result, without redoing the work.
"""
import logging
from datetime import date
import time

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import clock
from app.agents.adaptation import adapt_plan
from app.agents.confidence import assess
from app.agents.conductor import CONDUCTOR_SKILLS
from app.agents import crosscheck
from app.agents.contracts import CONTRACTS
from app.agents.planner import plan_instruction, plan_with_llm
from app.services.packages import plan_context
from app.ai import ProviderError, get_provider
from app.agents.reporter import build_final_report
from app.agents.skills import SKILLS
from app.agents.specialists import SPECIALISTS
from app.agents.types import SpecialistResult, StepContext
from app.agents.verifier import verify
from app.services.settings import get_section
from app.database import SessionLocal
from app.models import (
    AgentExecution, DeliveryRecord, Job, JobPlan, JobStep, ProjectDocument, Quotation,
    ScheduleActivity, Submittal,
)
from app.models.common import utcnow
from app.services.approvals import request_approval
from app.services.clarifications import ask, latest_for
from app.services.journal import add_event, log_activity, save_checkpoint
from app.services.notify import notify
from app.tools import ToolError, ToolRunner

log = logging.getLogger("amber.engine")

WAITING_MESSAGES = {
    "waiting_approval": "Amber is waiting for your approval before it continues.",
    "waiting_response": "Amber is waiting for vendors to reply.",
    "waiting_input": "Amber has asked you a question and is waiting for your answer.",
}
FIELDS = set(SpecialistResult.__dataclass_fields__)


def _inputs_age_days(db: Session, job: Job, step: JobStep) -> int:
    """How old is the oldest earlier result this step builds on (simulated days count)?"""
    dates = [(s.result_data or {}).get("as_of") for s in job.steps if s.status == "completed" and s.id != step.id]
    dates = [d for d in dates if d]
    return (clock.today(db) - date.fromisoformat(min(dates))).days if dates else 0


def _resume_after_answer(db: Session, job: Job, step: JobStep) -> str:
    """The step waited for a person. Pending -> keep waiting; answered -> finish from the saved result."""
    q = latest_for(db, step.id)
    if q is None or q.status == "pending":
        return "waiting_input"
    rd = dict(step.result_data or {})
    verification = rd.get("verification")
    result = SpecialistResult(**{k: v for k, v in rd.items() if k in FIELDS})
    result.assumptions = [*result.assumptions, f"You told Amber: \"{q.answer}\""]
    result.confidence_reasons = [*result.confidence_reasons, {
        "signal": "person", "effect": 1.0,
        "detail": f"Amber was {result.confidence:.0%} sure, so it asked. A person answered and chose to continue."}]
    step.status = "in_progress"
    job.current_step_id = step.id
    add_event(db, job.id, "step_resumed", f"Continuing '{step.title}' with your answer.", step.id)
    return _finish(db, job, step, result, verification, _name(step.specialist), resuming_wait=False)



def _name(specialist_key: str | None) -> str:
    return SPECIALISTS[specialist_key].name if specialist_key else "Amber"


def _progress(job: Job) -> int:
    total = len(job.steps) or 1
    return round(100 * sum(s.status == "completed" for s in job.steps) / total)


# ---------------------------------------------------------------- planning
def plan_job(db: Session, job: Job) -> None:
    job.status_message = "Amber is reading your request and checking what information is available."
    add_event(db, job.id, "job_received", "Amber received your request.")
    db.commit()

    # GATHER CONTEXT: what records exist for this project?
    pid = job.project_id

    def count(model) -> int:  # noqa: ANN001
        return db.scalar(select(func.count()).select_from(model).where(model.project_id == pid)) or 0

    context = {"documents": count(ProjectDocument), "submittals": count(Submittal),
               "deliveries": count(DeliveryRecord), "schedule activities": count(ScheduleActivity),
               "quotations": count(Quotation)}
    add_event(db, job.id, "context_gathered",
              f"Amber checked what is available for {job.project.name}: "
              + ", ".join(f"{v} {k}" for k, v in context.items()) + ".", data=context)

    # UNDERSTAND + PLAN - with an AI model if one is configured, otherwise (or on failure) the rules
    attachments = [{"id": d.id, "title": d.title} for d in
                   db.scalars(select(ProjectDocument).where(ProjectDocument.id.in_(job.attachment_ids or [])))]
    overdue_default = int(get_section(db, "projects")["default_overdue_days"] or 0)
    provider, note = get_provider(db)
    records = plan_context(db, pid, job.instruction)  # package names, document titles, a document the goal names
    draft = None
    if not provider.is_deterministic and get_section(db, "ai")["use_for_planning"]:
        try:
            draft = plan_with_llm(provider, job.instruction, job.project.name, job.deadline,
                                  attachments=attachments, default_overdue_days=overdue_default, records=records)
        except ProviderError as e:
            note = f"The AI planner ({provider.label}) was unavailable ({e}). Amber used its rule-based planner instead."
    if draft is None:
        draft = plan_instruction(job.instruction, job.project.name, job.deadline,
                                 attachments=attachments, default_overdue_days=overdue_default, records=records)
    if note:
        add_event(db, job.id, "ai_fallback", note)
        log_activity(db, job_id=job.id, action="Planned without the AI model", category="system", status="info",
                     error_details=note)
    plan = JobPlan(job_id=job.id, understanding=draft.understanding, objectives=draft.objectives,
                   constraints=draft.constraints, missing_information=draft.missing_information, planner=draft.planner)
    db.add(plan)
    db.flush()
    for i, ps in enumerate(draft.steps):
        db.add(JobStep(job_id=job.id, plan_id=plan.id, order_index=i, title=ps.skill.title,
                       description=ps.skill.description, skill=ps.skill.key, params=ps.params,
                       specialist=ps.skill.specialist, tools=list(ps.skill.tools)))
    job.title = draft.title
    db.flush()
    db.refresh(job, ["steps"])
    specialists = sorted({_name(s.skill.specialist) for s in draft.steps if s.skill.specialist})
    add_event(db, job.id, "plan_created",
              f"Amber understood your request and created a plan with {len(draft.steps)} steps.",
              data={"understanding": draft.understanding, "specialists": specialists})
    log_activity(db, job_id=job.id, action=f"Created a {len(draft.steps)}-step plan", category="plan",
                 input_summary=job.instruction, output_summary="; ".join(s.skill.title for s in draft.steps))
    for m in draft.missing_information:
        add_event(db, job.id, "missing_information", m)
    save_checkpoint(db, job, f"Start '{draft.steps[0].skill.title}'")
    db.commit()


# ---------------------------------------------------------------- one step
def execute_step(db: Session, job: Job, step: JobStep) -> str:
    """Run one step. Returns the step's resulting status."""
    execution = get_section(db, "execution")  # user-adjustable in Settings
    if step.status == "waiting_input":
        return _resume_after_answer(db, job, step)
    skill = SKILLS[step.skill]
    resuming_wait = step.status in ("waiting_approval", "waiting_response")
    step.status = "in_progress"
    step.started_at = step.started_at or utcnow()
    job.current_step_id = step.id
    who = _name(step.specialist)
    job.status_message = (f"Amber is checking whether it can continue '{step.title}'." if resuming_wait else
                          f"Amber has asked the {who} to {skill.title[0].lower() + skill.title[1:]}."
                          if step.specialist else f"Amber is working on '{step.title}'.")
    if not resuming_wait:
        add_event(db, job.id, "step_started", job.status_message, step.id, {"specialist": step.specialist})
    db.commit()

    # Later steps overwrite earlier ones with the same skill (e.g. a schedule re-check)
    provider, _ = get_provider(db)
    llm = provider if not provider.is_deterministic and get_section(db, "ai")["use_for_summaries"] else None
    prior = {s.skill: (s.result_data or {}).get("data", {})
             for s in sorted(job.steps, key=lambda x: x.order_index) if s.status == "completed"}
    result: SpecialistResult | None = None
    verification: dict | None = None
    last_error = ""

    for attempt in range(1, int(execution["max_step_attempts"]) + 1):
        step.attempt_count += 1
        agent_exec = None
        if step.specialist:
            agent_exec = AgentExecution(
                job_id=job.id, step_id=step.id, specialist=step.specialist, reason_selected=skill.why,
                input_summary=f"Task: {skill.title}. Context from: {', '.join(prior) or 'none'}.",
                input_data={"params": step.params, "context_from": list(prior)})
            db.add(agent_exec)
            db.flush()
            log_activity(db, job_id=job.id, step_id=step.id, action_id=agent_exec.id,
                         action=f"Asked the {who} to {skill.title.lower()}", category="agent",
                         specialist=step.specialist, input_summary=agent_exec.input_summary)
        runner = ToolRunner(db, job.id, job.project_id, step.id, agent_exec.id if agent_exec else None, step.specialist)
        ctx = StepContext(db=db, job=job, step=step, params=step.params or {}, prior=prior, tools=runner, llm=llm)
        try:
            contract = CONTRACTS[step.skill]
            contract.check_input(step.params)  # a hand-off that breaks the contract is refused, not guessed at
            if step.skill == "final_report":
                result = build_final_report(db, job)
            elif step.skill in CONDUCTOR_SKILLS:  # Amber itself coordinates several specialists
                result = CONDUCTOR_SKILLS[step.skill](ctx)
            else:
                result = SPECIALISTS[step.specialist].handle(step.skill, ctx)
            if result.status != "failed":  # every other source that states a value this step relies on is read too
                crosscheck.apply(ctx, step.skill, result)
            contract.check_output(result)
            verification = verify(ctx, step.skill, result)
            # CONFIDENCE: computed from facts about the result, with a reason for every point lost
            trust = assess(result, verification, _inputs_age_days(db, job, step))
            result.confidence, result.confidence_reasons = trust["score"], trust["reasons"]
            log_activity(db, job_id=job.id, step_id=step.id, action=f"Verified '{step.title}': {verification['summary']}",
                         category="verify", specialist=step.specialist, verification_result=verification["status"],
                         output_summary="; ".join(f"{c['check']}: {c['detail']}" for c in verification["checks"]),
                         status="success" if verification["status"] != "failed" else "failed")
            if agent_exec:
                agent_exec.output = {k: v for k, v in result.to_dict().items() if k != "data"}
                agent_exec.confidence, agent_exec.finished_at = result.confidence, utcnow()
                # mirror the real outcome, e.g. "waiting_approval" - never show "completed" for a wait
                agent_exec.status = ("failed" if verification["status"] == "failed" else
                                     result.status if result.status.startswith("waiting") else "completed")
            if verification["status"] == "failed":
                raise ValueError("Verification failed: " + "; ".join(
                    c["detail"] for c in verification["checks"] if not c["passed"]))
            break
        except Exception as exc:  # noqa: BLE001 - any failure is recorded, retried, then reported
            last_error = str(exc) if isinstance(exc, (ToolError, ValueError)) else f"{type(exc).__name__}: {exc}"
            log.exception("Step %s failed (attempt %s)", step.id, attempt)
            if agent_exec:
                agent_exec.status, agent_exec.finished_at = "failed", utcnow()
            try:
                db.commit()  # keep the audit trail of what was attempted
            except Exception:  # noqa: BLE001 - a broken DB transaction must be rolled back
                db.rollback()
            result = None
            if attempt < int(execution["max_step_attempts"]):
                add_event(db, job.id, "step_retry", f"Something went wrong in '{step.title}'. Amber is trying again.",
                          step.id, {"error": last_error})
                log_activity(db, job_id=job.id, step_id=step.id, action=f"Retrying '{step.title}'",
                             category="error", status="info", error_details=last_error)
                db.commit()

    if result is None:  # ---- ADAPT: give up safely and explain
        step.status, step.error = "failed", last_error
        add_event(db, job.id, "step_failed", f"Amber could not complete '{step.title}'. You can retry the job.",
                  step.id, {"error": last_error})
        return "failed"

    # ---- ASK instead of guessing: not sure enough -> keep the work, stop, and ask a person
    threshold = float(execution.get("confidence_threshold", 0.6))
    if (step.skill != "final_report" and not result.status.startswith("waiting")
            and result.confidence < threshold):
        rd = result.to_dict()
        rd.update(verification=verification, specialist_name=who, as_of=clock.today(db).isoformat())
        step.result_data, step.evidence, step.result_summary = rd, result.evidence, result.summary
        step.status, step.error = "waiting_input", None
        q = ask(db, job, step, result.confidence, threshold, result.confidence_reasons)
        job.status_message = q.question
        return "waiting_input"
    return _finish(db, job, step, result, verification, who, resuming_wait)


def _finish(db: Session, job: Job, step: JobStep, result: SpecialistResult, verification: dict | None, who: str,
            resuming_wait: bool) -> str:
    """Create proposed approvals, save the result on the step, and adapt the plan."""
    # ---- Approvals proposed by the specialist
    created = 0
    for proposal in result.data.pop("approval_requests", []):
        _, new = request_approval(db, job, step, proposal)
        created += new

    # ---- SAVE the result on the step
    rd = result.to_dict()
    rd["verification"] = verification
    rd["specialist_name"] = who
    rd["as_of"] = clock.today(db).isoformat()  # the day these facts were true (for the data-age signal)
    step.result_data, step.evidence, step.result_summary = rd, result.evidence, result.summary
    step.error = None
    status = result.status if result.status in ("waiting_approval", "waiting_response") else "completed"
    step.status = status
    if status == "completed":
        step.completed_at = utcnow()
        add_event(db, job.id, "step_completed", f"{step.title}: {result.summary}", step.id,
                  {"verification": verification["status"], "confidence": result.confidence})
        for c in result.conflicts:
            add_event(db, job.id, "conflict_found", f"Amber found conflicting evidence: {c}", step.id)
        if step.skill == "final_report":
            job.final_report = result.data["report_markdown"]
        adapt_plan(db, job, step, result)  # ADAPT: new facts may add steps
    elif not resuming_wait or created:
        add_event(db, job.id, status, result.summary, step.id)
    job.status_message = result.summary if status != "completed" else job.status_message
    return status


# ---------------------------------------------------------------- whole job
def run_job(job_id: str) -> None:
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None or job.status in ("completed", "paused", "failed"):
            return
        if not job.plans:
            plan_job(db, job)
        job.status = "in_progress"
        db.commit()

        while True:
            # Pick the first unfinished step each time round - the plan may have
            # gained steps (ADAPT) since the last iteration.
            step = next((s for s in sorted(job.steps, key=lambda s: s.order_index) if s.status != "completed"), None)
            if step is None:
                break
            db.refresh(job, ["status"])  # did the user press Pause meanwhile?
            if job.status == "paused":
                add_event(db, job.id, "job_paused", "Amber paused the job. Your progress is saved.")
                save_checkpoint(db, job, f"Continue with '{step.title}'")
                db.commit()
                return

            outcome = execute_step(db, job, step)
            job.progress = _progress(job)
            nxt = next((s for s in sorted(job.steps, key=lambda s: s.order_index) if s.status != "completed"), None)

            if outcome == "completed":
                save_checkpoint(db, job, f"Start '{nxt.title}'" if nxt else "Nothing left to do")
                db.commit()
                delay = get_section(db, "execution")["step_delay_seconds"]
                if nxt and delay:
                    time.sleep(delay)
                continue

            job.status = outcome  # waiting_approval | waiting_response | waiting_input | failed
            if outcome == "failed":
                job.status_message = f"Amber could not complete '{step.title}': {step.error}"
                notify(db, kind="alert", title="A job needs attention", body=job.status_message, job_id=job.id,
                       user_id=job.created_by)
            save_checkpoint(db, job, WAITING_MESSAGES.get(outcome, f"Retry '{step.title}'"))
            add_event(db, job.id, "progress_saved", "Your progress has been saved. Amber can continue from here.")
            db.commit()
            return

        job.status, job.progress, job.completed_at = "completed", 100, utcnow()
        job.current_step_id = None
        job.status_message = "Amber has finished this job. The final report is ready."
        add_event(db, job.id, "job_completed", "Job completed. The final report is ready.")
        notify(db, kind="completed", title="Job completed", body=job.title, job_id=job.id, user_id=job.created_by)
        save_checkpoint(db, job, "Nothing left to do", can_resume=False)
        db.commit()

"""Amber asks a person when it is not sure enough - and the answer lets the job continue.

ask()      called by the engine: saves the question, the step waits ("waiting_input")
answer()   called by the API / MCP: records the answer; proceed=True resumes the job, False pauses it
Both the web API and the MCP server use answer_and_continue(), so they behave the same.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ClarificationRequest, Job, JobStep
from app.models.common import utcnow
from app.services.journal import add_event, log_activity
from app.services.notify import notify


class AnswerError(ValueError):
    """The question cannot be answered (already answered)."""


def question_text(step: JobStep, score: float, threshold: float, reasons: list[dict]) -> str:
    why = " ".join(r["detail"] for r in sorted(reasons, key=lambda r: r["effect"])[:3]) or "No specific reason."
    return (f"Amber is only {score:.0%} sure about '{step.title}' (it asks when below {threshold:.0%}). {why} "
            "Should Amber continue with what it has? Tell it anything it should know.")


def ask(db: Session, job: Job, step: JobStep, score: float, threshold: float, reasons: list[dict]) -> ClarificationRequest:
    # a specialist that stopped on an ambiguous request supplies its own question (options built from the records)
    own = ((step.result_data or {}).get("data") or {}).get("question")
    text = own if isinstance(own, str) and own.strip() else question_text(step, score, threshold, reasons)
    q = ClarificationRequest(job_id=job.id, step_id=step.id, question=text,
                             reasons=reasons, confidence=score, threshold=threshold)
    db.add(q)
    db.flush()
    add_event(db, job.id, "question_asked", q.question, step.id, {"clarification_id": q.id, "confidence": score})
    log_activity(db, job_id=job.id, step_id=step.id, action=f"Asked a person about '{step.title}'", category="plan",
                 status="info", output_summary=q.question)
    notify(db, kind="alert", title="Amber has a question", body=q.question, job_id=job.id, user_id=job.created_by)
    return q


def latest_for(db: Session, step_id: str) -> ClarificationRequest | None:
    return db.scalars(select(ClarificationRequest).where(ClarificationRequest.step_id == step_id)
                      .order_by(ClarificationRequest.created_at.desc())).first()


def view(q: ClarificationRequest, db: Session) -> dict:
    job, step = db.get(Job, q.job_id), db.get(JobStep, q.step_id)
    return {"id": q.id, "job_id": q.job_id, "job_title": job.title if job else None, "step_id": q.step_id,
            "step_title": step.title if step else None, "question": q.question, "reasons": q.reasons,
            "confidence": q.confidence, "threshold": q.threshold, "status": q.status, "answer": q.answer,
            "proceed": q.proceed, "answered_by": q.answered_by,
            "created_at": q.created_at.isoformat() if q.created_at else None,
            "answered_at": q.answered_at.isoformat() if q.answered_at else None}


def answer(db: Session, question_id: str, text: str, proceed: bool, user_id: str) -> tuple[ClarificationRequest, bool]:
    """Record the answer. Returns (question, should_resume). Raises LookupError / AnswerError."""
    q = db.get(ClarificationRequest, question_id)
    if q is None:
        raise LookupError("Question not found")
    if q.status != "pending":
        raise AnswerError("This question has already been answered.")
    q.status, q.answer, q.proceed, q.answered_by, q.answered_at = "answered", text.strip(), proceed, user_id, utcnow()
    job = db.get(Job, q.job_id)
    if proceed:
        add_event(db, job.id, "question_answered", f"You answered: \"{q.answer}\". Amber continues.", q.step_id)
        job.status, job.status_message = "in_progress", "Amber is continuing with your answer."
    else:
        add_event(db, job.id, "question_answered", f"You answered: \"{q.answer}\" and asked Amber to stop.", q.step_id)
        job.status = "paused"
        job.status_message = f"Paused at your request: \"{q.answer}\". Resume the job when ready."
    log_activity(db, job_id=job.id, step_id=q.step_id, action="A person answered Amber's question", category="plan",
                 status="info", output_summary=q.answer)
    return q, proceed


def answer_and_continue(db: Session, question_id: str, text: str, proceed: bool, user_id: str) -> tuple[dict, bool]:
    from app.workers import worker  # avoid an import cycle

    q, resume = answer(db, question_id, text, proceed, user_id)
    db.commit()
    if resume:
        worker.submit(q.job_id)
    db.refresh(q)
    return view(q, db), resume

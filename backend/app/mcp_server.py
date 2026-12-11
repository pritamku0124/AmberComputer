"""Amber Computer as an MCP server - so Amber (or any MCP client) can drive this agent.

Two ways to connect:
* Streamable HTTP (recommended): mounted inside the web backend at
  http://localhost:8000/mcp - the UI and Amber share one process and one job worker.
* stdio: `python -m app.mcp_server` (run from backend/) for clients that launch a
  command. It refuses to start if the web backend is already running on the same
  data (see app/workers/lock.py) and tells you to use the URL instead.

Every tool:
* reuses the same service functions as the REST API (no copied rules);
* returns the shared AgentEnvelope (app/contracts.py);
* reports bad input as a clear MCP tool error (never a stack trace);
* runs database work in a thread, so a slow call never blocks the web server.
"""
import time
import uuid
from datetime import date
from functools import partial
from typing import Annotated, Any, Literal

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.contracts import AgentEnvelope
from app.database import SessionLocal
from app.models import ApprovalRequest, Job, Project
from app.remote.contracts import LeadTimeIn

SERVER_NAME = "amber-computer"
NEEDS_HUMAN_STATUSES = {"waiting_approval", "waiting_input", "paused", "failed", "blocked"}
RUNNING_STATUSES = {"planning", "in_progress"}

server = FastMCP(
    SERVER_NAME,
    instructions=(
        "Amber Computer is an AI construction project engineer. Give it a job in plain English with submit_job; "
        "it plans the work, uses specialist agents and tools, and saves progress so it survives restarts. "
        "Poll get_job_status (use wait_seconds) until the job finishes or needs_human is true. "
        "Irreversible actions (e.g. emailing a vendor) wait for approval: show list_pending_approvals to a person "
        "and only call decide_approval with the person's decision and the approver token the person gave you "
        "(approver_token) - never approve on your own. The server decides who the approver is; without the token "
        "the call is refused with an error code. "
        "When Amber is not sure enough it asks a question instead of guessing: show list_questions to a person "
        "and pass their answer to answer_question. "
        "get_job_report returns the final report with evidence. Every tool returns the same envelope."
    ),
    stateless_http=True,   # each HTTP request stands alone: job state lives in the database, not the session
    json_response=True,    # plain JSON replies (simplest for clients and tests)
)


# ---------------------------------------------------------------- helpers
def _envelope(message: str, *, result: dict | None = None, evidence: list | None = None,
              confidence: float | None = None, needs_human: bool = False, job_id: str | None = None,
              trace_id: str) -> AgentEnvelope:
    return AgentEnvelope(ok=True, message=message, result=result or {}, evidence=evidence or [],
                         confidence=confidence, needs_human=needs_human, job_id=job_id, trace_id=trace_id)


async def _in_thread(fn, *args, **kwargs) -> Any:
    """Run blocking database work off the event loop. Turns expected errors into clear tool errors."""
    from app.services.approvals import DecisionError

    try:
        return await anyio.to_thread.run_sync(partial(fn, *args, **kwargs))
    except LookupError as e:
        raise ToolError(f"Not found: {e}") from None
    except (ValueError, DecisionError) as e:
        raise ToolError(str(e)) from None


def _log(db: Session, trace_id: str, action: str, *, job_id: str | None = None, detail: str | None = None) -> None:
    from app.services.journal import log_activity

    log_activity(db, job_id=job_id, action=f"MCP: {action}", category="system", action_id=trace_id,
                 input_summary=detail)
    db.commit()


def _job(db: Session, job_id: str) -> Job:
    job = db.get(Job, job_id)
    if not job:
        raise LookupError(f"job '{job_id}' not found")
    return job


def _pending(db: Session, job_id: str | None = None) -> list[ApprovalRequest]:
    stmt = select(ApprovalRequest).where(ApprovalRequest.status == "pending").order_by(ApprovalRequest.created_at)
    if job_id:
        stmt = stmt.where(ApprovalRequest.job_id == job_id)
    return list(db.scalars(stmt))


def _status_result(db: Session, job: Job) -> tuple[dict, bool]:
    pending = _pending(db, job.id)
    steps = sorted(job.steps, key=lambda s: s.order_index)
    result = {
        "status": job.status, "title": job.title, "progress": job.progress, "status_message": job.status_message,
        "pending_approvals": len(pending),
        "steps": [{"order": s.order_index + 1, "title": s.title, "status": s.status, "specialist": s.specialist,
                   "summary": s.result_summary} for s in steps],
    }
    # A step can also finish but say a person is needed (missing data, step budget used up). That note does not
    # stop the job, so it is raised once the job has finished: a job still running or waiting for a vendor is
    # not waiting for a person.
    flagged = job.status == "completed" and any(
        ((s.result_data or {}).get("data") or {}).get("needs_human") for s in steps)
    return result, job.status in NEEDS_HUMAN_STATUSES or bool(pending) or flagged


# ---------------------------------------------------------------- tools
@server.tool()
async def list_projects() -> AgentEnvelope:
    """List the construction projects Amber Computer knows about. Use a project's `id` with submit_job."""
    trace = uuid.uuid4().hex[:12]

    def work() -> list[dict]:
        with SessionLocal() as db:
            return [{"id": p.id, "name": p.name, "is_demo": p.is_demo}
                    for p in db.scalars(select(Project).order_by(Project.name))]

    projects = await _in_thread(work)
    return _envelope(f"{len(projects)} project(s).", result={"projects": projects}, trace_id=trace)


@server.tool()
async def list_specialists() -> AgentEnvelope:
    """List the specialist agents Amber Computer coordinates, what each is for, and the skills each provides."""
    from app.agents.skills import SKILLS
    from app.agents.specialists import SPECIALISTS

    trace = uuid.uuid4().hex[:12]
    specialists = [{"key": key, "name": s.name, "purpose": s.purpose, "capabilities": s.capabilities,
                    "skills": [{"key": k.key, "title": k.title, "description": k.description}
                               for k in SKILLS.values() if k.specialist == key]}
                   for key, s in SPECIALISTS.items()]
    return _envelope(f"{len(specialists)} specialist agents.", result={"specialists": specialists}, trace_id=trace)


@server.tool()
async def submit_job(
    instruction: Annotated[str, Field(description="The job in plain English, e.g. 'Find submittals more than "
                                                  "7 days overdue and prepare vendor follow-ups'")],
    project_id: Annotated[str, Field(description="Project id from list_projects")] = "prj_alpha",
    deadline: Annotated[date | None, Field(description="Optional due date (YYYY-MM-DD)")] = None,
    attachment_ids: Annotated[list[str], Field(description="Optional ids of the project's documents to read",
                                               max_length=10)] = [],  # noqa: B006 - pydantic copies defaults
) -> AgentEnvelope:
    """Start a new job. Amber Computer plans it and works in the background; this returns at once with the
    job_id. Then poll get_job_status. Nothing irreversible happens without a human approval."""
    from app.services.jobs import create_job

    trace = uuid.uuid4().hex[:12]

    def work() -> tuple[dict, bool, str]:
        with SessionLocal() as db:
            job = create_job(db, instruction=instruction, project_id=project_id, deadline=deadline,
                             attachment_ids=attachment_ids, source="an MCP client (Amber)")
            _log(db, trace, "submit_job", job_id=job.id, detail=instruction)
            db.refresh(job)
            result, needs_human = _status_result(db, job)
            return result, needs_human, job.id

    result, needs_human, jid = await _in_thread(work)
    return _envelope(f"Job {jid} started: {result['status_message']}", result=result, needs_human=needs_human,
                     job_id=jid, trace_id=trace)


@server.tool()
async def get_job_status(
    job_id: Annotated[str, Field(description="The job_id returned by submit_job")],
    wait_seconds: Annotated[int, Field(ge=0, le=30, description="Wait up to this long while the job is still "
                                                                "working, to avoid rapid polling")] = 0,
) -> AgentEnvelope:
    """Current status of a job: overall status, each step, and how many approvals are waiting.
    needs_human=true means a person must act (approve, answer, or retry) before the job can continue."""
    trace = uuid.uuid4().hex[:12]

    def work() -> tuple[dict, bool]:
        deadline = time.monotonic() + wait_seconds
        while True:
            with SessionLocal() as db:
                job = _job(db, job_id)
                if job.status not in RUNNING_STATUSES or time.monotonic() >= deadline:
                    return _status_result(db, job)
            time.sleep(0.5)

    result, needs_human = await _in_thread(work)
    return _envelope(result["status_message"] or result["status"], result=result, needs_human=needs_human,
                     job_id=job_id, trace_id=trace)


@server.tool()
async def list_pending_approvals(
    job_id: Annotated[str | None, Field(description="Only this job's approvals (omit for all jobs)")] = None,
) -> AgentEnvelope:
    """Actions waiting for a person's decision (e.g. emails to vendors, record updates), with the reason and
    evidence for each. Show these to a person; pass their decision to decide_approval."""
    from app.services.approvals import approval_view

    trace = uuid.uuid4().hex[:12]

    def work() -> list[dict]:
        with SessionLocal() as db:
            if job_id:
                _job(db, job_id)
            return [approval_view(db, a) for a in _pending(db, job_id)]

    approvals = await _in_thread(work)
    return _envelope(f"{len(approvals)} approval(s) waiting for a person." if approvals else "Nothing is waiting.",
                     result={"approvals": approvals}, needs_human=bool(approvals), job_id=job_id, trace_id=trace)


@server.tool()
async def decide_approval(
    approval_id: Annotated[str, Field(description="Approval id from list_pending_approvals")],
    decision: Annotated[Literal["approve", "reject"], Field(description="The PERSON's decision")],
    confirm_irreversible: Annotated[bool, Field(description="Must be true to approve an irreversible action "
                                                            "(is_irreversible=true), confirming the person "
                                                            "understood it cannot be undone")] = False,
    note: Annotated[str | None, Field(description="Optional note recorded with the decision", max_length=1000)] = None,
    approver_token: Annotated[str | None, Field(description="The approver's secret token (AMBER_APPROVER_TOKEN "
                                                            "on the server), given to you by the PERSON. Without "
                                                            "it the decision is refused", max_length=200)] = None,
) -> AgentEnvelope:
    """Record a person's decision on a pending action. Only call this with a decision a person actually made,
    and the approver token that person gave you: the server, not the client, decides who the approver is, so a
    client that submitted a job cannot approve it on its own. Refusals come back with ok=false and a stable
    result.error.code (approver_not_configured, approver_token_required, approver_token_invalid).
    An approved action is then performed by the job itself, exactly once; a decision cannot be changed later."""
    from app.services.approvals import ApproverError, authorize_approver, decide_and_continue

    trace = uuid.uuid4().hex[:12]

    def refuse(e: ApproverError) -> None:
        with SessionLocal() as db:  # a refused attempt is part of the audit trail
            _log(db, trace, f"decide_approval REFUSED ({e.code})", detail=approval_id)

    try:
        approver = authorize_approver("mcp", approver_token)
    except ApproverError as e:
        await _in_thread(refuse, e)
        return AgentEnvelope(ok=False, message=str(e), result={"error": {"code": e.code, "message": str(e)}},
                             needs_human=True, trace_id=trace)

    def work() -> tuple[dict, bool]:
        with SessionLocal() as db:
            view, resumed = decide_and_continue(db, approval_id, decision, note=note,
                                                confirm_irreversible=confirm_irreversible, user_id=approver,
                                                via="mcp")
            _log(db, trace, f"decide_approval ({decision}) as {approver}", job_id=view["job_id"], detail=view["title"])
            return view, resumed

    view, resumed = await _in_thread(work)
    verb = "approved" if decision == "approve" else "rejected"
    return _envelope(f"'{view['title']}' {verb}." + (" The job is continuing." if resumed else ""),
                     result={**view, "job_resumed": resumed}, job_id=view["job_id"], trace_id=trace)


@server.tool()
async def list_questions(
    job_id: Annotated[str | None, Field(description="Only this job's questions (omit for all jobs)")] = None,
) -> AgentEnvelope:
    """Questions Amber asked because it was not sure enough to continue, with its confidence and the reasons.
    Show these to a person; pass their answer to answer_question."""
    from sqlalchemy import select

    from app.models import ClarificationRequest
    from app.services.clarifications import view

    trace = uuid.uuid4().hex[:12]

    def work() -> list[dict]:
        with SessionLocal() as db:
            stmt = select(ClarificationRequest).where(ClarificationRequest.status == "pending")
            if job_id:
                _job(db, job_id)
                stmt = stmt.where(ClarificationRequest.job_id == job_id)
            return [view(q, db) for q in db.scalars(stmt.order_by(ClarificationRequest.created_at))]

    questions = await _in_thread(work)
    return _envelope(f"{len(questions)} question(s) waiting for a person." if questions else "No open questions.",
                     result={"questions": questions}, needs_human=bool(questions), job_id=job_id, trace_id=trace)


@server.tool()
async def answer_question(
    question_id: Annotated[str, Field(description="Question id from list_questions")],
    answer: Annotated[str, Field(description="The PERSON's answer, in their words", min_length=1, max_length=2000)],
    proceed: Annotated[bool, Field(description="True = continue with this answer; False = stop (pause the job)")] = True,
) -> AgentEnvelope:
    """Pass a person's answer to Amber's question. Only call this with an answer a person actually gave.
    With proceed=true the job continues from where it stopped (the work is not redone)."""
    from app.services.clarifications import answer_and_continue

    trace = uuid.uuid4().hex[:12]

    def work() -> tuple[dict, bool]:
        with SessionLocal() as db:
            v, resumed = answer_and_continue(db, question_id, answer, proceed, user_id="mcp-client")
            _log(db, trace, "answer_question", job_id=v["job_id"], detail=v["question"][:200])
            return v, resumed

    v, resumed = await _in_thread(work)
    return _envelope("Answer recorded." + (" The job is continuing." if resumed else " The job is paused."),
                     result={**v, "job_resumed": resumed}, job_id=v["job_id"], trace_id=trace)


@server.tool()
async def get_job_report(job_id: Annotated[str, Field(description="The job_id returned by submit_job")]
                         ) -> AgentEnvelope:
    """The job's final report (Markdown) with the evidence behind it, recommendations, missing information and
    conflicts. If the job has not finished, says so and returns what is available so far."""
    trace = uuid.uuid4().hex[:12]

    def work() -> tuple[dict, list, float | None, bool]:
        with SessionLocal() as db:
            job = _job(db, job_id)
            steps = sorted(job.steps, key=lambda s: s.order_index)
            done = [s.result_data or {} for s in steps if s.status == "completed"]
            evidence = {(e.get("type"), e.get("id"), e.get("label")): e for d in done for e in d.get("evidence", [])}
            # Provisional (Phase 5 replaces it): a chain is only as sure as its weakest completed step.
            confs = [d["confidence"] for d in done if isinstance(d.get("confidence"), (int, float))]
            status, needs_human = _status_result(db, job)

            def gather(key: str) -> list:
                return list(dict.fromkeys(x for d in done for x in d.get(key, [])))

            result = {"status": job.status, "title": job.title, "report_markdown": job.final_report,
                      "recommendations": gather("recommendations"), "missing_information": gather("missing_information"),
                      "conflicts": gather("conflicts"), "assumptions": gather("assumptions"),
                      "steps": status["steps"]}
            return result, list(evidence.values()), (min(confs) if confs else None), needs_human

    result, evidence, confidence, needs_human = await _in_thread(work)
    message = ("Final report ready." if result["status"] == "completed"
               else f"The job is not finished yet (status: {result['status']}); this is the work so far.")
    return _envelope(message, result=result, evidence=evidence, confidence=confidence, needs_human=needs_human,
                     job_id=job_id, trace_id=trace)


@server.tool()
async def advance_simulation(
    days: Annotated[int, Field(ge=1, le=14, description="Simulated days to pass (1-14)")] = 1,
) -> AgentEnvelope:
    """DEMO MODE ONLY. Move simulated time forward: vendors may reply, dates may slip, and jobs waiting for
    a reply continue. Use it to demonstrate multi-day work in minutes."""
    from app.simulation.service import advance_and_continue

    trace = uuid.uuid4().hex[:12]
    if not get_settings().demo_mode:
        raise ToolError("advance_simulation is only available in demo mode")

    def work() -> dict:
        with SessionLocal() as db:
            out = advance_and_continue(db, days)
            _log(db, trace, f"advance_simulation ({days} day(s))", detail=" | ".join(out["happened"]))
            return out

    out = await _in_thread(work)
    return _envelope(out["happened"][0] if out["happened"] else f"Day {out['day']}.", result=out, trace_id=trace)


# ---------------------------------------------------------------- one tool per remote specialist skill
async def _ask_specialist(name: str, request: LeadTimeIn) -> AgentEnvelope:
    """Same path the conductor uses: the contract-checked client (HTTP if a service URL is set)."""
    from app.remote import client as remote
    from app.remote.contracts import REMOTE_CONTRACTS

    trace = uuid.uuid4().hex[:12]
    c = REMOTE_CONTRACTS[name]
    try:
        res = await anyio.to_thread.run_sync(partial(remote.call, name, request))
    except remote.RemoteError as e:
        raise ToolError(f"{c.title} gave no answer: {e.message}") from None
    out = res.output
    return _envelope(f"{c.title}: likely {out.likely.isoformat()} (range {out.earliest.isoformat()} to "
                     f"{out.latest.isoformat()}). {out.method}",
                     result={**out.model_dump(mode="json"), "specialist": name, "contract": c.label,
                             "transport": res.transport}, trace_id=trace)


@server.tool()
async def estimate_lead_time(request: LeadTimeIn) -> AgentEnvelope:
    """Lead-Time Estimator (contract lead_time_estimate@1.0): a QUICK delivery-date range from a quoted lead
    time, counted from the order date. Deliberately simple and sometimes wrong - it ignores conditions such as
    'after approval of drawings'. Compare with estimate_lead_time_from_history before relying on it."""
    return await _ask_specialist("leadtime_quick", request)


@server.tool()
async def estimate_lead_time_from_history(request: LeadTimeIn) -> AgentEnvelope:
    """Delivery History Analyst (contract lead_time_estimate@1.0): an independent delivery-date range. Reads
    when the lead time really starts (e.g. after drawing approval: approval_days are added) and adds how late
    this supplier's past deliveries were (vendor_slip_days)."""
    return await _ask_specialist("leadtime_history", request)


# ---------------------------------------------------------------- stdio entry point
def main() -> int:
    """`python -m app.mcp_server` - run over stdio with its own job worker."""
    import logging
    import sys

    from app.config import DATA_DIR
    from app.database import init_db
    from app.seed import seed_demo_data
    from app.workers import worker
    from app.workers.lock import acquire_worker_lock, already_running_message

    # stdout carries the MCP protocol, so every log line must go to stderr
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    lock = acquire_worker_lock(DATA_DIR)
    if lock is None:
        print(already_running_message(DATA_DIR), file=sys.stderr)
        return 2
    init_db()
    if get_settings().demo_mode:
        with SessionLocal() as db:
            seed_demo_data(db)
    worker.start()
    worker.recover()
    try:
        server.run("stdio")
    finally:
        worker.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

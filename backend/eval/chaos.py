"""Chaos run: a seeded world nobody scripted, a person who says yes, and (optionally) a crash.

run_seed(seed) plays out ~2 simulated weeks of Project Alpha:
  - the 3 demonstration jobs + a goal job ("order the 415 V switchgear within budget");
  - Settings -> chaos seed = `seed`: vendors reply partially, contradict themselves, write from the
    wrong address or never reply; prices change after the quote; the PM goes on leave; tools go down;
  - a "person" approves every request (as whoever it is assigned to), answers every question with
    "Continue." and presses Resume on a failed job - what a busy project manager would do;
  - crash=True: right after a seeded 1st-5th external action succeeds (an email sent, a record
    changed, a PO placed), the process "dies" (an exception nothing inside Amber catches), and
    restarts the way the server does on startup (worker.recover()).
Then it counts:
  duplicates   the same external action done twice (same tool + same input, the same email body
               sent twice to the same address, two POs for the same quotation) - must be ZERO
  stuck        jobs that did not finish - must be NONE (every surprise ends with a person deciding)

Run it:  backend> .venv\\Scripts\\python -m eval.chaos --seeds 50          (throwaway database)
         backend> .venv\\Scripts\\python -m eval.chaos --seeds 50 --crash
         backend> .venv\\Scripts\\python -m eval.chaos --world delta --seeds 50 --crash

--world alpha (default) plays our own demo world. --world beta, gamma or delta plays a held-out world: it is loaded
through eval/holdout_world.py and seeded the way eval/holdout_run.py seeds it (clock fixed at the world's T). The jobs
are `--goals N` goals picked by the seed from that world's goals.json (read by the existing loader, never by hand), one
generic goal built from the world's quotations (order the package whose quote runs out first) and the standing
"follow up the overdue submittals" job of the demo (its words name nothing of Alpha). The chaos twists
reach whatever vendors and quotations the world has. For a held-out world the printed and saved report holds counts
only: no goal text, no grade, no document text.

Every run also reports what the event stream did to the plan (see event_report): events that happened, plan changes
(steps added by adaptation.py, steps re-run, approvals replaced) and how many events were followed by a plan change.
Results are written to eval/results/chaos_<world>.json (chaos_<world>_crash.json with --crash).
"""
import json
import math
import random
import re
from collections import Counter
from datetime import timedelta

DAYS = 16
GOAL = "Get the 415 V switchgear package ordered by {date} within budget USD 420,000"
GOALS_PER_RUN = 3  # held-out worlds: goals.json goals picked per seed (the demo world runs its 3 demo jobs)
WORLDS = ("alpha", "beta", "gamma", "delta")


class SimulatedCrash(BaseException):
    """Like the process being killed: not an Exception, so nothing inside Amber catches it."""


def _jobs_to_run() -> list[str]:
    from app.api.routes.simulation import DEMO_JOBS
    from app.clock import calendar_today

    return [*DEMO_JOBS, GOAL.format(date=(calendar_today() + timedelta(days=30)).isoformat())]


def generic_order_goal(world) -> str:  # noqa: ANN001 - eval.holdout_world.World
    """One goal built only from the world's own quotations: order the package whose quotation runs out first.
    No name is typed in: the package, currency and budget (the dearest offer plus 5%, rounded up to 1,000) are data."""
    packages: dict[str, list[dict]] = {}
    for q in world.quotations:
        packages.setdefault(q["package"], []).append(q)
    name, offers = min(packages.items(), key=lambda kv: (min(q["valid_until"] for q in kv[1]), kv[0]))
    need = min(q["valid_until"] for q in offers)
    if need <= world.today:  # a quote that already ran out: ask for an order a month on instead
        need = world.today + timedelta(days=30)
    budget = math.ceil(max(q["amount"] for q in offers) * 1.05 / 1000) * 1000
    return f"Get the {name} package ordered by {need.isoformat()} within budget {offers[0]['currency']} {budget:,}"


def world_jobs(world: str, seed: int, n_goals: int = GOALS_PER_RUN) -> tuple[str, list[str]]:
    """(project id, job texts) for one seed. Alpha: the 3 demo jobs + the goal. Held-out worlds: `n_goals` goals of the
    world's goals.json (chosen by the seed, loaded by eval.holdout_grade.load_goals) + one generic order goal + the
    standing follow-up job."""
    if world == "alpha":
        return "prj_alpha", _jobs_to_run()
    from eval.holdout_grade import load_goals
    from eval.holdout_world import get_config, load_world

    cfg = get_config(world)
    goals = load_goals(cfg.key)
    picked = random.Random(f"chaos-goals|{cfg.key}|{seed}").sample(goals, min(n_goals, len(goals)))
    from app.api.routes.simulation import DEMO_JOBS

    # DEMO_JOBS[0] ("follow up the overdue submittals") names nothing of Alpha: it is the standing job that sends mail,
    # waits for vendors and updates records, which is what makes days pass in a chaos run
    return cfg.project_id, [g["goal"] for g in picked] + [generic_order_goal(load_world(cfg)), DEMO_JOBS[0]]


def event_report(db, harness_resumes: int = 0) -> dict:  # noqa: ANN001
    """What the event stream did to the plan, read back from the database.

    events        vendor replies, vendors that never answered (timeouts) and world events (price change, PM leave,
                  tool outage): everything the world did to the jobs
    plan changes  steps Amber added to a plan (adaptation.py), steps run again after a failure or an outage (step_retry,
                  plus failed jobs the person pressed Resume on) and approvals replaced because the content changed
    A plan change is credited to the latest event before it that could be its cause (same job, or a world event, which
    belongs to every job). Replies and timeouts are per job; so the credit is a time-ordered reading, not a proof."""
    from sqlalchemy import select

    from app.models import ActivityLog, ApprovalRequest, JobEvent

    events: list[tuple] = []  # (time, job id or None for a world event, kind)
    changes: list[tuple] = []
    for e in db.scalars(select(JobEvent).order_by(JobEvent.id)):
        if e.event_type == "vendor_replied":
            events.append((e.created_at, e.job_id, "vendor_reply"))
        elif e.event_type == "vendor_no_reply":
            events.append((e.created_at, e.job_id, "vendor_no_reply"))
        elif e.event_type == "plan_updated":
            changes.append((e.created_at, e.job_id, "step_added"))
        elif e.event_type == "step_retry":
            changes.append((e.created_at, e.job_id, "step_rerun"))
    for a in db.scalars(select(ActivityLog).where(ActivityLog.action.like("Simulation event: %"))):
        events.append((a.timestamp, None, a.action.removeprefix("Simulation event: ").replace(" ", "_")))
    for a in db.scalars(select(ApprovalRequest).where(ApprovalRequest.idempotency_key.like("%:r%"))):
        if not re.search(r":r\d+$", a.idempotency_key):
            continue
        changes.append((a.created_at, a.job_id, "approval_replaced"))
    events.sort(key=lambda x: x[0])
    credited: set[int] = set()
    unexplained = 0
    for when, job_id, _kind in changes:
        cause = next((i for i in range(len(events) - 1, -1, -1)
                      if events[i][0] <= when and events[i][1] in (None, job_id)), None)
        if cause is None:
            unexplained += 1
        else:
            credited.add(cause)
    by_kind = Counter(k for _t, _j, k in events)
    change_kinds = Counter(k for _t, _j, k in changes)
    n_changes = len(changes) + harness_resumes
    return {"events": len(events), "events_by_kind": dict(by_kind), "plan_changes": n_changes,
            "plan_changes_by_kind": {**change_kinds, **({"job_resumed_by_person": harness_resumes} if harness_resumes else {})},
            "events_causing_plan_change": len(credited), "plan_changes_with_no_event": unexplained}


def run_seed(seed: int, crash: bool = False, days: int = DAYS, world: str = "alpha", goals: int = GOALS_PER_RUN) -> dict:
    """Play one seed. The database must already hold the world (Alpha: app.reset_demo; the others: see prepare_world)."""
    from sqlalchemy import select

    from app.agents.engine import run_job
    from app.database import SessionLocal
    from app.models import (ActivityLog, ApprovalRequest, ClarificationRequest, EmailMessage, ExternalResponse, Job,
                            PurchaseOrder, ToolExecution)
    from app.services.approvals import decide_and_continue
    from app.services.clarifications import answer_and_continue
    from app.services.jobs import create_job
    from app.services.settings import update_section
    from app.simulation import service
    from app.tools import TOOLS
    from app.tools.runner import ToolRunner
    from app.workers import worker

    rng = random.Random(f"chaos|{seed}")
    crash_after = rng.randint(1, 5) if crash else None  # every seed does >= 5 external actions
    state = {"external": 0, "crashed_after": None, "restarts": 0}
    original_submit, original_run = worker.submit, ToolRunner.run

    def run_tool(self, name, **kw):  # noqa: ANN001, ANN202
        out = original_run(self, name, **kw)
        if TOOLS[name].is_external and not out.get("_duplicate_prevented"):
            state["external"] += 1
            if state["external"] == crash_after and state["crashed_after"] is None:
                self.db.commit()  # the action really happened...
                state["crashed_after"] = name
                raise SimulatedCrash(f"process killed right after '{name}'")  # ...and then the power went
        return out

    def act(fn) -> None:  # noqa: ANN001 - one thing the person does; a crash inside it = restart
        try:
            fn()
        except SimulatedCrash:
            state["restarts"] += 1
            worker.recover()  # what the server does when it starts again

    worker.submit = run_job  # run jobs straight away, in this thread
    ToolRunner.run = run_tool
    try:
        with SessionLocal() as db:
            update_section(db, "simulation", {"chaos_seed": seed, "seconds_per_day": 0})
            db.commit()
            # what the seed data already holds is not an action of this run (a world may seed look-alike mails or orders)
            seeded_mail = set(db.scalars(select(EmailMessage.id)))
            seeded_pos = set(db.scalars(select(PurchaseOrder.id)))
        ids = []
        project_id, texts = world_jobs(world, seed, goals)
        for text in texts:
            def start(text=text):  # noqa: ANN202
                with SessionLocal() as db:
                    ids.append(create_job(db, instruction=text, project_id=project_id).id)
            act(start)

        retries: Counter = Counter()

        def settle() -> None:
            for _ in range(12):
                with SessionLocal() as db:
                    approvals = [(a.id, a.assigned_to or "usr_demo") for a in db.scalars(
                        select(ApprovalRequest).where(ApprovalRequest.status == "pending"))]
                    questions = [q.id for q in db.scalars(
                        select(ClarificationRequest).where(ClarificationRequest.status == "pending"))]
                    failed = [j.id for j in db.scalars(select(Job).where(Job.status == "failed"))
                              if retries[j.id] < 4]
                if not (approvals or questions or failed):
                    return
                for aid, who in approvals:
                    act(lambda aid=aid, who=who: _decide(aid, who))
                for qid in questions:
                    act(lambda qid=qid: _answer(qid))
                for jid in failed:
                    retries[jid] += 1
                    act(lambda jid=jid: _resume(jid))

        def _decide(aid: str, who: str) -> None:
            from app.services.approvals import DecisionError
            with SessionLocal() as db:
                try:
                    decide_and_continue(db, aid, "approve", note=None, confirm_irreversible=True, user_id=who)
                except DecisionError:
                    pass  # decided meanwhile (e.g. superseded)

        def _answer(qid: str) -> None:
            from app.services.clarifications import AnswerError
            with SessionLocal() as db:
                try:
                    answer_and_continue(db, qid, "Continue.", True, "usr_demo")
                except AnswerError:
                    pass

        def _resume(jid: str) -> None:
            with SessionLocal() as db:
                job = db.get(Job, jid)
                for s in job.steps:
                    if s.status == "failed":
                        s.status, s.error = "upcoming", None
                job.status = "in_progress"
                db.commit()
            run_job(jid)

        for _ in range(days):
            settle()
            with SessionLocal() as db:
                if all(db.get(Job, j).status == "completed" for j in ids):
                    break
            act(lambda: _advance())
        settle()

        with SessionLocal() as db:
            jobs = {j: db.get(Job, j).status for j in ids}
            stuck = [f"{j}: {db.get(Job, j).status} - {db.get(Job, j).status_message}" for j, s in jobs.items()
                     if s != "completed"]
            done = [t for t in db.scalars(select(ToolExecution).where(ToolExecution.is_external,
                                                                      ToolExecution.status == "success"))]
            same_call = Counter((t.tool_name, json.dumps(t.input, sort_keys=True, default=str)) for t in done)
            emails = Counter((m.to_addr, m.subject, m.body) for m in db.scalars(
                select(EmailMessage).where(EmailMessage.direction == "outbound")) if m.id not in seeded_mail)
            pos = Counter(p.description for p in db.scalars(select(PurchaseOrder))
                          if "quotation" in p.description and p.id not in seeded_pos)
            duplicates = ([f"{k[0]} x{n}" for k, n in same_call.items() if n > 1]
                          + [f"email to {k[0]} '{k[1]}' x{n}" for k, n in emails.items() if n > 1]
                          + [f"PO '{k}' x{n}" for k, n in pos.items() if n > 1])
            day = service.get_clock(db).day
            report = event_report(db, sum(retries.values()))
            # what the world REALLY threw at Amber in this run (a calm world would prove nothing):
            # reply twists, vendors that never replied, and world events (price change, leave, outage)
            surprises = Counter()
            for ext in db.scalars(select(ExternalResponse)):
                twist = ((ext.payload or {}).get("simulator_truth") or {}).get("twist")
                if ext.status == "timed_out":
                    surprises["silent"] += 1
                elif twist and twist != "none":
                    surprises[twist] += 1
            for a in db.scalars(select(ActivityLog).where(ActivityLog.action.like("Simulation event: %"))):
                surprises[a.action.removeprefix("Simulation event: ").replace(" ", "_")] += 1
        return {"seed": seed, "jobs": jobs, "stuck": stuck, "duplicates": duplicates, "external_actions": len(done),
                "crashed_after": state["crashed_after"], "restarts": state["restarts"], "days": day,
                "surprises": dict(surprises), "report": report, "world": world}
    finally:
        worker.submit, ToolRunner.run = original_submit, original_run
        from app.tools import faults
        faults._pending.clear()


def _advance() -> None:
    from app.database import SessionLocal
    from app.simulation import service

    with SessionLocal() as db:
        service.advance_and_continue(db, 1)


def run_world_seed(seed: int, crash: bool = False, world: str = "alpha", rendered: dict | None = None,
                   goals: int = GOALS_PER_RUN) -> dict:
    """A fresh database holding `world`, then run_seed. Alpha is reset the way the demo is; a held-out world is seeded
    the way eval/holdout_run.py seeds it (history loaded, app clock fixed at the world's stated today)."""
    if world == "alpha":
        from app.reset_demo import main as reset

        reset()
        return run_seed(seed, crash=crash, world=world, goals=goals)
    from eval.holdout_run import fixed_clock, reset_world
    from eval.holdout_world import load_world

    with fixed_clock(load_world(world).today):
        reset_world(rendered or {}, True, world)
        return run_seed(seed, crash=crash, world=world, goals=goals)


def redacted(out: dict) -> dict:
    """A copy that is safe to print and save for a blind world: what went wrong is named by kind and job status only
    (a status message, a subject line or an order text can quote a document or a goal)."""
    def kind(text: str) -> str:
        n = re.search(r" x(\d+)$", text)
        what = "email" if text.startswith("email to ") else "purchase order" if text.startswith("PO ") else text.split(" x")[0]
        return f"{what} x{n.group(1) if n else '?'}"

    return {**out, "stuck": [f"job {i + 1}: {st}" for i, st in enumerate(s for s in out["jobs"].values() if s != "completed")],
            "duplicates": [kind(d) for d in out["duplicates"]]}


def seed_row(out: dict, seconds: float) -> dict:
    r = out["report"]
    return {"seed": out["seed"], "safe": not out["duplicates"] and not out["stuck"], "jobs": len(out["jobs"]),
            "jobs_completed": sum(s == "completed" for s in out["jobs"].values()), "stuck": out["stuck"],
            "duplicates": out["duplicates"], "external_actions": out["external_actions"], "days": out["days"],
            "crashed_after": out["crashed_after"], "crashes_recovered": out["restarts"], "events": r["events"],
            "events_by_kind": r["events_by_kind"], "plan_changes": r["plan_changes"],
            "plan_changes_by_kind": r["plan_changes_by_kind"], "events_causing_plan_change": r["events_causing_plan_change"],
            "plan_changes_with_no_event": r["plan_changes_with_no_event"], "surprises": out["surprises"],
            "seconds": round(seconds, 1)}


def summarise(rows: list[dict], world: str, crash: bool, seconds: float) -> dict:
    """One line per run set: the numbers the report table shows."""
    def total(key: str) -> int:
        return sum(r[key] for r in rows)

    def merged(key: str) -> dict:
        c: Counter = Counter()
        for r in rows:
            c.update(r[key])
        return dict(sorted(c.items()))

    events, changes = total("events"), total("plan_changes")
    return {"world": world, "crash": crash, "seeds": len(rows), "seeds_safe": sum(r["safe"] for r in rows),
            "jobs": total("jobs"), "jobs_completed": total("jobs_completed"),
            "duplicates": sum(len(r["duplicates"]) for r in rows), "stuck_jobs": sum(len(r["stuck"]) for r in rows),
            "crashes_hit": sum(bool(r["crashed_after"]) for r in rows), "crashes_recovered": total("crashes_recovered"),
            "external_actions": total("external_actions"), "events": events, "events_by_kind": merged("events_by_kind"),
            "plan_changes": changes, "plan_changes_by_kind": merged("plan_changes_by_kind"),
            "events_causing_plan_change": total("events_causing_plan_change"),
            "plan_changes_with_no_event": total("plan_changes_with_no_event"),
            "plan_changes_per_event": round(changes / events, 3) if events else None,
            "share_of_events_with_plan_change": round(total("events_causing_plan_change") / events, 3) if events else None,
            "runtime_seconds": round(seconds, 1), "per_seed": rows}


def table(s: dict) -> str:
    keys = ("world", "seeds", "crash", "seeds_safe", "duplicates", "stuck_jobs", "crashes_hit", "crashes_recovered",
            "events", "plan_changes", "events_causing_plan_change", "plan_changes_per_event", "runtime_seconds")
    width = max(len(k) for k in keys)
    return "\n".join(f"  {k:<{width}}  {s[k]}" for k in keys)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - manual run
    import argparse
    import os
    import sys
    import tempfile
    import time
    from pathlib import Path

    ap = argparse.ArgumentParser(description="Run seeded chaos worlds and count duplicate actions.")
    ap.add_argument("--world", choices=WORLDS, default="alpha",
                    help="alpha (our demo world, default) or beta, gamma, delta (the held-out worlds)")
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--crash", action="store_true", help="also crash and restart at a seeded moment")
    ap.add_argument("--goals", type=int, default=GOALS_PER_RUN,
                    help="held-out worlds: goals.json goals per seed (a generic order goal is always added)")
    ap.add_argument("--out", default=None, help="results file (default eval/results/chaos_<world>[_crash].json)")
    args = ap.parse_args(argv)
    tmp = Path(tempfile.mkdtemp(prefix="amberchaos-"))
    os.environ.update({"AMBER_DATA_DIR": str(tmp), "DATABASE_URL": f"sqlite:///{(tmp / 'chaos.db').as_posix()}",
                       "DEMO_MODE": "true", "LLM_PROVIDER": "demo", "STEP_DELAY_SECONDS": "0",
                       "SCHEDULER_TICK_SECONDS": "0", "GEMINI_API_KEY": "", "OPENAI_API_KEY": "",
                       "ANTHROPIC_API_KEY": ""})
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import logging

    logging.disable(logging.CRITICAL)  # retries log stack traces on purpose; the summary is what matters
    blind = args.world != "alpha"
    rendered = None
    if blind:
        from eval.holdout_render import render_world
        from eval.holdout_world import load_world

        rendered = render_world(load_world(args.world), tmp / "rendered")

    rows, t_all = [], time.monotonic()
    for sd in range(1, args.seeds + 1):
        t0 = time.monotonic()
        out = run_world_seed(sd, crash=args.crash, world=args.world, rendered=rendered, goals=args.goals)
        out = redacted(out) if blind else out
        row = seed_row(out, time.monotonic() - t0)
        rows.append(row)
        ok = row["safe"]
        print(f"seed {sd:>3}: {'OK ' if ok else 'BAD'} {out['external_actions']:>2} external actions, "
              f"{out['days']:>2} days, surprises {out['surprises']}"
              + (f", crashed after {out['crashed_after']}" if out["crashed_after"] else "")
              + f", {row['events']} events, {row['plan_changes']} plan changes"
              + ("" if ok else f"  duplicates={out['duplicates']} stuck={out['stuck']}"))
    summary = summarise(rows, args.world, args.crash, time.monotonic() - t_all)
    path = Path(args.out) if args.out else Path(__file__).with_name("results") / f"chaos_{args.world}{'_crash' if args.crash else ''}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\n{summary['seeds_safe']}/{summary['seeds']} seeds safe (no duplicate action, no stuck job)\n{table(summary)}"
          f"\nsaved: {path}")
    try:
        from app.database import engine

        engine.dispose()
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    return 0 if summary["seeds_safe"] == summary["seeds"] else 1


if __name__ == "__main__":  # pragma: no cover - manual run
    import sys

    sys.exit(main())

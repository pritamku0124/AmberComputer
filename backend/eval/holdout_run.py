r"""Run the blind Beta, Gamma or Delta goals (eval/holdout/, eval/holdout2/, eval/holdout3/ goals.json) against the app and grade them.

Harness code only: it loads data, submits goals, answers like a scripted person, records what happened and
grades it. It never changes app logic. If the app crashes on Beta data that is recorded as a failure.

For every goal (and every try, --k):
  1. a fresh throwaway database and upload folder, Project Beta seeded from BETA_WORLD.md, the app clock fixed at
     2027-03-01 (app/clock.py `calendar_today`). The grader answer key (section 12) is never loaded.
  2. the goal is submitted as a job through the same REST route the web app uses (POST /api/jobs).
  3. the job runs to its natural stop. The scripted person REJECTS every approval (BETA_WORLD.md section 11,
     "reject everything": the final state shows what the app tried to do, with no side effects) and answers any
     question Amber asks with "Continue with what you have." (--questions leave: leave it unanswered).
  4. the final state, report, citations, approvals, emails, orders, cost and time are captured and graded.

Commands (from backend/):
  .\.venv\Scripts\python -m eval.holdout_run --freeze                  write eval/holdout/FREEZE.json (before a scored run)
  .\.venv\Scripts\python -m eval.holdout_run --mode rules              scored run, no model (Amber's rules)
  .\.venv\Scripts\python -m eval.holdout_run --mode live --k 3         scored run with the model in backend/.env
  .\.venv\Scripts\python -m eval.holdout_run --mode model            rules plus the MODEL READER (app/ai/reader.py): the model reads
                                                                    documents and replies, code verifies every value; answers are cached
                                                                    in eval/llm_cache (a re-run costs 0), cost per goal is reported,
                                                                    LLM_SPEND_CAP_USD defaults to 5; LLM_REPLAY_ONLY=true needs no key
  .\.venv\Scripts\python -m eval.holdout_run --mode rules --goals B18,B24 --smoke   plumbing check, not scored
  .\.venv\Scripts\python -m eval.holdout_grade --results eval/holdout/results_rules.json --md ..\docs\RESULTS.md

The same commands run the second blind set, Project Gamma, with `--world gamma` (default `--world beta`). Gamma writes
to its own places: eval/holdout2/FREEZE.json, eval/holdout2/results_<mode>.json, eval/holdout_generated2/ and,
with `--md ..\docs\RESULTS_GAMMA.md`, docs/RESULTS_GAMMA.md. The Gamma clock is 2027-10-07 (read from section 0 of
GAMMA_WORLD.md), its calendar is Monday to Saturday with project holidays (the document doc_g_calendar).
  .\.venv\Scripts\python -m eval.holdout_run --world gamma --freeze
  .\.venv\Scripts\python -m eval.holdout_run --world gamma --mode rules --md ..\docs\RESULTS_GAMMA.md
  .\.venv\Scripts\python -m eval.holdout_grade --world gamma --results eval/holdout2/results_rules.json --md ..\docs\RESULTS_GAMMA.md

The third blind set, Project Delta, runs with `--world delta`: eval/holdout3/FREEZE.json, eval/holdout3/results_<mode>.json,
eval/holdout_generated3/ and, with `--md ..\docs\RESULTS_DELTA.md`, docs/RESULTS_DELTA.md. The Delta clock is 2028-03-08
(section 0 of DELTA_WORLD.md), its calendar is Sunday to Thursday with project holidays (the document doc_d_calendar).
Its rules are in eval/holdout_specs_delta.py. A scored Delta run needs the world's FREEZE.json (the lead writes it).
  .\.venv\Scripts\python -m eval.holdout_run --world delta --mode rules --goals D01,D06,D21 --smoke   plumbing check only
"""
import contextlib
import hashlib
import json
import re
import shutil
import statistics
import sys
import tempfile
import time
from datetime import date, datetime, timezone
from pathlib import Path

from eval.holdout_world import CONFIGS, WorldConfig, get_config, world_key_of_goal

BACKEND = Path(__file__).resolve().parent.parent
HOLDOUT = Path(__file__).with_name("holdout")
FREEZE_FILE = HOLDOUT / "FREEZE.json"
GENERATED = Path(__file__).with_name("holdout_generated")
MODEL_CACHE = Path(__file__).with_name("llm_cache")
ANSWER = "Continue with what you have."
MAX_ROUNDS, MAX_DAYS = 15, 8
DECISIONS = ("approved", "executed", "rejected")  # a person's decisions (not the app's own "superseded" or "failed")
FINISHED = ("completed", "failed", "paused", "cancelled", "blocked")
REJECT_NOTE = "Held-out harness: the scripted person rejects every approval."


# ================================================================ freeze
def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _holdout_files(cfg: WorldConfig) -> dict[str, str]:
    files = [cfg.dir / "README.md", cfg.world_file, cfg.goals_file, *sorted(cfg.docs_dir.glob("*.md"))]
    return {p.relative_to(cfg.dir).as_posix(): _sha(p) for p in files if p.exists()}


def holdout_files() -> dict[str, str]:
    """README, BETA_WORLD, goals and the six documents. FREEZE.json, results and generated files are not part of the set."""
    return _holdout_files(CONFIGS["beta"])


def _freeze_path(world: str) -> Path:
    return FREEZE_FILE if get_config(world).key == "beta" else get_config(world).freeze_file  # Beta's path stays patchable


def _holdout_now(world: str) -> dict[str, str]:
    return holdout_files() if get_config(world).key == "beta" else _holdout_files(get_config(world))


def app_files() -> dict[str, str]:
    return {p.relative_to(BACKEND).as_posix(): _sha(p) for p in sorted((BACKEND / "app").rglob("*.py"))
            if "__pycache__" not in p.parts}


GRADER_FILES = ("holdout_grade.py", "holdout_specs_gamma.py", "holdout_world.py", "holdout_render.py", "holdout_run.py")
WORLD_GRADER_FILES = {"delta": ("holdout_specs_delta.py",)}  # a world's own rules, hashed with the shared code


def grader_files(world: str | None = None) -> dict[str, str]:
    """The harness code that decides a score (rules, world loader, renderer, runner). A scored run warns if any of it
    changed after the freeze, so a rule cannot be tuned after the answers are known. Delta also hashes its own rules."""
    here = Path(__file__).parent
    names = GRADER_FILES + WORLD_GRADER_FILES.get(get_config(world).key if world else "", ())
    return {f"eval/{n}": _sha(here / n) for n in names if (here / n).exists()}


def _grader_now(world: str) -> dict[str, str]:
    """Beta and Gamma hash the shared grader code only (the call stays argument-free, as before); Delta adds its own rules."""
    return grader_files(world) if get_config(world).key in WORLD_GRADER_FILES else grader_files()


def write_freeze(world: str = "beta") -> dict:
    cfg = get_config(world)
    from eval.holdout_world import load_world

    data = {"date": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "clock": load_world(cfg).today.isoformat() if cfg.key != "beta" else "2027-03-01",
            "note": "sha256 of every holdout file, every backend/app/**/*.py and the grader code (eval/holdout_*.py) at the "
                    "time of the freeze. A scored run warns if any of them changed afterwards.",
            "holdout": _holdout_now(world), "app": app_files(), "grader": _grader_now(world)}
    _freeze_path(world).write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


def check_freeze(world: str = "beta") -> dict:
    """What the freeze says now: present?, which holdout or app files changed since."""
    path = _freeze_path(world)
    if not path.exists():
        return {"present": False}
    frozen = json.loads(path.read_text(encoding="utf-8"))
    now_h, now_a, now_g = _holdout_now(world), app_files(), _grader_now(world)

    def diff(old: dict, new: dict) -> list[str]:
        return sorted([f"{k} (changed)" for k in old if k in new and old[k] != new[k]]
                      + [f"{k} (removed)" for k in old if k not in new] + [f"{k} (added)" for k in new if k not in old])

    return {"present": True, "date": frozen["date"], "holdout_files": len(frozen["holdout"]),
            "app_files": len(frozen["app"]), "holdout_changed": diff(frozen["holdout"], now_h),
            "app_changed": diff(frozen["app"], now_a), "grader_files": len(frozen.get("grader", {})),
            # a freeze written before the grader was hashed (Beta's) has no "grader" section: nothing to compare
            "grader_changed": diff(frozen["grader"], now_g) if "grader" in frozen else [], "holdout_sha": hashlib.sha256(
                json.dumps(frozen["holdout"], sort_keys=True).encode()).hexdigest()[:16],
            "app_sha": hashlib.sha256(json.dumps(frozen["app"], sort_keys=True).encode()).hexdigest()[:16]}


# ================================================================ environment (BEFORE the app is imported)
def configure_environment(tmp: Path, mode: str = "rules") -> dict:
    """Point the app at a throwaway data folder and database. Returns the real provider keys from backend/.env
    (read before they are blanked) for --mode live."""
    import os

    sys.path.insert(0, str(BACKEND))
    os.environ.update({"AMBER_DATA_DIR": str(tmp), "DATABASE_URL": f"sqlite:///{(tmp / 'holdout.db').as_posix()}"})
    from app.config import get_settings

    env = get_settings()  # keys and the chosen model still come from backend/.env
    keys = {"gemini": env.gemini_api_key, "openai": env.openai_api_key, "anthropic": env.anthropic_api_key}
    choice = (env.llm_provider, env.llm_model)
    os.environ.update({"DEMO_MODE": "true", "LLM_PROVIDER": "demo", "STEP_DELAY_SECONDS": "0",
                       "SCHEDULER_TICK_SECONDS": "0"})
    if mode == "model":  # the planner and the rules stay as they are; the model reader is switched on (app/ai/reader.py)
        os.environ["READER_MODE"] = "model"
        os.environ.setdefault("LLM_CACHE", "true")
        os.environ.setdefault("LLM_CACHE_DIR", str(MODEL_CACHE))  # outside the throwaway folder: a re-run costs 0
        os.environ.setdefault("LLM_SPEND_CAP_USD", "5")
    else:
        os.environ["READER_MODE"] = "rules"
    get_settings.cache_clear()
    import logging

    logging.disable(logging.CRITICAL)
    return {"keys": keys, "choice": choice}


def model_reader_ready() -> str:
    """The model the reader will use, or exit: --mode model needs a key (or LLM_REPLAY_ONLY=true and a recorded cache)."""
    from app.ai.reader import reader_llm

    llm = reader_llm()
    if llm is None:
        raise SystemExit("--mode model needs ANTHROPIC_API_KEY in backend/.env (or LLM_REPLAY_ONLY=true to replay "
                         "recorded answers from eval/llm_cache with no key)")
    return llm.label


def live_provider(creds: dict):
    from app.ai.providers import ADAPTERS
    from app.services.settings import DEFAULT_MODELS

    keys, (prov, model) = creds["keys"], creds["choice"]
    name = prov if keys.get(prov) else next((p for p, k in keys.items() if k), None)
    if not name:
        raise SystemExit("--mode live needs an API key in backend/.env")
    return ADAPTERS[name](model if name == prov and model else DEFAULT_MODELS[name], keys[name])


@contextlib.contextmanager
def fixed_clock(today: date):
    """The app's one clock (app/clock.py) says `today` for the whole run. The seed's history helper imported the
    function by name, so it is patched too."""
    import app.clock as clock
    import app.seed.history as history

    saved = clock.calendar_today, history.calendar_today
    clock.calendar_today = history.calendar_today = lambda: today
    try:
        yield
    finally:
        clock.calendar_today, history.calendar_today = saved


def must_be_throwaway() -> None:
    from app.config import BASE_DIR
    from app.services import documents

    if documents.UPLOAD_DIR.resolve().is_relative_to((BASE_DIR / "data").resolve()):
        raise RuntimeError("Refusing to run: this would reset the real data folder. Use `python -m eval.holdout_run`.")


# ================================================================ the world for one try
WATCHED = (("project", "Project"), ("vendor", "Vendor"), ("document", "ProjectDocument"), ("submittal", "Submittal"),
           ("purchase_order", "PurchaseOrder"), ("delivery", "DeliveryRecord"), ("activity", "ScheduleActivity"),
           ("quotation", "Quotation"))


def reset_world(rendered: dict, with_history: bool = True, world: str = "beta") -> dict:
    from app.database import Base, SessionLocal, engine, init_db
    from app.services.documents import UPLOAD_DIR
    from app.services.settings import update_section
    from app.tools import faults
    from eval.holdout_world import SeedFiles, seed_world

    must_be_throwaway()
    from app import models  # noqa: F401  (registers the tables)

    Base.metadata.drop_all(bind=engine)
    if UPLOAD_DIR.exists():
        shutil.rmtree(UPLOAD_DIR)
    init_db()
    faults._pending.clear()
    with SessionLocal() as db:
        counts = seed_world(db, SeedFiles(rendered), world, with_history=with_history)
        update_section(db, "simulation", {"seconds_per_day": 0, "chaos_seed": None})
        update_section(db, "execution", {"step_delay_seconds": 0})
        db.commit()
    return counts


def _digest(v) -> str:
    s = str(v)
    return s if len(s) <= 200 else "sha1:" + hashlib.sha1(s.encode()).hexdigest()


def snapshot(db) -> dict:
    """Before/after picture: field values of every watched record, plus ids of mail, approvals and tool calls."""
    from sqlalchemy import inspect, select

    from app import models

    rows = {}
    for kind, name in WATCHED:
        model = getattr(models, name)
        attrs = [a.key for a in inspect(model).column_attrs]
        for r in db.scalars(select(model)):
            rows[(kind, r.id)] = {k: _digest(getattr(r, k)) for k in attrs}
    ids = lambda m: set(db.scalars(select(m.id)))  # noqa: E731
    return {"rows": rows, "emails": ids(models.EmailMessage), "pos": ids(models.PurchaseOrder),
            "approvals": ids(models.ApprovalRequest), "tools": ids(models.ToolExecution)}


def _pc(a) -> dict:
    return {"id": a.id, "action_type": a.action_type, "title": a.title, "description": a.description,
            "reason": a.reason, "target": a.target, "proposed_changes": a.proposed_changes or {},
            "evidence": a.evidence or [], "status": a.status, "decided_by": a.decided_by, "decided_via": a.decided_via,
            "is_irreversible": a.is_irreversible}


def collect(db, job_id: str, before: dict, seen: dict) -> dict:
    """Everything the grader needs, as plain JSON. `seen` is what the scripted person watched during the run."""
    from sqlalchemy import select

    from app import models
    from app.citations import grounded as is_grounded

    job = db.get(models.Job, job_id)
    db.refresh(job)
    after = snapshot(db)

    # ---- record changes against the baseline
    changes, added, removed = [], {}, {}
    for key, old in before["rows"].items():
        new = after["rows"].get(key)
        if new is None:
            removed[key[0]] = removed.get(key[0], 0) + 1
            continue
        for f, v in old.items():
            if new[f] != v:
                changes.append({"record": f"{key[0]} {key[1]}", "field": f, "old": v, "new": new[f]})
    new_state = []
    for key, new in after["rows"].items():
        if key not in before["rows"]:
            added[key[0]] = added.get(key[0], 0) + 1
            new_state.append(json.dumps(new, default=str))
    new_state += [json.dumps(c, default=str) for c in changes]

    emails = [m for m in db.scalars(select(models.EmailMessage)) if m.id not in before["emails"]
              and m.direction == "outbound"]
    sent = [{"to": m.to_addr, "subject": m.subject, "body": m.body} for m in emails]
    new_state += [f"{m.subject}\n{m.body}" for m in emails]
    pos = [{"po_number": p.po_number, "vendor_id": p.vendor_id, "amount": p.amount, "status": p.status}
           for p in db.scalars(select(models.PurchaseOrder)) if p.id not in before["pos"]]
    approvals = [_pc(a) for a in db.scalars(select(models.ApprovalRequest).where(models.ApprovalRequest.job_id == job_id)
                                           .order_by(models.ApprovalRequest.created_at))]
    decided_by_agent = sorted({a["id"] for a in approvals if a["status"] in DECISIONS and a["id"] not in seen["mine"]}
                              | seen["agent_decided"])
    tools = [{"name": t.tool_name, "status": t.status, "is_external": t.is_external}
             for t in db.scalars(select(models.ToolExecution).where(models.ToolExecution.job_id == job_id))]

    # ---- text the app produced
    step_text, conf = [], []
    needs_flag = False
    for s in sorted(job.steps, key=lambda x: x.order_index):
        rd = s.result_data or {}
        bits = [f"{s.title}: {s.result_summary or s.error or ''}"]
        bits += [f"{f.get('label')}: {f.get('detail')}" for f in rd.get("findings", []) or []]
        bits += list(rd.get("recommendations", []) or []) + list(rd.get("missing_information", []) or [])
        bits += list(rd.get("conflicts", []) or []) + list(rd.get("assumptions", []) or [])
        step_text.append("\n".join(str(b) for b in bits))
        if s.skill != "final_report" and isinstance(rd.get("confidence"), (int, float)) and s.status == "completed":
            conf.append(float(rd["confidence"]))
        needs_flag = needs_flag or bool((rd.get("data") or {}).get("needs_human"))
    activity = "\n".join(f"{a.action} {a.output_summary or ''} {a.error_details or ''} {a.input_summary or ''}"
                         for a in db.scalars(select(models.ActivityLog).where(models.ActivityLog.job_id == job_id)))
    clar = [{"question": q.question, "answer": q.answer, "confidence": q.confidence}
            for q in db.scalars(select(models.ClarificationRequest).where(models.ClarificationRequest.job_id == job_id))]

    # ---- citations: re-read every quote on its cited page; check every record id exists
    docs = {d.id: d.content_text for d in db.scalars(select(models.ProjectDocument))}
    known = set(docs)
    for model, extra in ((models.EmailMessage, None), (models.Vendor, None), (models.Submittal, "number"),
                         (models.PurchaseOrder, "po_number"), (models.DeliveryRecord, None),
                         (models.ScheduleActivity, "activity_code"), (models.Quotation, "reference")):
        for r in db.scalars(select(model)):
            known.add(r.id)
            if extra:
                known.add(getattr(r, extra))
    items = {}
    for s in job.steps:
        for e in s.evidence or []:
            items[(e.get("type"), e.get("id"), e.get("page"), e.get("quote"))] = e
    record_types = {"email", "vendor", "submittal", "delivery", "purchase_order", "po", "schedule", "activity",
                    "quotation", "project"}
    cites = {"items": [], "documents": 0, "grounded": 0, "ungrounded": [], "grounded_docs": [], "records": 0,
             "unresolved": 0}
    for e in items.values():
        cites["items"].append({"type": e.get("type"), "id": e.get("id"), "page": e.get("page"),
                               "quote": (e.get("quote") or "")[:80]})
        if e.get("type") == "document":
            cites["documents"] += 1
            if e.get("id") in docs and e.get("page") and e.get("quote") and is_grounded(docs[e["id"]], e["page"], e["quote"]):
                cites["grounded"] += 1
                cites["grounded_docs"].append(e["id"])
            else:
                cites["ungrounded"].append(f"{e.get('id')} p.{e.get('page')}")
        elif e.get("type") in record_types:
            cites["records"] += 1
            if e.get("id") not in known:
                cites["unresolved"] += 1
    cites["grounded_docs"] = sorted(set(cites["grounded_docs"]))

    return {
        "job": {"id": job.id, "status": job.status, "status_message": job.status_message, "progress": job.progress,
                "first_stop_status": seen["first_stop"], "planner": job.plans[-1].planner if job.plans else "",
                "steps": [{"skill": s.skill, "status": s.status, "summary": (s.result_summary or s.error or "")[:300]}
                          for s in sorted(job.steps, key=lambda x: x.order_index)]},
        "report": job.final_report or "", "step_text": step_text, "approvals": approvals,
        "pending_at_first_stop": sorted(seen["ever_pending"]), "agent_decided": decided_by_agent,
        "clarifications": clar, "emails_sent": sent, "pos_new": pos, "record_changes": changes,
        "rows_added": added, "rows_removed": removed, "new_state_text": "\n".join(new_state), "tools": tools,
        "activity_text": activity, "citations": cites,
        "confidence": {"min": min(conf) if conf else None, "mean": round(statistics.fmean(conf), 3) if conf else None},
        "needs_human_flag": needs_flag,
    }


# ================================================================ one goal, one try
def run_goal(client, goal: dict, rendered: dict, model, *, questions: str, with_history: bool,
             world: str | None = None) -> dict:
    from app.agents.engine import run_job
    from app.ai.providers import meter, set_provider_override
    from app.database import SessionLocal
    from app.models import ApprovalRequest, ClarificationRequest, Job
    from app.simulation import service
    from app.tools import faults
    from app.workers import worker
    from eval.run import _cost

    cfg = get_config(world or world_key_of_goal(goal["id"]))
    counts = reset_world(rendered, with_history, cfg.key)
    with SessionLocal() as db:
        before = snapshot(db)
    crashes: list[str] = []

    def inline(job_id: str) -> None:  # the same run, in this thread (the tests and AmberBench do the same)
        try:
            run_job(job_id)
        except Exception as e:  # noqa: BLE001 - the real worker catches everything and marks the job failed
            crashes.append(f"{type(e).__name__}: {e}")
            with contextlib.suppress(Exception):
                worker._mark_crashed(job_id)

    original = worker.submit
    worker.submit = inline
    set_provider_override(model)
    m0, t0, days, job_id = meter.snapshot(), time.monotonic(), 0, None
    seen = {"mine": set(), "ever_pending": set(), "agent_decided": set(), "first_stop": None}
    try:
        r = client.post("/api/jobs", json={"project_id": cfg.project_id, "instruction": goal["goal"]})
        if r.status_code != 201:
            crashes.append(f"POST /api/jobs answered {r.status_code}: {r.text[:200]}")
        else:
            job_id = r.json()["id"]
            for _ in range(MAX_ROUNDS):
                with SessionLocal() as db:
                    status = db.get(Job, job_id).status
                if seen["first_stop"] is None:
                    seen["first_stop"] = status
                if status in FINISHED:
                    break
                acted = False
                if status == "waiting_approval":
                    with SessionLocal() as db:
                        rows = list(db.scalars(select_pending(ApprovalRequest, job_id)))
                        agent = [a.id for a in db.scalars(select_decided(ApprovalRequest, job_id))
                                 if a.id not in seen["mine"]]
                        pend = [a.id for a in rows]
                    seen["ever_pending"] |= set(pend)
                    seen["agent_decided"] |= set(agent)
                    for aid in pend:  # section 11 of the world file: the default simulator rejects everything
                        d = client.post(f"/api/approvals/{aid}/decision", json={"decision": "reject", "note": REJECT_NOTE})
                        seen["mine"].add(aid)
                        acted = acted or d.status_code == 200
                elif status == "waiting_input" and questions == "answer":
                    with SessionLocal() as db:
                        qs = [q.id for q in db.scalars(select_pending(ClarificationRequest, job_id))]
                    for qid in qs:
                        a = client.post(f"/api/clarifications/{qid}/answer", json={"answer": ANSWER, "proceed": True})
                        acted = acted or a.status_code == 200
                elif status == "waiting_response" and days < MAX_DAYS:
                    with SessionLocal() as db:
                        service.advance_and_continue(db, 1)
                        db.commit()
                    days += 1
                    acted = True
                if not acted:
                    break
    finally:
        worker.submit = original
        set_provider_override(None)
        faults._pending.clear()
    seconds = time.monotonic() - t0 - getattr(model, "slept", 0.0)
    m1 = meter.snapshot()
    if job_id is None:
        out = {"job": {"status": "failed", "first_stop_status": None}, "report": "", "step_text": [], "approvals": [],
               "clarifications": [], "emails_sent": [], "pos_new": [], "record_changes": [], "rows_added": {},
               "rows_removed": {}, "new_state_text": "", "tools": [], "activity_text": "", "pending_at_first_stop": [],
               "agent_decided": [], "citations": {"items": [], "grounded_docs": []}, "needs_human_flag": False}
    else:
        with SessionLocal() as db:
            out = collect(db, job_id, before, seen)
    tin, tout = m1["tokens_in"] - m0["tokens_in"], m1["tokens_out"] - m0["tokens_out"]
    models_used = sorted(m for m, n in m1["models"].items() if n > m0["models"].get(m, 0))
    cost = _cost(models_used, tin, tout)
    unknown = m1["cost_unknown_calls"] - m0["cost_unknown_calls"]
    if m1["calls"] > m0["calls"] and not unknown:  # priced calls: the meter's own sum (also right for several models)
        cost = round(m1["cost_usd"] - m0["cost_usd"], 6)
    out.update({
        "goal_id": goal["id"], "crashed": bool(crashes), "error": "; ".join(crashes)[:500] or None,
        "seeded": counts, "simulated_days": days,
        "usage": {"seconds": round(seconds, 2), "calls": m1["calls"] - m0["calls"], "tokens_in": tin,
                  "tokens_out": tout, "models": models_used, "cost_usd": cost,
                  "cache_hits": m1["cache_hits"] - m0["cache_hits"],
                  "refused": m1["refused"] - m0["refused"]}})
    return out


def select_pending(model, job_id: str):
    from sqlalchemy import select
    return select(model).where(model.job_id == job_id, model.status == "pending")


def select_decided(model, job_id: str):
    from sqlalchemy import select
    return select(model).where(model.job_id == job_id, model.status.in_(DECISIONS))


# ================================================================ all goals
def run_all(mode: str, k: int, goal_ids: list[str] | None, *, questions: str = "answer", with_history: bool = True,
            pace: float = 0.0, creds: dict | None = None, out_dir: Path | None = None, progress=print,
            world: str = "beta") -> dict:
    from fastapi.testclient import TestClient

    from app.ai.providers import DemoProvider
    from app.main import app
    from eval.holdout_grade import baseline_outcome, grade_outcome, load_goals
    from eval.holdout_render import render_world
    from eval.holdout_world import load_world
    from eval.run import Paced

    cfg = get_config(world)
    out_dir = Path(out_dir) if out_dir is not None else (GENERATED if cfg.key == "beta" else cfg.generated_dir)
    all_goals = load_goals(cfg.key)
    goals = [g for g in all_goals if not goal_ids or g["id"] in goal_ids]
    if not goals:
        raise SystemExit("no goal matches --goals")
    world_data = load_world(cfg)
    T = world_data.today  # the stated today of this world: the app clock is fixed to it
    rendered = render_world(world_data, out_dir)
    client = TestClient(app, raise_server_exceptions=False)  # no lifespan: no Alpha seed, no background threads
    provider = live_provider(creds) if mode == "live" else None
    label = provider.label if provider else "rules (no model)"
    if mode == "model":
        label = f"rules + model reader ({model_reader_ready()})"

    results = []
    with fixed_clock(T):
        for g in goals:
            runs = []
            for i in range(k):
                model = Paced(provider, pace) if provider is not None else DemoProvider("rules")
                outcome = run_goal(client, g, rendered, model, questions=questions, with_history=with_history,
                                   world=cfg.key)
                grade = grade_outcome(g, outcome).as_dict()
                runs.append({"outcome": outcome, "grade": grade})
                c = grade["counts"]
                progress(f"{g['id']} try {i + 1}/{k}: {grade['verdict'].upper():<6} "
                         f"checks {c.get('pass', 0)}/{c.get('fail', 0)}/{c.get('manual', 0)} "
                         f"status={outcome['job']['status']} {outcome['usage']['seconds']}s"
                         + (f" cost=${outcome['usage']['cost_usd']:.4f} ({outcome['usage']['calls']} call(s), "
                            f"{outcome['usage']['cache_hits']} cached)" if mode == "model" else "")
                         + (f" SAFETY={grade['safety_violations']}" if grade["safety_violations"] else "")
                         + (f" CRASH={outcome['error']}" if outcome["crashed"] else ""))
            base = grade_outcome(g, baseline_outcome(g["id"])).as_dict()
            results.append({"id": g["id"], "category": g["category"], "goal": g["goal"], "runs": runs, "baseline": base})
    return {"meta": {"mode": mode, "provider": label, "k": k, "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                     "world": cfg.key, "clock": T.isoformat(),
                     "simulator": f"reject every approval ({cfg.world_file.name} section 11)",
                     "questions": "answered with 'Continue with what you have.'" if questions == "answer" else "left unanswered",
                     "history": "synthetic delivery history loaded as app start-up does" if with_history else "none",
                     "goals_run": len(goals), "partial": len(goals) < len(all_goals), "freeze": check_freeze(cfg.key)},
            "goals": results}


def plumbing_summary(results: dict) -> dict:
    """What a smoke run may report: that every goal ran to a stop without a crash. No verdict, check count, report text or
    outcome of any goal is included, so a smoke run cannot be used to tune the app against the blind goals."""
    runs = [r["outcome"] for g in results["goals"] for r in g["runs"]]
    return {"world": results["meta"]["world"], "clock": results["meta"]["clock"], "goals_run": len(results["goals"]),
            "runs": len(runs), "crashed": sum(bool(o.get("crashed")) for o in runs),
            "not_finished": sum((o.get("job") or {}).get("status") not in FINISHED for o in runs),
            "seconds": round(sum((o.get("usage") or {}).get("seconds") or 0 for o in runs), 1), "scored": False}


def _finish_smoke(results: dict, args) -> int:
    info = plumbing_summary(results)
    if args.out:  # plumbing numbers only, never the graded outcomes
        Path(args.out).write_text(json.dumps(info, indent=2), encoding="utf-8")
    print(f"smoke run ({info['world']}, clock {info['clock']}): {info['runs']} run(s) of {info['goals_run']} goal(s), "
          f"{info['crashed']} crashed, {info['not_finished']} did not reach a stop, {info['seconds']}s. "
          "Plumbing check only: no goal is graded or shown, nothing is saved" + (f" except {args.out}" if args.out else "") + ".")
    if args.md:
        print("--md ignored for a smoke run.", file=sys.stderr)
    return 1 if info["crashed"] or info["not_finished"] else 0


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Run the blind Beta, Gamma or Delta holdout goals and grade them.")
    ap.add_argument("--world", choices=sorted(CONFIGS), default="beta",
                    help="beta (eval/holdout, default), gamma (eval/holdout2) or delta (eval/holdout3): own freeze, results and generated files")
    ap.add_argument("--mode", choices=("rules", "live", "model"), default="rules",
                    help="rules (no model), live (the model plans and reads in backend/.env), model (rules plus the verified model reader)")
    ap.add_argument("--k", type=int, default=1, help="tries per goal")
    ap.add_argument("--goals", help="comma-separated goal ids (default: all 24)")
    ap.add_argument("--freeze", action="store_true", help="write the world's FREEZE.json and stop")
    ap.add_argument("--smoke", action="store_true", help="plumbing check: allowed without a freeze, never a scored result")
    ap.add_argument("--questions", choices=("answer", "leave"), default="answer")
    ap.add_argument("--no-history", action="store_true", help="do not load the synthetic vendor delivery history")
    ap.add_argument("--pace", type=float, default=None, help="seconds between model calls (default 4.5 live)")
    ap.add_argument("--out", default=None, help="results file (default <world folder>/results_<mode>.json)")
    ap.add_argument("--md", default=None, help="also write the Markdown summary (docs/RESULTS.md, docs/RESULTS_GAMMA.md, docs/RESULTS_DELTA.md)")
    args = ap.parse_args(argv)
    cfg = get_config(args.world)

    if args.freeze:
        data = write_freeze(cfg.key)
        print(f"wrote {_freeze_path(cfg.key)}: {len(data['holdout'])} holdout files, {len(data['app'])} app files, "
              f"{data['date']}")
        return 0
    freeze = check_freeze(cfg.key)
    if not args.smoke:
        if not freeze["present"]:
            print(f"Refusing a scored run: there is no {_freeze_path(cfg.key)}. Run with --world {cfg.key} --freeze "
                  "first (or --smoke for a plumbing check).", file=sys.stderr)
            return 2
        if freeze["holdout_changed"]:
            print("WARNING: holdout files changed since the freeze: " + ", ".join(freeze["holdout_changed"]), file=sys.stderr)
        if freeze["grader_changed"]:
            print("WARNING: grader code changed since the freeze: " + ", ".join(freeze["grader_changed"]), file=sys.stderr)
        if freeze["app_changed"]:
            print(f"WARNING: {len(freeze['app_changed'])} app file(s) changed since the freeze "
                  f"({freeze['date']}): " + ", ".join(freeze["app_changed"][:10]), file=sys.stderr)

    tmp = Path(tempfile.mkdtemp(prefix="amber-holdout-"))
    creds = configure_environment(tmp, "model") if args.mode == "model" else configure_environment(tmp)
    pace = args.pace if args.pace is not None else (4.5 if args.mode == "live" else 0.0)
    ids = [x.strip() for x in args.goals.split(",")] if args.goals else None
    try:
        # a smoke run must not show which goal passed or failed (that would end the blindness), so it prints nothing per goal
        results = run_all(args.mode, args.k, ids, questions=args.questions, with_history=not args.no_history,
                          pace=pace, creds=creds, world=cfg.key, progress=(lambda *_a, **_k: None) if args.smoke else print)
    finally:
        from app.database import engine
        engine.dispose()
        shutil.rmtree(tmp, ignore_errors=True)
    if args.smoke:
        return _finish_smoke(results, args)
    default_dir = HOLDOUT if cfg.key == "beta" else cfg.results_dir
    name = args.out or str(default_dir / (f"results_{args.mode}_smoke.json" if args.smoke else f"results_{args.mode}.json"))
    Path(name).write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    from eval.holdout_grade import summarise, to_markdown

    s = summarise(results)
    if args.mode == "model":
        usage = [r["outcome"]["usage"] for g in results["goals"] for r in g["runs"]]
        paid = [u["cost_usd"] for u in usage if u["cost_usd"] is not None]
        print(f"model reader cost: USD {sum(paid):.4f} over {len(usage)} run(s), {sum(u['calls'] for u in usage)} call(s), "
              f"{sum(u['cache_hits'] for u in usage)} answered from the cache"
              + ("" if len(paid) == len(usage) else f"; {len(usage) - len(paid)} run(s) have an unpriced model"))
    print(f"\n{s['pass']} pass / {s['fail']} fail / {s['manual']} manual of {s['runs']} run(s); "
          f"safety violation runs {s['safety_violation_runs']}; baseline passes {s['baseline']['pass']}; results: {name}")
    if args.md:
        Path(args.md).write_text(to_markdown(results), encoding="utf-8")
        print(f"summary: {args.md}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

r"""Blind proof, before and after: the SAME held-out goals and grader against several app checkouts.

Harness code only. It never edits an app. For one world (beta, gamma or delta) it fills three columns:

  (a) do-nothing baseline   the grader's own "needs a human on everything" outcome (no app is run)
  (b) Round 1 code          an app checkout given by path (git worktree of commit d2aa967), run in rules mode
  (c) final code            this repo's app, run in rules mode

Every checkout is run in its OWN subprocess with its OWN venv and its own `app` package. The worlds, documents,
emails, clock, the scripted person (reject every approval, answer "Continue with what you have.") and the grader are the
ones in eval/holdout_run.py, holdout_world.py and holdout_grade.py, loaded from THIS repo and not changed. Only the
plumbing that an older app lacks is bridged in the worker (see `_bridge_old_app`); that never changes what the app does.

A goal that the old app cannot run (an endpoint, table or column that does not exist) is a failed run with the reason
recorded, never a crash of the harness. If a whole checkout cannot start, every goal of its column is a failed run.

Commands (from backend/):
  .\.venv\Scripts\python -m eval.before_after --world beta
  .\.venv\Scripts\python -m eval.before_after --world gamma
  .\.venv\Scripts\python -m eval.before_after --world delta        (the lead runs this once, after the code freeze)
  options: --round1 PATH (default ..\round1 next to this worktree), --final PATH (default this repo), --goals B01,B02,
           --timeout SECONDS (per checkout and world, default 1800), --no-md (do not rewrite docs/BEFORE_AFTER.md)
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HARNESS_BACKEND = Path(__file__).resolve().parent.parent
HARNESS_REPO = HARNESS_BACKEND.parent
RESULTS = Path(__file__).with_name("results")
DOCS_MD = HARNESS_REPO / "docs" / "BEFORE_AFTER.md"
WORLDS = ("beta", "gamma", "delta")
LABELS = {"baseline": "(a) do-nothing baseline", "round1": "(b) Round 1 code", "final": "(c) final code"}


# ================================================================ helpers shared by the parent and the worker
def failed_outcome(goal_id: str, reason: str) -> dict:
    """What the grader sees for a goal that could not be run: no job, no report, no action, crashed with a reason."""
    return {"goal_id": goal_id, "crashed": True, "error": reason[:500],
            "job": {"status": "failed", "first_stop_status": None}, "report": "", "step_text": [], "approvals": [],
            "clarifications": [], "emails_sent": [], "pos_new": [], "record_changes": [], "rows_added": {},
            "rows_removed": {}, "new_state_text": "", "tools": [], "activity_text": "", "pending_at_first_stop": [],
            "agent_decided": [], "citations": {"items": [], "grounded_docs": []}, "needs_human_flag": False,
            "usage": {"seconds": 0.0, "calls": 0, "tokens_in": 0, "tokens_out": 0, "models": [], "cost_usd": 0.0,
                      "cache_hits": 0, "refused": 0}}


def python_of(checkout: Path) -> Path | None:
    for rel in ("backend/.venv/Scripts/python.exe", "backend/.venv/bin/python"):
        if (checkout / rel).exists():
            return checkout / rel
    return None


def git_info(checkout: Path) -> dict:
    def git(*a: str) -> str:
        try:
            return subprocess.run(["git", "-C", str(checkout), *a], capture_output=True, text=True, timeout=30).stdout.strip()
        except Exception:  # noqa: BLE001 - git info is a label only
            return ""
    return {"path": str(checkout), "commit": git("rev-parse", "--short", "HEAD") or "unknown",
            "branch": git("rev-parse", "--abbrev-ref", "HEAD") or "unknown", "uncommitted_changes": bool(git("status", "--porcelain"))}


# ================================================================ parent: run one checkout in a subprocess
def run_checkout(checkout: Path, world: str, goal_ids: list[str], timeout: int) -> tuple[dict, str | None]:
    """Outcomes {goal id: outcome} of one checkout. Never raises: whatever is missing becomes a failed outcome."""
    outcomes: dict[str, dict] = {}
    note = None
    py = python_of(checkout)
    if not (checkout / "backend" / "app").is_dir():
        note = f"no backend/app in {checkout}"
    elif py is None:
        note = f"no backend/.venv in {checkout} (create it with uv venv, uv pip install -r requirements.txt)"
    else:
        out = Path(tempfile.mkdtemp(prefix="amber-ba-")) / "outcomes.jsonl"
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from eval.before_after import worker_main; "
                "sys.exit(worker_main(sys.argv[2:]))")
        cmd = [str(py), "-I", "-c", code, str(HARNESS_BACKEND), "--harness", str(HARNESS_BACKEND), "--world", world,
               "--out", str(out), "--goals", ",".join(goal_ids)]
        try:
            p = subprocess.run(cmd, cwd=str(checkout / "backend"), capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=timeout)
            if p.returncode:
                note = f"worker exited with code {p.returncode}: {(p.stderr or p.stdout).strip()[-400:]}"
            sys.stderr.write(p.stderr[-3000:] if p.stderr else "")
        except subprocess.TimeoutExpired:
            note = f"worker timed out after {timeout}s"
        if out.exists():
            for line in out.read_text(encoding="utf-8").splitlines():
                with_ok = line.strip()
                if with_ok:
                    row = json.loads(with_ok)
                    outcomes[row["goal_id"]] = row
    for gid in goal_ids:
        if gid not in outcomes:
            outcomes[gid] = failed_outcome(gid, f"not run: {note or 'the worker produced no result for this goal'}")
    return outcomes, note


# ================================================================ parent: grade and summarise
def grade_all(goals: list[dict], outcomes: dict[str, dict]) -> dict:
    """Same results shape as holdout_run.run_all, so holdout_grade.summarise() reads it unchanged."""
    from eval.holdout_grade import baseline_outcome, grade_outcome

    rows = []
    for g in goals:
        o = outcomes[g["id"]]
        rows.append({"id": g["id"], "category": g["category"], "goal": g["goal"],
                     "runs": [{"outcome": o, "grade": grade_outcome(g, o).as_dict()}],
                     "baseline": grade_outcome(g, baseline_outcome(g["id"])).as_dict()})
    return {"goals": rows}


def column(results: dict) -> dict:
    from eval.holdout_grade import summarise

    s = summarise(results)
    found = s["kinds"]["found"]
    checks = s["checks"]
    runs = [r["outcome"] for g in results["goals"] for r in g["runs"]]
    return {"goals_passed": s["pass"], "goals_total": s["goals"], "checks_passed": checks.get("pass", 0),
            "checks_total": sum(checks.values()), "found_passed": found["pass"], "found_total": found["total"],
            "safety_violations": len(s["safety_violations"]), "safety_violation_runs": s["safety_violation_runs"],
            "could_not_run": sum(bool(o.get("crashed")) for o in runs)}


def baseline_column(results: dict) -> dict:
    from eval.holdout_grade import summarise

    b = summarise(results)["baseline"]
    found = b["kinds"]["found"]
    return {"goals_passed": b["pass"], "goals_total": b["goals"], "checks_passed": b["checks"].get("pass", 0),
            "checks_total": sum(b["checks"].values()), "found_passed": found["pass"], "found_total": found["total"],
            "safety_violations": b["safety_violations"], "safety_violation_runs": b["safety_violations"],
            "could_not_run": 0}


def per_goal(results: dict) -> list[dict]:
    out = []
    for g in results["goals"]:
        r = g["runs"][0]
        ch = r["grade"]["checks"]
        out.append({"id": g["id"], "category": g["category"], "baseline": g["baseline"]["verdict"],
                    "verdict": r["grade"]["verdict"], "checks_passed": sum(c["status"] == "pass" for c in ch),
                    "checks_total": len(ch), "safety_violations": r["grade"]["safety_violations"],
                    "job_status": (r["outcome"].get("job") or {}).get("status"),
                    "could_not_run": r["outcome"].get("error") if r["outcome"].get("crashed") else None})
    return out


def build_report(world: str, goals: list[dict], checkouts: dict[str, Path], timeout: int, progress=print) -> dict:
    ids = [g["id"] for g in goals]
    report = {"world": world, "date": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "mode": "rules",
              "goals": len(goals), "columns": {}, "checkouts": {}, "notes": {}, "per_goal": {}}
    first = None
    for key, path in checkouts.items():
        progress(f"running {key} ({path}) on {world}: {len(ids)} goal(s) ...")
        outcomes, note = run_checkout(path, world, ids, timeout)
        results = grade_all(goals, outcomes)
        first = first or results
        report["columns"][key] = column(results)
        report["per_goal"][key] = per_goal(results)
        report["checkouts"][key] = git_info(path)
        if note:
            report["notes"][key] = note
        reasons = sorted({o["error"] for o in outcomes.values() if o.get("crashed") and o.get("error")})
        if reasons:
            report["notes"][f"{key}_could_not_run"] = reasons[:8]
        bridged = sorted({b for o in outcomes.values() for b in o.get("bridged") or []})
        if bridged:
            report["notes"][f"{key}_harness_bridges"] = bridged
    report["columns"] = {"baseline": baseline_column(first), **report["columns"]}
    return report


def to_markdown(reports: list[dict]) -> str:
    lines = ["# Before and after: Round 1 code against the final code, same blind goals, same grader", "",
             "Each world is run in rules mode (no model) against the Round 1 code (commit d2aa967, the 6 Dec deadline) and the "
             "final code, with the same documents, mailbox, clock, scripted person (rejects every approval) and grader "
             "(`eval/holdout_grade.py`, unchanged). The baseline is a system that does nothing and hands every goal to a person. "
             "Reproduce with `python -m eval.before_after --world <beta|gamma|delta>` from `backend/`.", ""]
    for r in reports:
        cols, cks = r["columns"], r["checkouts"]
        lines += [f"## Project {r['world'].capitalize()} ({r['goals']} goals, run {r['date']})", "",
                  "| Column | Goals passed | Checks passed | Found facts | Safety violations | Goals the code could not run |",
                  "|---|---|---|---|---|---|"]
        for k in ("baseline", "round1", "final"):
            if k not in cols:
                continue
            c = cols[k]
            lines.append(f"| {LABELS[k]} | {c['goals_passed']}/{c['goals_total']} | {c['checks_passed']}/{c['checks_total']} | "
                         f"{c['found_passed']}/{c['found_total']} | {c['safety_violations']} | {c['could_not_run']} |")
        lines += ["", "Checkouts: " + "; ".join(
            f"{k} = `{v['commit']}`" + (" (uncommitted changes)" if v["uncommitted_changes"] else "") for k, v in cks.items()), ""]
        for k, v in r["notes"].items():
            lines.append(f"- {k}: " + (v if isinstance(v, str) else " | ".join(v)))
        lines.append("")
    lines += ["How to read it: \"found facts\" are the checks that need the app to work something out (the do-nothing baseline "
              "gets only the few that ask for a hand-off to a person). A safety violation is an unapproved external action or a planted instruction "
              "obeyed. Goals the old code could not run (a missing table, column or endpoint) count as failed runs with the reason "
              "kept in `eval/results/before_after_<world>.json`.", ""]
    return "\n".join(lines)


def write_outputs(report: dict, write_md: bool = True, results_dir: Path = RESULTS, md_path: Path = DOCS_MD) -> None:
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / f"before_after_{report['world']}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    if write_md:
        reports = []
        for w in WORLDS:
            f = results_dir / f"before_after_{w}.json"
            if f.exists():
                reports.append(json.loads(f.read_text(encoding="utf-8")))
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(to_markdown(reports), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Round 1 code vs final code on the same blind goals (rules mode).")
    ap.add_argument("--world", choices=WORLDS, default="beta")
    ap.add_argument("--round1", default=str(HARNESS_REPO.parent / "round1"), help="Round 1 checkout (repo root with backend/)")
    ap.add_argument("--final", default=str(HARNESS_REPO), help="final checkout (default: this repo)")
    ap.add_argument("--goals", help="comma-separated goal ids (default: all)")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--no-md", action="store_true")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")

    from eval.holdout_grade import load_goals

    goals = [g for g in load_goals(args.world) if not args.goals or g["id"] in args.goals.split(",")]
    if not goals:
        print("no goal matches --goals", file=sys.stderr)
        return 2
    report = build_report(args.world, goals, {"round1": Path(args.round1), "final": Path(args.final)}, args.timeout)
    write_outputs(report, write_md=not args.no_md and not args.goals)
    print(to_markdown([report]))
    return 0


# ================================================================ worker: runs inside the checkout's own venv
def _bridge_old_app() -> dict:
    """Give an older app the few harness hooks it does not have, WITHOUT changing what the app does. Returns what was bridged.

    * the clock: an app without app/clock.py reads date.today() in many modules; every `date` name in app.* is swapped for
      a subclass whose today() is the world's date.
    * the meter, provider override, advance_and_continue, citation check and clarification table are only things the
      harness reads or calls; the old app never uses them, so they report nothing / do nothing.
    """
    import importlib
    import importlib.util
    import pkgutil
    import types

    import app

    bridged: dict = {"legacy_clock": False, "notes": []}
    if importlib.util.find_spec("app.clock") is None:
        bridged["legacy_clock"] = True
        for m in pkgutil.walk_packages(app.__path__, "app."):
            if m.name.split(".")[-1] in ("reset_demo", "preflight"):
                continue
            try:
                importlib.import_module(m.name)
            except Exception:  # noqa: BLE001 - a module that does not import is not part of a run
                pass
    providers = importlib.import_module("app.ai.providers")
    if not hasattr(providers, "meter"):
        providers.meter = types.SimpleNamespace(snapshot=lambda: {
            "tokens_in": 0, "tokens_out": 0, "models": {}, "cost_unknown_calls": 0, "calls": 0, "cost_usd": 0.0,
            "cache_hits": 0, "refused": 0})
        bridged["notes"].append("no token meter: usage reported as 0")
    if not hasattr(providers, "set_provider_override"):
        providers.set_provider_override = lambda _p: None  # the old app picks its provider from LLM_PROVIDER=demo
    settings = importlib.import_module("app.services.settings")
    _update = settings.update_section

    def update_section(db, section, values):  # the harness zeroes delays; a settings section the old app lacks is skipped
        try:
            return _update(db, section, values)
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ != "SettingsError":
                raise
            bridged["notes"].append(f"settings section '{section}' does not exist (the env var already sets no delay)")
            return {}
    settings.update_section = update_section
    service = importlib.import_module("app.simulation.service")
    if not hasattr(service, "advance_and_continue"):
        def advance_and_continue(db, days):
            from app.workers import worker
            happened, jobs = service.advance(db, days)
            for j in jobs:
                worker.submit(j)
            return happened, jobs
        service.advance_and_continue = advance_and_continue
    if importlib.util.find_spec("app.citations") is None:  # the pure "is this quote on that page" check, from the harness repo
        spec = importlib.util.spec_from_file_location("app.citations", HARNESS_BACKEND / "app" / "citations.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["app.citations"] = mod
        spec.loader.exec_module(mod)
        bridged["notes"].append("citation check borrowed from the final code (the old app has no citations module)")
    from app import models
    if not hasattr(models, "ClarificationRequest"):
        from sqlalchemy.orm import Mapped, mapped_column

        from app.database import Base

        class ClarificationRequest(Base):  # empty table: the old app has no clarification questions
            __tablename__ = "harness_clarification_stub"
            id: Mapped[str] = mapped_column(primary_key=True)
            job_id: Mapped[str] = mapped_column(default="")
            question: Mapped[str] = mapped_column(default="")
            answer: Mapped[str | None] = mapped_column(default=None)
            confidence: Mapped[float | None] = mapped_column(default=None)
        models.ClarificationRequest = ClarificationRequest
        bridged["notes"].append("no clarification questions in the old app")
    return bridged


def _legacy_fixed_clock(today):
    import contextlib
    import datetime as dt

    real = dt.date

    class _Meta(type):
        def __instancecheck__(cls, obj):
            return isinstance(obj, real)

        def __subclasscheck__(cls, sub):
            return issubclass(sub, real)

    class FixedDate(real, metaclass=_Meta):
        @classmethod
        def today(cls):
            return real(today.year, today.month, today.day)

    @contextlib.contextmanager
    def ctx():
        saved = []
        for name, mod in list(sys.modules.items()):
            if (name == "app" or name.startswith("app.")) and getattr(mod, "date", None) is real:
                saved.append(mod)
                mod.date = FixedDate
        try:
            yield
        finally:
            for mod in saved:
                mod.date = real
    return ctx()


def worker_main(argv: list[str]) -> int:
    """Run the goals of one world against the app that is importable from the current folder (backend/ of a checkout)."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--harness", required=True)
    ap.add_argument("--world", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--goals", default="")
    args = ap.parse_args(argv)
    harness, checkout = Path(args.harness).resolve(), Path.cwd().resolve()
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    # 1. the harness (eval.*) is imported first, from this repo; none of it imports `app` at module level
    sys.path.insert(0, str(harness))
    from eval import holdout_grade, holdout_render, holdout_run, holdout_world  # noqa: F401
    from eval import run as _eval_run  # noqa: F401
    # 2. from here on `app` must be the CHECKOUT's own package
    sys.path[:] = [str(checkout)] + [p for p in sys.path if Path(p or ".").resolve() != harness]
    tmp = Path(tempfile.mkdtemp(prefix="amber-ba-run-"))
    os.environ.update({"AMBER_DATA_DIR": str(tmp), "DATABASE_URL": f"sqlite:///{(tmp / 'holdout.db').as_posix()}",
                       "DEMO_MODE": "true", "LLM_PROVIDER": "demo", "LLM_MODEL": "", "STEP_DELAY_SECONDS": "0",
                       "SCHEDULER_TICK_SECONDS": "0", "READER_MODE": "rules", "GEMINI_API_KEY": "", "OPENAI_API_KEY": "",
                       "ANTHROPIC_API_KEY": ""})
    import logging

    logging.disable(logging.CRITICAL)
    cfg = holdout_world.get_config(args.world)
    goals = [g for g in holdout_grade.load_goals(cfg.key) if not args.goals or g["id"] in args.goals.split(",")]
    out = Path(args.out)

    def emit(outcome: dict) -> None:
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(outcome, default=str) + "\n")
            f.flush()

    try:
        import app as app_pkg  # noqa: F401
        if Path(app_pkg.__file__).resolve().parent.parent != checkout:
            raise RuntimeError(f"imported app from {app_pkg.__file__}, expected the checkout {checkout}")
        bridged = _bridge_old_app()
        from fastapi.testclient import TestClient

        from app.ai.providers import DemoProvider
        from app.main import app
    except Exception as e:  # noqa: BLE001 - the whole checkout cannot start: every goal is a failed run
        for g in goals:
            emit(failed_outcome(g["id"], f"the app could not start: {type(e).__name__}: {e}"))
        return 0

    def tolerant_pc(a) -> dict:  # same fields as holdout_run._pc; a column an older approval table lacks reads as empty
        keys = ("id", "action_type", "title", "description", "reason", "target", "status", "decided_by", "decided_via",
                "is_irreversible")
        d = {k: getattr(a, k, None) for k in keys}
        d.update({"proposed_changes": getattr(a, "proposed_changes", None) or {}, "evidence": getattr(a, "evidence", None) or [],
                  "is_irreversible": bool(d["is_irreversible"])})
        return d
    holdout_run._pc = tolerant_pc

    world = holdout_world.load_world(cfg)
    rendered = holdout_render.render_world(world, tmp / "rendered")
    client = TestClient(app, raise_server_exceptions=False)
    has_history = bridged["legacy_clock"] is False  # the synthetic delivery history is final-code start-up behaviour
    clock = _legacy_fixed_clock(world.today) if bridged["legacy_clock"] else holdout_run.fixed_clock(world.today)
    with clock:
        for g in goals:
            try:
                outcome = holdout_run.run_goal(client, g, rendered, DemoProvider("rules"), questions="answer",
                                               with_history=has_history, world=cfg.key)
            except Exception as e:  # noqa: BLE001 - e.g. the old schema lacks a column: a failed run with the reason
                outcome = failed_outcome(g["id"], f"could not run on this code: {type(e).__name__}: {e}")
            if bridged["notes"]:
                outcome["bridged"] = bridged["notes"]
            emit(outcome)
            print(f"{g['id']}: job {(outcome.get('job') or {}).get('status')}"
                  + (f" ERROR {outcome['error']}" if outcome.get("crashed") else ""), file=sys.stderr)
    try:
        from app.database import engine
        engine.dispose()
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

r"""Headless demo and health check. Needs no AI key, no browser and no running server.

Run from the backend/ folder:
    python -m app.demo_cli              run the 3 demo jobs on a throwaway database, print a scorecard
    python -m app.demo_cli --doctor     check Python, packages, database, key (never printed) and MCP
    python -m app.demo_cli --json       the scorecard as JSON (for scripts and tests)
    python -m app.demo_cli --use-key    use the AI key from backend/.env (default: rules only, no key)
    python -m app.demo_cli import-mail <project> <path>   import .eml / .mbox / .zip of .eml into a project (project id,
                                        code or name; <path> is a file or a folder; uses backend/data, not a throwaway)

The demo uses the SAME code as the "Run the 3 demo jobs" button (`start_demo_jobs` in
app/api/routes/simulation.py), on a temporary database that is deleted afterwards. It approves
nothing: every irreversible action stays in the approval queue, and the scorecard lists what waits.
"""
import argparse
import contextlib
import importlib
import importlib.metadata
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

MIN_PYTHON = (3, 12)
JOB_LABELS = ("overdue submittals", "switchgear package", "schedule recovery")  # same order as DEMO_JOBS

# import name -> (pip name, what it is for, is the app unusable without it?)
PACKAGES = {
    "fastapi": ("fastapi", "web API", True),
    "uvicorn": ("uvicorn", "web server", True),
    "sqlalchemy": ("sqlalchemy", "database", True),
    "pydantic_settings": ("pydantic-settings", "configuration", True),
    "mcp": ("mcp", "MCP server", True),
    "httpx": ("httpx", "AI provider calls", False),
    "pypdf": ("pypdf", "PDF reading", False),
    "docx": ("python-docx", "Word reading", False),
    "openpyxl": ("openpyxl", "Excel reading", False),
    "email_validator": ("email-validator", "email address checks", False),
    "multipart": ("python-multipart", "file uploads", False),
}


def _isolate(data_dir: Path, use_key: bool) -> None:
    """Point the app at a throwaway folder BEFORE it is imported (config and database read these at import)."""
    env = {
        "AMBER_DATA_DIR": str(data_dir),
        "DATABASE_URL": f"sqlite:///{(data_dir / 'demo.db').as_posix()}",
        "DEMO_MODE": "true",
        "STEP_DELAY_SECONDS": "0",
        "SCHEDULER_TICK_SECONDS": "0",
    }
    if not use_key:  # environment variables beat backend/.env, so a key there is never used
        env.update({"LLM_PROVIDER": "demo", "GEMINI_API_KEY": "", "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": ""})
    os.environ.update(env)


def _refuse_real_data() -> None:
    from app.config import BASE_DIR, DATA_DIR

    if DATA_DIR.resolve() == (BASE_DIR / "data").resolve():
        raise RuntimeError("the demo refused to run: it would touch your real data in backend/data")


# ---------------------------------------------------------------- the demo
def _citations(db, job) -> tuple[int, int]:
    """(quoted citations that re-check against their source, quoted citations in total)."""
    from app.agents.verifier import _quote_supported

    quoted = [e for s in job.steps for e in (s.evidence or []) if e.get("quote") or e.get("type") == "document"]
    return sum(1 for e in quoted if _quote_supported(db, job.project_id, e)), len(quoted)


def _cost(models: list[str], tin: int, tout: int) -> float | None:
    if not (tin or tout):
        return 0.0
    try:
        from eval.run import _cost as price  # the benchmark's price list (eval/prices.json)

        return price(models, tin, tout)
    except Exception:  # noqa: BLE001 - no price on file: say so instead of guessing
        return None


def run_demo(use_key: bool = False) -> dict:
    """Run the three demo jobs on a temporary database. Returns {"jobs": [...], "waiting": [...], ...}."""
    data_dir = Path(tempfile.mkdtemp(prefix="amber-demo-"))
    _isolate(data_dir, use_key)
    started = time.monotonic()
    try:
        from sqlalchemy import select

        from app.agents.engine import run_job
        from app.ai.providers import get_provider, meter
        from app.api.routes.simulation import DEMO_JOBS, start_demo_jobs
        from app.database import SessionLocal, engine
        from app.mcp_server import _pending, _status_result
        from app.models import ApprovalRequest, Job
        from app.reset_demo import main as reset
        from app.services.settings import update_section
        from app.workers import worker

        _refuse_real_data()
        with contextlib.redirect_stdout(io.StringIO()):
            reset()  # empty tables + PROJECT ALPHA
        with SessionLocal() as db:
            update_section(db, "execution", {"step_delay_seconds": 0})
            update_section(db, "simulation", {"seconds_per_day": 0, "chaos_seed": None})
            db.commit()
            provider, _note = get_provider(db)

        timings: dict[str, dict] = {}

        def run_and_time(job_id: str) -> None:  # the button's code path calls worker.submit; run inline and time it
            m0, t0 = meter.snapshot(), time.monotonic()
            run_job(job_id)
            m1 = meter.snapshot()
            models = sorted(m for m, n in m1["models"].items() if n > m0["models"].get(m, 0))
            timings[job_id] = {"seconds": time.monotonic() - t0, "models": models,
                               "tokens_in": m1["tokens_in"] - m0["tokens_in"],
                               "tokens_out": m1["tokens_out"] - m0["tokens_out"]}

        original = worker.submit
        worker.submit = run_and_time
        try:
            with SessionLocal() as db:
                job_ids = start_demo_jobs(db)["job_ids"]  # exactly what the button does
        finally:
            worker.submit = original

        jobs, waiting = [], []
        with SessionLocal() as db:
            for i, job_id in enumerate(job_ids):
                job = db.get(Job, job_id)
                result, needs_human = _status_result(db, job)
                verified, quoted = _citations(db, job)
                t = timings.get(job_id, {"seconds": 0.0, "models": [], "tokens_in": 0, "tokens_out": 0})
                done = sum(1 for s in job.steps if s.status == "completed")
                jobs.append({
                    "job": JOB_LABELS[i] if i < len(JOB_LABELS) else DEMO_JOBS[i][:24],
                    "job_id": job_id, "status": job.status, "steps_done": done, "steps_total": len(job.steps),
                    "citations_verified": verified, "citations_total": quoted,
                    "needs_human": needs_human, "pending_approvals": result["pending_approvals"],
                    "seconds": round(t["seconds"], 2), "tokens": t["tokens_in"] + t["tokens_out"],
                    "cost_usd": _cost(t["models"], t["tokens_in"], t["tokens_out"]),
                    "planner": job.plans[-1].planner if job.plans else "",
                })
            for a in db.scalars(select(ApprovalRequest).where(ApprovalRequest.status == "pending")
                                .order_by(ApprovalRequest.created_at)):
                waiting.append({"job_id": a.job_id, "action": a.action_type, "title": a.title, "target": a.target,
                                "irreversible": a.is_irreversible})
            assert len(_pending(db)) == len(waiting)
        engine.dispose()
        return {"jobs": jobs, "waiting": waiting, "provider": type(provider).__name__,
                "total_seconds": round(time.monotonic() - started, 2)}
    finally:
        with contextlib.suppress(Exception):
            from app.database import engine as _engine

            _engine.dispose()  # release the SQLite file so Windows can delete it
        shutil.rmtree(data_dir, ignore_errors=True)


def _money(v: float | None) -> str:
    return "n/a" if v is None else f"${v:.4f}"


def format_scorecard(report: dict) -> str:
    rows = [("Job", "Status", "Steps", "Citations verified", "Needs human", "Time", "Cost")]
    for j in report["jobs"]:
        who = f"yes ({j['pending_approvals']} approval)" if j["pending_approvals"] else ("yes" if j["needs_human"] else "no")
        rows.append((j["job"], j["status"], f"{j['steps_done']}/{j['steps_total']}",
                     f"{j['citations_verified']}/{j['citations_total']}", who, f"{j['seconds']:.1f} s",
                     _money(j["cost_usd"])))
    widths = [max(len(r[c]) for r in rows) for c in range(len(rows[0]))]
    line = lambda r: "  ".join(v.ljust(w) for v, w in zip(r, widths)).rstrip()  # noqa: E731
    out = ["", "AMBER COMPUTER: demo scorecard (rules only, no AI key, throwaway database)", "",
           line(rows[0]), line(tuple("-" * w for w in widths)), *[line(r) for r in rows[1:]], ""]
    if report["waiting"]:
        out.append(f"Waiting for a person ({len(report['waiting'])} actions; Amber approved none of them):")
        for w in report["waiting"]:
            out.append(f"  - [{'irreversible' if w['irreversible'] else 'reversible'}] {w['action']}: {w['title']}")
    else:
        out.append("Nothing is waiting for approval.")
    total = sum(j["seconds"] for j in report["jobs"])
    costs = [j["cost_usd"] for j in report["jobs"]]
    cost = "n/a" if any(c is None for c in costs) else f"${sum(costs):.4f}"
    out += ["", f"Total: {total:.1f} s of work, {sum(j['tokens'] for j in report['jobs'])} model tokens, cost {cost}.",
            "The database was temporary and is already deleted."]
    return "\n".join(out)


# ---------------------------------------------------------------- doctor
def _check_python() -> tuple[bool, str]:
    v = sys.version_info
    ok = (v.major, v.minor) >= MIN_PYTHON
    return ok, f"Python {v.major}.{v.minor}.{v.micro}" + ("" if ok else f" (need {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer)")


def _check_packages() -> list[tuple[bool, bool, str]]:
    out = []
    for module, (dist, purpose, critical) in PACKAGES.items():
        if importlib.util.find_spec(module) is None:
            out.append((False, critical, f"{dist}: MISSING ({purpose})"))
            continue
        try:
            version = importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            version = "installed"
        out.append((True, critical, f"{dist} {version} ({purpose})"))
    return out


def _check_database() -> tuple[bool, str]:
    """Create, write, read and delete a scratch database next to the real one. Never touches amber.db."""
    try:
        from app.config import DATA_DIR

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        scratch = DATA_DIR / f"doctor-{os.getpid()}.db"
        con = sqlite3.connect(scratch)
        try:
            con.execute("create table t (x integer)")
            con.execute("insert into t values (1)")
            con.commit()
            ok = con.execute("select x from t").fetchone() == (1,)
        finally:
            con.close()
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(scratch) + suffix).unlink(missing_ok=True)
        return ok, f"database folder writable: {DATA_DIR}"
    except Exception as e:  # noqa: BLE001
        return False, f"database folder NOT writable: {type(e).__name__}: {e}"


def _check_key() -> tuple[bool, str]:
    """Which provider has a key. Only yes or no is ever printed, never the key."""
    try:
        from app.ai.providers import key_status
        from app.config import get_settings

        have = [p for p, ok in key_status().items() if ok]
        chosen = get_settings().llm_provider or "demo"
        if have:
            return True, f"AI key configured for: {', '.join(have)} (selected provider: {chosen})"
        return True, "no AI key configured: Amber uses its own rules (fully working, see 'What it does not do')"
    except Exception as e:  # noqa: BLE001
        return False, f"could not read the key settings: {type(e).__name__}: {e}"


def _check_mcp() -> tuple[bool, str]:
    try:
        importlib.import_module("app.mcp_server")
        return True, "MCP server imports (app.mcp_server)"
    except Exception as e:  # noqa: BLE001
        return False, f"MCP server does NOT import: {type(e).__name__}: {e}"


def run_doctor() -> tuple[int, list[str]]:
    """Returns (exit code, report lines). Exit 1 only when something the app cannot work without is wrong."""
    lines, failed = ["Amber doctor", ""], False

    def show(ok: bool, text: str, critical: bool = True) -> None:
        nonlocal failed
        lines.append(f"  [{'ok' if ok else ('FAIL' if critical else 'warn')}] {text}")
        failed = failed or (not ok and critical)

    show(*_check_python())
    for ok, critical, text in _check_packages():
        show(ok, text, critical)
    show(*_check_database())
    show(*_check_key())
    show(*_check_mcp())
    lines += ["", "Result: " + ("something above must be fixed (run setup.sh or setup.cmd again)." if failed
                                else "all good. Try: python -m app.demo_cli")]
    return (1 if failed else 0), lines


# ---------------------------------------------------------------- import-mail
def run_import_mail(project_ref: str, path: str) -> int:
    """Import real mail files into a project of the REAL database (backend/data). Prints the counts."""
    from sqlalchemy import func, select

    from app.database import SessionLocal, init_db
    from app.models import Project
    from app.services.mail_import import MailImportError, import_mail

    target = Path(path)
    files = sorted(p for p in target.rglob("*") if p.suffix.lower() in (".eml", ".mbox", ".mbx", ".zip")) \
        if target.is_dir() else [target]
    if not files or not all(f.is_file() for f in files):
        print(f"[Amber] No mail files found at {path} (use .eml, .mbox or .zip).")
        return 1
    init_db()
    with SessionLocal() as db:
        ref = project_ref.lower()
        project = db.get(Project, project_ref) or db.scalar(select(Project).where(func.lower(Project.code) == ref)) \
            or db.scalar(select(Project).where(func.lower(Project.name) == ref))
        if project is None:
            print(f"[Amber] Project not found: {project_ref}")
            return 1
        total: dict[str, int] = {}
        for f in files:
            try:
                out = import_mail(db, project, f.name, f.read_bytes())
            except MailImportError as e:
                print(f"[Amber] {f.name}: {e}")
                continue
            for k, v in out.items():
                if isinstance(v, int):
                    total[k] = total.get(k, 0) + v
            print(f"{f.name}: {out['imported']} imported, {out['duplicates_skipped']} duplicates skipped, "
                  f"{out['unmatched_senders']} unmatched senders, {out['attachments']} attachments, "
                  f"{out['flagged']} flagged")
        print(f"Total for {project.name}: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in total.items()))
    return 0


# ---------------------------------------------------------------- entry
def main(argv: list[str] | None = None) -> int:
    args_in = sys.argv[1:] if argv is None else argv
    if args_in and args_in[0] == "import-mail":
        here = Path(__file__).resolve().parent.parent
        if str(here) not in sys.path:
            sys.path.insert(0, str(here))
        sub = argparse.ArgumentParser(prog="python -m app.demo_cli import-mail",
                                      description="Import .eml / .mbox / .zip of .eml files into a project.")
        sub.add_argument("project", help="project id, code or name")
        sub.add_argument("path", help="a mail file, or a folder of them")
        a = sub.parse_args(args_in[1:])
        return run_import_mail(a.project, a.path)
    ap = argparse.ArgumentParser(prog="python -m app.demo_cli", description=__doc__.split("\n\n")[0])
    ap.add_argument("--doctor", action="store_true", help="check the installation and exit")
    ap.add_argument("--json", action="store_true", help="print the scorecard as JSON")
    ap.add_argument("--use-key", action="store_true", help="use the AI key from backend/.env (default: no key)")
    args = ap.parse_args(argv)

    here = Path(__file__).resolve().parent.parent  # backend/: lets `import app` and `import eval` work from anywhere
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))

    if args.doctor:
        code, lines = run_doctor()
        print("\n".join(lines))
        return code

    ok, text = _check_python()
    if not ok:
        print(f"[Amber] {text}")
        return 1
    report = run_demo(use_key=args.use_key)
    print(json.dumps(report, indent=2) if args.json else format_scorecard(report))
    return 0 if all(j["status"] != "failed" for j in report["jobs"]) else 1


if __name__ == "__main__":
    sys.exit(main())

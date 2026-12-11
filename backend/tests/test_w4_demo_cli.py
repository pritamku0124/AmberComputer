"""W4: the headless no-key demo and the doctor check (python -m app.demo_cli).

Both run in a separate Python, exactly as a judge would run them from backend/, so they also prove that
the command works from a clean process with no key and does not touch the real database.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent


def _run(*args: str, extra_env: dict | None = None) -> subprocess.CompletedProcess:
    env = {**os.environ, "GEMINI_API_KEY": "", "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "", **(extra_env or {})}
    return subprocess.run([sys.executable, "-m", "app.demo_cli", *args], cwd=BACKEND, env=env,
                          capture_output=True, text=True, timeout=300)


def test_demo_runs_three_jobs_without_a_key_and_approves_nothing():
    # a key sitting in the environment must be ignored unless --use-key is given
    real = BACKEND / "data" / "amber.db"
    before = real.stat().st_mtime if real.exists() else None
    r = _run("--json", extra_env={"LLM_PROVIDER": "gemini", "GEMINI_API_KEY": "not-a-real-key"})
    assert r.returncode == 0, r.stderr[-2000:]
    assert "not-a-real-key" not in r.stdout + r.stderr
    assert (real.stat().st_mtime if real.exists() else None) == before, "the real database must not be touched"
    report = json.loads(r.stdout[r.stdout.index("{"):])
    jobs = report["jobs"]
    assert [j["job"] for j in jobs] == ["overdue submittals", "switchgear package", "schedule recovery"]
    assert all(j["status"] in ("completed", "waiting_approval", "waiting_input") for j in jobs)
    assert all(j["steps_total"] > 0 and j["steps_done"] > 0 for j in jobs)
    assert all(j["tokens"] == 0 and j["cost_usd"] == 0 for j in jobs), "no key means no model calls and no cost"
    # every quoted citation re-checks against its source
    assert all(j["citations_verified"] == j["citations_total"] for j in jobs)
    # nothing was approved: the emails stay in the queue and are marked irreversible
    assert report["waiting"], "the submittals job must leave follow-up emails waiting for a person"
    assert all(w["irreversible"] for w in report["waiting"] if w["action"] == "send_email")
    assert sum(j["pending_approvals"] for j in jobs) == len(report["waiting"])


def test_demo_prints_a_readable_scorecard():
    r = _run()
    assert r.returncode == 0, r.stderr[-2000:]
    for heading in ("Job", "Status", "Steps", "Citations verified", "Needs human", "Time", "Cost"):
        assert heading in r.stdout
    assert "Waiting for a person" in r.stdout
    assert "overdue submittals" in r.stdout


def test_doctor_reports_everything_and_never_prints_the_key():
    secret = "sk-test-secret-value-123"
    r = _run("--doctor", extra_env={"OPENAI_API_KEY": secret})
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout
    for part in ("Python 3.", "fastapi", "sqlalchemy", "database folder writable", "MCP server imports", "AI key"):
        assert part in out
    assert "configured for: openai" in out
    assert secret not in out + r.stderr


def test_doctor_without_a_key_says_rules_mode():
    r = _run("--doctor")
    assert "no AI key configured" in r.stdout

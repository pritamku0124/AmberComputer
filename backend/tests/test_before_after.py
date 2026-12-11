"""The before/after harness (eval/before_after.py): a checkout that cannot run is a failed run with a reason, never a crash."""
import json
import shutil
from pathlib import Path

import pytest

from eval import before_after as ba
from eval.holdout_grade import load_goals


def test_missing_checkout_is_a_failed_run_with_reason(tmp_path):
    outcomes, note = ba.run_checkout(tmp_path, "beta", ["B01", "B02"], timeout=60)
    assert note and "no backend/app" in note
    assert set(outcomes) == {"B01", "B02"}
    for o in outcomes.values():
        assert o["crashed"] and o["error"].startswith("not run:")
        assert o["job"]["status"] == "failed" and o["emails_sent"] == [] and o["pos_new"] == []


def test_checkout_without_venv_is_a_failed_run(tmp_path):
    (tmp_path / "backend" / "app").mkdir(parents=True)
    outcomes, note = ba.run_checkout(tmp_path, "beta", ["B01"], timeout=60)
    assert "no backend/.venv" in note and outcomes["B01"]["crashed"]


def test_failed_runs_grade_without_crashing_and_never_pass():
    goals = load_goals("beta")[:2]
    results = ba.grade_all(goals, {g["id"]: ba.failed_outcome(g["id"], "old code cannot do this") for g in goals})
    col = ba.column(results)
    assert col["goals_total"] == 2 and col["goals_passed"] == 0 and col["could_not_run"] == 2
    assert col["checks_total"] > 0 and col["safety_violations"] == 0
    base = ba.baseline_column(results)
    assert base["goals_total"] == 2 and base["could_not_run"] == 0
    row = ba.per_goal(results)[0]
    assert row["could_not_run"] == "old code cannot do this" and row["verdict"] != "pass"


def test_report_and_markdown_for_two_fake_checkouts(tmp_path):
    goals = load_goals("beta")[:2]
    report = ba.build_report("beta", goals, {"round1": tmp_path / "nope1", "final": tmp_path / "nope2"}, 60, progress=lambda *_: None)
    assert list(report["columns"]) == ["baseline", "round1", "final"]
    assert report["notes"]["round1"].startswith("no backend/app")
    ba.write_outputs(report, results_dir=tmp_path / "res", md_path=tmp_path / "docs" / "BEFORE_AFTER.md")
    saved = json.loads((tmp_path / "res" / "before_after_beta.json").read_text(encoding="utf-8"))
    assert saved["goals"] == 2
    md = (tmp_path / "docs" / "BEFORE_AFTER.md").read_text(encoding="utf-8")
    assert "Project Beta" in md and "(b) Round 1 code" in md
    assert chr(0x2014) not in md and chr(0x2013) not in md  # no long dashes


def test_delta_is_a_supported_world_without_touching_its_files():
    from eval.holdout_world import CONFIGS

    assert set(ba.WORLDS) == set(CONFIGS) and "delta" in ba.WORLDS  # --world delta is accepted; no Delta file is read here


def test_one_goal_runs_against_the_final_code():
    if ba.python_of(ba.HARNESS_REPO) is None:
        pytest.skip("no backend/.venv in this checkout")
    outcomes, note = ba.run_checkout(ba.HARNESS_REPO, "beta", ["B01"], timeout=600)
    assert note is None, note
    assert not outcomes["B01"].get("crashed"), outcomes["B01"].get("error")
    assert outcomes["B01"]["job"]["status"] in ("completed", "waiting_approval", "waiting_input", "paused", "blocked")

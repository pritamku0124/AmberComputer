"""Shared test setup ("fixtures").

IMPORTANT ordering: the environment variables below are set BEFORE the app is
imported, because app/config.py and app/database.py read them at import time.
Result: tests use a throwaway folder + database and never touch backend/data.
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

from dotenv import dotenv_values  # comes with pydantic-settings

# Real keys are read BEFORE they are blanked below, and only `live` tests use them.
_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
_file_env = dotenv_values(_ENV_FILE) if _ENV_FILE.exists() else {}
LIVE_KEYS = {p: os.environ.get(f"{p.upper()}_API_KEY") or _file_env.get(f"{p.upper()}_API_KEY") or ""
             for p in ("anthropic", "openai", "gemini")}
LIVE_CHOICE = (os.environ.get("LLM_PROVIDER") or _file_env.get("LLM_PROVIDER") or "",
               os.environ.get("LLM_MODEL") or _file_env.get("LLM_MODEL") or "")

TMP = Path(tempfile.mkdtemp(prefix="amber-tests-"))
os.environ.update({
    "AMBER_DATA_DIR": str(TMP),
    "DATABASE_URL": f"sqlite:///{(TMP / 'test.db').as_posix()}",
    "DEMO_MODE": "true",
    "STEP_DELAY_SECONDS": "0",  # no pauses between steps in tests
    "SCHEDULER_TICK_SECONDS": "0",  # no background scheduler: tests call tick() with a frozen clock
    "LLM_PROVIDER": "demo",
    "GEMINI_API_KEY": "", "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "",  # never call a real AI in tests
})
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # make `import app` work

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

INSTRUCTIONS = {
    "submittals": "Find all submittals that are more than seven days overdue, identify the responsible vendors, "
                  "prepare follow-up emails, and identify schedule risks.",
    "switchgear": "Review the switchgear procurement package, compare supplier quotations, check the technical "
                  "specifications, identify missing information, and prepare a purchase recommendation.",
    "schedule": "Review the project schedule, identify activities affected by delayed equipment deliveries, "
                "analyse dependencies, and prepare a recovery recommendation.",
}


@pytest.fixture(scope="session")
def _app():
    from app.agents.engine import run_job
    from app.api.routes import jobs
    from app.main import app
    from app.workers import worker

    # Run jobs immediately in the calling thread instead of the background
    # worker, so a test can check the result right after making a request.
    worker.submit = run_job
    jobs.STREAM_SECONDS = 2  # keep SSE tests short
    with TestClient(app) as c:
        yield c
    from app.database import engine
    engine.dispose()  # release the SQLite file so Windows can delete it
    shutil.rmtree(TMP, ignore_errors=True)


@pytest.fixture
def client(_app):
    """A fresh Project Alpha before every test, so tests can't affect each other."""
    from app.reset_demo import main as reset
    from app.tools import faults

    from app.ai.providers import set_provider_override

    reset()
    faults._pending.clear()
    set_provider_override(None)  # safety net: no fake model can leak in from an earlier test
    return _app


# ---------------------------------------------------------------- Phase 0 harness
def live_skip_reason(keys: dict[str, str]) -> str | None:
    """Why a `live` test cannot run (None = it can)."""
    if any(keys.values()):
        return None
    return "live test: add an API key (ANTHROPIC/OPENAI/GEMINI_API_KEY) to backend/.env to run it"


def pytest_collection_modifyitems(config, items):
    reason = live_skip_reason(LIVE_KEYS)
    if reason:
        for item in items:
            if "live" in item.keywords:
                item.add_marker(pytest.mark.skip(reason=reason))


@pytest.fixture
def live_provider():
    """A REAL model (costs money). Uses LLM_PROVIDER/LLM_MODEL from .env if set, else the first key found."""
    from app.ai.providers import ADAPTERS
    from app.services.settings import DEFAULT_MODELS

    name = LIVE_CHOICE[0] if LIVE_KEYS.get(LIVE_CHOICE[0]) else next(p for p, k in LIVE_KEYS.items() if k)
    model = LIVE_CHOICE[1] if name == LIVE_CHOICE[0] and LIVE_CHOICE[1] else DEFAULT_MODELS[name]
    return ADAPTERS[name](model, LIVE_KEYS[name])


@pytest.fixture
def fake_llm():
    """`fake = fake_llm([reply1, reply2, ...])` makes ALL of Amber use a scripted FakeLLM for this test."""
    from app.ai.fake import FakeLLM
    from app.ai.providers import set_provider_override

    def install(script):
        fake = FakeLLM(script)
        set_provider_override(fake)
        return fake

    yield install
    set_provider_override(None)  # always undone, even if the test fails


class _FrozenClock:
    def __init__(self, factory, start):
        self._factory, self.start = factory, start

    def tick(self, days: int = 0, **kw) -> None:
        from datetime import timedelta
        self._factory.tick(timedelta(days=days, **kw))

    def move_to(self, when) -> None:
        self._factory.move_to(when)


@pytest.fixture
def frozen_clock():
    """Fixes "today" for the whole app (every `date.today()` / `datetime.now()`), starting at the real
    current date so the seeded demo data still makes sense. Move it with .tick(days=3).
    Ask for it BEFORE `client` if the demo data should be seeded on the frozen day too."""
    from datetime import date

    from freezegun import freeze_time

    start = date.today()
    with freeze_time(start, tick=False) as factory:
        yield _FrozenClock(factory, start)


# ---------------------------------------------------------------- helpers
def start_job(client, key_or_text: str, **extra) -> dict:
    text = INSTRUCTIONS.get(key_or_text, key_or_text)
    r = client.post("/api/jobs", json={"project_id": "prj_alpha", "instruction": text, **extra})
    assert r.status_code == 201, r.text
    return client.get(f"/api/jobs/{r.json()['id']}").json()


def job(client, job_id: str) -> dict:
    return client.get(f"/api/jobs/{job_id}").json()


def pending_approvals(client, job_id: str) -> list[dict]:
    return [a for a in client.get("/api/approvals?status=pending").json() if a["job_id"] == job_id]


def answer_questions(client, job_id: str, answer: str = "Continue with what you have.", proceed: bool = True) -> dict:
    """Phase 5: Amber asked because it was not sure enough. Answer every open question; return the job."""
    qs = [q for q in client.get("/api/clarifications?status=pending").json() if q["job_id"] == job_id]
    assert qs, "expected Amber to have asked a question"
    for q in qs:
        r = client.post(f"/api/clarifications/{q['id']}/answer", json={"answer": answer, "proceed": proceed})
        assert r.status_code == 200, r.text
    return job(client, job_id)


def start_job_answered(client, key_or_text: str, **extra) -> dict:
    """Start a job and, when Amber stops to ask because a bid leaves something unstated, check the question names
    what is missing and tell it to go on. The demo switchgear job asks: one bid omits frequency, the IEC 61439-2 type
    test and the meter class, and the package has no need date, so its comparison is under the ask threshold."""
    j = start_job(client, key_or_text, **extra)
    while j["status"] == "waiting_input":
        qs = [q for q in client.get("/api/clarifications?status=pending").json() if q["job_id"] == j["id"]]
        assert qs and all(q.get("question") for q in qs), qs
        j = answer_questions(client, j["id"])
    return j


def approve_all(client, job_id: str) -> None:
    for a in pending_approvals(client, job_id):
        r = client.post(f"/api/approvals/{a['id']}/decision",
                        json={"decision": "approve", "confirm_irreversible": a["is_irreversible"]})
        assert r.status_code == 200, r.text

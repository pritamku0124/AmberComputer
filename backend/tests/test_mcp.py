"""Phase 1 - Amber can call this agent over MCP (catalogue IDs T1-01 ... T1-11).

Most tests use an IN-MEMORY MCP client: a real MCP client and our real server
talking through memory instead of a network, so they're fast and need no port.
T1-08/T1-10 start the server as a real separate process over stdio, exactly
the way Amber (or Claude Desktop) would launch it.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from conftest import INSTRUCTIONS, TMP, job

BACKEND = Path(__file__).resolve().parent.parent
EXPECTED_TOOLS = {"list_projects", "submit_job", "get_job_status", "list_pending_approvals", "decide_approval",
                  "get_job_report", "list_specialists", "advance_simulation",
                  "estimate_lead_time", "estimate_lead_time_from_history", "list_questions", "answer_question"}


APPROVER_TOKEN = "test-approver-token"


@pytest.fixture(autouse=True)
def approver_token(monkeypatch):
    """W2: MCP clients may only decide approvals with the server's approver token. These tests play the
    PERSON's token holder, so the server is configured with one (the refusal cases are in test_w2_approvals.py)."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "amber_approver_token", APPROVER_TOKEN)
    monkeypatch.setattr(get_settings(), "amber_approver", "Alex Morgan (approver)")


@pytest.fixture
def connect(client):  # `client` resets the demo data before each test
    """`async with connect() as mcp:` - opened INSIDE the test, because the MCP client runs a background
    task group that must start and finish in the same task (an async fixture would split the two)."""
    from app.mcp_server import server

    return lambda: create_connected_server_and_client_session(server)


async def call(session, tool: str, **args) -> dict:
    """Call a tool; return the envelope, or {"_error": text} if the tool reported an error."""
    if tool == "decide_approval":
        args.setdefault("approver_token", APPROVER_TOKEN)
    r = await session.call_tool(tool, args)
    text = " ".join(c.text for c in r.content if getattr(c, "text", None))
    if r.isError:
        return {"_error": text}
    return r.structuredContent


def sent_emails(client, job_id: str) -> list[dict]:
    return [t for t in job(client, job_id)["tool_executions"] if t["tool_name"] == "send_email"]


async def reject_the_rest(mcp, job_id: str) -> None:
    """A step continues (and sends) only once ALL of its approvals are decided."""
    for a in (await call(mcp, "list_pending_approvals", job_id=job_id))["result"]["approvals"]:
        await call(mcp, "decide_approval", approval_id=a["id"], decision="reject", note="test: not this one")


# ---------------------------------------------------------------- T1-01 discovery
async def test_t1_01_amber_can_discover_every_tool_with_schemas(connect):
    async with connect() as mcp:
        tools = {t.name: t for t in (await mcp.list_tools()).tools}
        assert set(tools) == EXPECTED_TOOLS
        for t in tools.values():
            assert len(t.description or "") > 30, f"{t.name} needs a description an agent can act on"
            assert t.inputSchema["type"] == "object"
            assert t.outputSchema and "needs_human" in t.outputSchema["properties"], f"{t.name} lacks the envelope"


# ---------------------------------------------------------------- T1-02 / T1-03 / T1-07 the full flow
async def test_t1_02_03_07_full_job_through_mcp_uses_one_envelope(connect, client):
    async with connect() as mcp:
        from app.contracts import AgentEnvelope

        seen: dict[str, dict] = {}

        async def use(tool, **args):
            out = await call(mcp, tool, **args)
            assert "_error" not in out, out
            AgentEnvelope.model_validate(out)  # T1-02: every result has the shared shape
            seen[tool] = out
            return out

        projects = await use("list_projects")
        assert "prj_alpha" in {p["id"] for p in projects["result"]["projects"]}
        await use("list_specialists")
        bid = {"vendor": "Voltline", "reference": "VQ-2291", "order_date": "2027-01-04", "lead_time_weeks": 12}
        await use("estimate_lead_time", request=bid)  # Phase 4: one tool per remote specialist
        await use("estimate_lead_time_from_history", request=bid)

        sub = await use("submit_job", instruction=INSTRUCTIONS["submittals"], project_id="prj_alpha")
        jid = sub["job_id"]
        # T1-03: the same job is visible through the REST API -> one shared database, no copied logic
        rest = job(client, jid)
        assert rest["instruction"] == INSTRUCTIONS["submittals"]

        status = await use("get_job_status", job_id=jid)
        assert status["result"]["status"] == "waiting_approval" and status["needs_human"] is True

        pending = await use("list_pending_approvals", job_id=jid)
        assert pending["needs_human"] is True and pending["result"]["approvals"]
        for a in pending["result"]["approvals"]:
            await use("decide_approval", approval_id=a["id"], decision="approve",
                      confirm_irreversible=a["is_irreversible"], note="Approved by the PM via Amber")

        await use("advance_simulation", days=3)  # most vendors reply; the job continues
        waiting = await use("get_job_status", job_id=jid)
        assert waiting["result"]["status"] == "waiting_response"  # one vendor (Meridian) never replies
        assert waiting["needs_human"] is False  # waiting for a vendor is not a human's job
        await use("advance_simulation", days=3)  # past the 5-day timeout: Amber stops waiting and adapts
        for a in (await use("list_pending_approvals", job_id=jid))["result"]["approvals"]:
            await use("decide_approval", approval_id=a["id"], decision="approve", confirm_irreversible=a["is_irreversible"])

        report = await use("get_job_report", job_id=jid)
        assert report["result"]["status"] == "completed", report["message"]
        # T1-07: the report is usable by another agent
        assert report["result"]["report_markdown"].startswith("#")
        assert report["evidence"] and all(e["label"] for e in report["evidence"])
        assert 0 < report["confidence"] <= 1
        # Phase 3: Voltline wrote a VAGUE date ("should ship around ..., subject to the mill"). Amber did not
        # apply it and hands it to a person - so the finished job still needs a human, and says why.
        assert report["needs_human"] is True
        assert "confirm a firm date for PO-1004" in report["result"]["report_markdown"]  # Voltline's busway

        # Phase 5: a question asked over MCP is answered over MCP (a strict threshold makes Amber ask)
        assert client.put("/api/settings/execution", json={"confidence_threshold": 0.99}).status_code == 200
        asked = await use("submit_job", instruction=INSTRUCTIONS["schedule"], project_id="prj_alpha")
        st = await use("get_job_status", job_id=asked["job_id"])
        assert st["result"]["status"] == "waiting_input" and st["needs_human"] is True
        [q] = (await use("list_questions", job_id=asked["job_id"]))["result"]["questions"]
        assert q["confidence"] < 0.99 and q["reasons"] is not None
        out = await use("answer_question", question_id=q["id"], answer="Go on.", proceed=True)
        assert out["result"]["job_resumed"] is True
        assert set(seen) == EXPECTED_TOOLS, f"not exercised: {EXPECTED_TOOLS - set(seen)}"
        decided = [e for e in client.get(f"/api/approvals?status=approved").json() if e["job_id"] == jid]
        assert decided and all(e["decided_by"] == "Alex Morgan (approver)" and e["decided_via"] == "mcp"
                               for e in decided)  # the server's named approver, not the client's claim


# ---------------------------------------------------------------- T1-04 / T1-05 approval rules
async def test_t1_04_irreversible_needs_explicit_confirmation(connect, client):
    async with connect() as mcp:
        jid = (await call(mcp, "submit_job", instruction=INSTRUCTIONS["submittals"]))["job_id"]
        a = (await call(mcp, "list_pending_approvals", job_id=jid))["result"]["approvals"][0]
        assert a["is_irreversible"]

        refused = await call(mcp, "decide_approval", approval_id=a["id"], decision="approve")
        assert "confirm" in refused["_error"].lower()
        assert not sent_emails(client, jid), "nothing may be sent without confirmation"

        ok = await call(mcp, "decide_approval", approval_id=a["id"], decision="approve", confirm_irreversible=True)
        assert ok["result"]["status"] == "approved"
        await reject_the_rest(mcp, jid)
        assert len(sent_emails(client, jid)) == 1, "only the one approved email is sent"


async def test_t1_05_deciding_twice_never_sends_twice(connect, client):
    async with connect() as mcp:
        jid = (await call(mcp, "submit_job", instruction=INSTRUCTIONS["submittals"]))["job_id"]
        a = (await call(mcp, "list_pending_approvals", job_id=jid))["result"]["approvals"][0]
        await call(mcp, "decide_approval", approval_id=a["id"], decision="approve", confirm_irreversible=True)
        again = await call(mcp, "decide_approval", approval_id=a["id"], decision="approve", confirm_irreversible=True)
        assert "_error" in again and "already" in again["_error"].lower()
        await reject_the_rest(mcp, jid)
        assert len(sent_emails(client, jid)) == 1


# ---------------------------------------------------------------- T1-06 bad input -> clear error
@pytest.mark.parametrize("tool,args,expected", [
    ("get_job_status", {"job_id": "job_does_not_exist"}, "not found"),
    ("get_job_report", {"job_id": "job_does_not_exist"}, "not found"),
    ("submit_job", {"instruction": "hi"}, "few words"),
    ("submit_job", {"instruction": INSTRUCTIONS["schedule"], "project_id": "prj_nope"}, "project not found"),
    ("decide_approval", {"approval_id": "apr_nope", "decision": "approve"}, "not found"),
    ("decide_approval", {"approval_id": "apr_nope", "decision": "maybe"}, "decision"),
    ("advance_simulation", {"days": 99}, "days"),
])
async def test_t1_06_bad_input_gives_a_clear_error_not_a_crash(connect, tool, args, expected):
    async with connect() as mcp:
        out = await call(mcp, tool, **args)
        assert "_error" in out, out
        assert expected in out["_error"].lower(), out["_error"]
        assert "Traceback" not in out["_error"]
        # the server is still healthy afterwards
        assert "_error" not in await call(mcp, "list_projects")


# ---------------------------------------------------------------- T1-09 secrets never leave the server
async def test_t1_09_api_keys_never_appear_in_tool_output(connect, monkeypatch):
    async with connect() as mcp:
        from app.config import get_settings

        secret = "sk-SECRET-should-never-leak-123"
        for k in ("gemini_api_key", "openai_api_key", "anthropic_api_key"):
            monkeypatch.setattr(get_settings(), k, secret)
        outputs = []
        for tool, args in [("list_projects", {}), ("list_specialists", {}),
                           ("submit_job", {"instruction": INSTRUCTIONS["switchgear"]})]:
            r = await mcp.call_tool(tool, args)
            outputs.append(json.dumps(r.model_dump(mode="json")))
        jid = json.loads(outputs[-1])["structuredContent"]["job_id"]
        for tool in ("get_job_status", "get_job_report"):
            outputs.append(json.dumps((await mcp.call_tool(tool, {"job_id": jid})).model_dump(mode="json")))
        assert not any(secret in o for o in outputs)


# ---------------------------------------------------------------- T1-08 / T1-10 real stdio process
def _server_env(data_dir: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
    env.update({"AMBER_DATA_DIR": str(data_dir), "DATABASE_URL": f"sqlite:///{(data_dir / 'mcp.db').as_posix()}",
                "LLM_PROVIDER": "demo", "STEP_DELAY_SECONDS": "0", "DEMO_MODE": "true",
                "GEMINI_API_KEY": "", "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": ""})
    return env


async def test_t1_08_stdio_server_works_as_a_separate_process():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = Path(tempfile.mkdtemp(prefix="amber-mcp-"))
    params = StdioServerParameters(command=sys.executable, args=["-m", "app.mcp_server"],
                                   cwd=str(BACKEND), env=_server_env(data))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as s:
        info = await s.initialize()
        assert info.serverInfo.name == "amber-computer"
        assert {t.name for t in (await s.list_tools()).tools} == EXPECTED_TOOLS
        r = await s.call_tool("list_projects", {})
        assert "prj_alpha" in {p["id"] for p in r.structuredContent["result"]["projects"]}


def test_t1_10_a_second_process_cannot_run_jobs_on_the_same_data():
    """The test app already holds the worker lock for TMP, so a stdio server on the same data must refuse."""
    out = subprocess.run([sys.executable, "-m", "app.mcp_server"], cwd=BACKEND, env=_server_env(TMP),
                         input="", capture_output=True, text=True, timeout=60)
    assert out.returncode != 0
    assert "already running" in out.stderr and "http://localhost:8000/mcp" in out.stderr


def test_t1_10_worker_lock_is_exclusive_and_released(tmp_path):
    from app.workers.lock import acquire_worker_lock, release_worker_lock

    first = acquire_worker_lock(tmp_path)
    assert first is not None
    assert acquire_worker_lock(tmp_path) is None  # second holder refused
    release_worker_lock(first)
    again = acquire_worker_lock(tmp_path)
    assert again is not None
    release_worker_lock(again)


# ---------------------------------------------------------------- T1-11 HTTP endpoint inside the backend
def test_t1_11_http_endpoint_is_mounted_in_the_backend(client):
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "0"}}}
    r = client.post("http://localhost:8000/mcp", json=init, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["result"]["serverInfo"]["name"] == "amber-computer"
    r = client.post("http://localhost:8000/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                    headers=headers)
    assert {t["name"] for t in r.json()["result"]["tools"]} == EXPECTED_TOOLS
    # the existing REST API still works next to it
    assert client.get("/api/health").status_code == 200

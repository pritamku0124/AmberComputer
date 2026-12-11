"""Tool registry + runner.

A *tool* is a small function that reads or changes project data. Every call goes
through ToolRunner.run(), which:
  1. records a ToolExecution row (input, output, status, timing),
  2. writes an audit log entry,
  3. for EXTERNAL tools (e.g. sending email) enforces an idempotency key:
     if an action with the same key already succeeded, it is NOT repeated -
     the earlier result is returned instead.
"""
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ToolExecution
from app.models.common import utcnow
from app.services.journal import log_activity
from app.tools import faults


@dataclass
class ToolSpec:
    name: str
    description: str
    category: str  # document|spreadsheet|email|schedule|project
    fn: Callable[..., dict]
    is_external: bool = False  # True = affects the outside world (needs idempotency)
    is_simulated: bool = True  # True = mock integration, not a real external system


TOOLS: dict[str, ToolSpec] = {}
CURRENT_EXECUTION = "current_execution_id"  # key in `db.info`: the ToolExecution row that is running right now


def tool(name: str, description: str, category: str, *, is_external: bool = False, is_simulated: bool = False):
    """Decorator that registers a function as a tool."""

    def wrap(fn: Callable[..., dict]) -> Callable[..., dict]:
        TOOLS[name] = ToolSpec(name, description, category, fn, is_external, is_simulated)
        return fn

    return wrap


class ToolError(Exception):
    pass


def _summarise(value: Any, limit: int = 240) -> str:
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


class ToolRunner:
    """Bound to one job step, so every tool call is traceable to it."""

    def __init__(self, db: Session, job_id: str, project_id: str, step_id: str | None,
                 agent_execution_id: str | None = None, specialist: str | None = None):
        self.db, self.job_id, self.project_id = db, job_id, project_id
        self.step_id, self.agent_execution_id, self.specialist = step_id, agent_execution_id, specialist
        self.calls: list[ToolExecution] = []

    def run(self, name: str, *, idempotency_key: str | None = None, **args: Any) -> dict:
        spec = TOOLS.get(name)
        if not spec:
            raise ToolError(f"Unknown tool '{name}'")
        if spec.is_external and not idempotency_key:
            raise ToolError(f"External tool '{name}' requires an idempotency key")

        # --- Idempotency: never repeat a successful external action ---
        if idempotency_key:
            prior = self.db.scalar(select(ToolExecution).where(ToolExecution.idempotency_key == idempotency_key))
            if prior and prior.status == "success":
                log_activity(self.db, job_id=self.job_id, step_id=self.step_id, action_id=prior.id,
                             action=f"Skipped '{name}' - this action was already completed earlier",
                             category="tool", tool_name=name, specialist=self.specialist,
                             output_summary="Duplicate prevented by idempotency key", status="info",
                             is_simulated=spec.is_simulated)
                return {**prior.output, "_duplicate_prevented": True}
            if prior:  # an earlier attempt failed - reuse the row, bump attempt
                execution = prior
                execution.attempt += 1
                execution.status, execution.error, execution.started_at = "running", None, utcnow()
                execution.input = {k: v for k, v in args.items()}  # what THIS attempt will run, not the first one
            else:
                execution = None
        else:
            execution = None

        if execution is None:
            execution = ToolExecution(
                job_id=self.job_id, step_id=self.step_id, agent_execution_id=self.agent_execution_id,
                tool_name=name, idempotency_key=idempotency_key, is_external=spec.is_external,
                is_simulated=spec.is_simulated, input={k: v for k, v in args.items()},
            )
            self.db.add(execution)
        self.db.flush()

        # The tool function can ask "which call am I?" (see approvals.guard_tool_execution): identity, never content.
        outer = self.db.info.get(CURRENT_EXECUTION)
        self.db.info[CURRENT_EXECUTION] = execution.id
        try:
            if faults.take(name):  # demo fault injection - lets us prove retries are safe
                raise RuntimeError("Simulated failure: the service did not respond (injected for testing)")
            output = spec.fn(self.db, self.project_id, **args)
        except Exception as exc:  # record, then let the engine decide whether to retry
            execution.status, execution.error, execution.finished_at = "failed", str(exc), utcnow()
            log_activity(self.db, job_id=self.job_id, step_id=self.step_id, action_id=execution.id,
                         action=f"Tool '{name}' failed", category="error", tool_name=name,
                         specialist=self.specialist, input_summary=_summarise(args), status="failed",
                         error_details=str(exc), is_simulated=spec.is_simulated)
            self.db.flush()
            raise ToolError(f"{name}: {exc}") from exc
        finally:
            if outer is None:
                self.db.info.pop(CURRENT_EXECUTION, None)
            else:
                self.db.info[CURRENT_EXECUTION] = outer

        execution.output, execution.status, execution.finished_at = output, "success", utcnow()
        self.calls.append(execution)
        log_activity(self.db, job_id=self.job_id, step_id=self.step_id, action_id=execution.id,
                     action=output.get("_message") or f"Used tool '{name}'",
                     category="search" if name.startswith("search") else "read" if name.startswith("read") else "tool",
                     tool_name=name, specialist=self.specialist, input_summary=_summarise(args),
                     output_summary=_summarise(output.get("_summary", "")), is_simulated=spec.is_simulated)
        self.db.flush()
        return output

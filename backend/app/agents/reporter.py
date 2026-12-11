"""REPORT: Amber's final report, built only from recorded step results."""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.common import utcnow
from app.agents import claims
from app.agents.types import SpecialistResult
from app.models import ApprovalRequest, Job


def _evidence_line(e: dict) -> str:
    """- [document] Main busbar - Spec_26-23-00.pdf, p.1: "Main busbar 4000 A minimum" """
    where = e.get("source") or ""
    if e.get("page"):
        where += f", p.{e['page']}"
    line = f"- [{e['type']}] {e['label']}" + (f" - {where.lstrip(', ')}" if where else "")
    if e.get("quote"):
        line += f": “{e['quote'][:200]}”"
    return line


MAX_TABLE_ROWS = 60


def _table_lines(table: dict | None) -> list[str]:
    """A step's table (columns + rows, e.g. the meeting actions) as markdown, one line per row so every row is checked
    like any other report line. The header and separator lines carry nothing checkable."""
    if not table or not table.get("rows"):
        return []

    def cells(row: list) -> str:
        return "| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in row) + " |"

    out = [cells(table["columns"]), cells(["---"] * len(table["columns"]))]
    out += [cells(r) for r in table["rows"][:MAX_TABLE_ROWS]]
    if len(table["rows"]) > MAX_TABLE_ROWS:
        out.append(f"_{len(table['rows']) - MAX_TABLE_ROWS} more row(s) are in the step data._")
    return out


class _Claims:
    """Keeps only the report lines whose dates, ids, amounts and quantities appear in their evidence
    (app/agents/claims.py). A removed line is recorded with the reason and listed in the report."""

    def __init__(self) -> None:
        self.removed: list[claims.Removed] = []
        self.checked = 0  # lines that contained something checkable

    def keep(self, text: str, support: claims.Support, where: str) -> str:
        if not claims.extract(text):
            return text  # a pure template line: nothing to check
        self.checked += 1
        kept, issues = claims.filter_text(text, support)
        if issues:
            self.removed.append(claims.Removed(where, list(dict.fromkeys(i.reason for i in issues))))
        return kept

    def whole(self, text: str, support: claims.Support, where: str) -> str:
        """Like keep(), but an unsupported row is dropped whole (half a table row would mislead)."""
        if not claims.extract(text):
            return text
        self.checked += 1
        issues = claims.unsupported(text, support)
        if issues:
            self.removed.append(claims.Removed(where, list(dict.fromkeys(i.reason for i in issues))))
            return ""
        return text

    def items(self, items, support: claims.Support, what: str) -> list[str]:
        """The checked list entries, de-duplicated, with the unsupported ones left out."""
        out = (self.keep(x, support, f"{what} {n}") for n, x in enumerate(dict.fromkeys(items), 1))
        return [x for x in out if x]


def _as_list(x) -> list[str]:  # noqa: ANN001
    return [x] if isinstance(x, str) else [str(i) for i in x] if isinstance(x, (list, tuple)) else []


def build_final_report(db: Session, job: Job) -> SpecialistResult:
    steps = [s for s in job.steps if s.skill != "final_report"]
    done = [s for s in steps if s.status == "completed"]
    approvals = list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.job_id == job.id)))

    chk = _Claims()
    base = claims.job_support(db, job)
    recs, missing, assumptions, conflicts, evidence = [], [], [], [], []
    everything = claims.Support().update(base)  # for the lists that gather from every step
    lines = [
        f"# {job.title}",
        f"_Project: {job.project.name} · "
        f"Report prepared {utcnow():%d %b %Y %H:%M} UTC_",
        "",
        "## Your instruction",
        f"> {job.instruction}",
        "",
        "## Results",
    ]
    for i, s in enumerate(steps, 1):
        rd = s.result_data or {}
        sup = claims.step_support(db, s, base)
        everything.update(sup)
        icon = "✅" if s.status == "completed" else "⏳" if s.status.startswith("waiting") else "⚠️"
        lines.append(f"**{i}. {s.title}** {icon}  ")
        summary = chk.keep(s.result_summary, sup, f"Step {i}, summary") if s.result_summary else "Not completed."
        if summary:
            lines.append(summary)
        for n, f in enumerate(rd.get("findings", [])[:8], 1):
            bullet = chk.keep(f"- {f['label']}: {f['detail']}", sup, f"Step {i}, finding {n}")
            if bullet:
                lines.append(bullet)
        rows = _table_lines((rd.get("data") or {}).get("table"))
        if rows:
            lines.append("")
        for n, row in enumerate(rows, 1):
            kept = chk.whole(row, sup, f"Step {i}, table row {n}")
            if kept:
                lines.append(kept)
        ver = rd.get("verification")
        if ver:
            lines.append(f"  _Verification: {ver['summary']}_")
        lines.append("")
        recs += rd.get("recommendations", [])
        missing += rd.get("missing_information", [])
        assumptions += rd.get("assumptions", [])
        conflicts += rd.get("conflicts", [])
        evidence += rd.get("evidence", [])

    # one block under the instruction: how Amber read casual wording, and the working calendar behind every day count
    step_data = [((s.result_data or {}).get("data") or {}) for s in steps]
    readings = list(dict.fromkeys(r for d in step_data for r in _as_list(d.get("request_reading")) if r))
    cal_line = next((c for d in step_data if (c := d.get("calendar_statement"))), "")
    if cal_line or readings:  # said once, at the top, so it is not repeated under Assumptions
        assumptions = [a for a in assumptions if a != cal_line and not any(r and r in a for r in readings)]
    top = [chk.keep(t, everything, "How Amber read your request") for t in readings + ([cal_line] if cal_line else [])]
    if any(top):
        at = lines.index("## Results")
        lines[at:at] = ["## How Amber read your request", *[f"- {t}" for t in top if t], ""]
    conflicts = chk.items(conflicts, everything, "Conflict")
    recs = chk.items(recs, everything, "Recommendation")
    missing = chk.items(missing, everything, "Missing item")
    assumptions = chk.items(assumptions, everything, "Assumption")
    if conflicts:
        lines += ["## Conflicting evidence", *[f"- {c}" for c in conflicts], ""]
    if recs:
        lines += ["## Recommendations", *[f"- {r}" for r in recs], ""]
    if approvals:
        lines += ["## Actions and approvals"]
        for a in approvals:
            lines.append(f"- {a.title}: **{a.status}**" + (" (simulated mailbox)" if a.status == "executed" else ""))
        lines.append("")
    if missing:
        lines += ["## Missing information (not assumed)", *[f"- {m}" for m in missing], ""]
    if assumptions:
        lines += ["## Assumptions", *[f"- {a}" for a in assumptions], ""]
    if chk.removed:
        lines += ["## Not shown: could not verify",
                  "_These lines held a date, id, amount or measurement that is not in the cited evidence._",
                  *claims.describe(chk.removed), ""]
    uniq = {(e["type"], e["id"], e.get("page"), e.get("quote")): e for e in evidence}
    lines += ["## Evidence", *[_evidence_line(e) for e in uniq.values()]]

    report = "\n".join(lines)
    note = f", {len(chk.removed)} line(s) not shown (could not verify)" if chk.removed else ""
    return SpecialistResult(
        summary=f"Final report prepared: {len(done)} of {len(steps)} steps completed, "
                f"{len(uniq)} evidence references{note}.",
        evidence=list(uniq.values()),
        # needs_human + unverified_claims reach the confidence score through the verifier's report check
        data={"report_markdown": report, "claims_checked": chk.checked,
              "unverified_claims": [r.as_dict() for r in chk.removed], "needs_human": bool(chk.removed)},
    )

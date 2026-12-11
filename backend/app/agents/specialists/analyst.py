"""Analyst Agent - takes the jobs no fixed skill was built for (Phase 2).

The other specialists each run a pre-written method. The Analyst instead runs
the agent loop (app/agents/loop.py): an AI model decides which read tools to call,
looks at the results and works the answer out. That is what lets Amber answer a
new kind of question ("which POs have no delivery record?") without new code.

It needs a real AI model. Without one it says so - it never guesses.
"""
from app.agents.loop import run_agent_loop, run_rules_analysis
from app.agents.specialists.base import Specialist, ev
from app.agents.types import SpecialistResult, StepContext
from app.ai import get_provider


class AnalystAgent(Specialist):
    key = "analyst"
    name = "Analyst Agent"
    purpose = "Works out questions no fixed skill covers, step by step, using read-only tools (needs an AI model)."
    capabilities = ["Query any project table", "Cross-check records", "Count days between dates",
                    "Ask for approval before any outside action"]

    def skill_check_record_coverage(self, ctx: StepContext) -> SpecialistResult:
        """'Which A has no B': counted from the records, no model needed. Lists the matches AND counts the others."""
        from app.services.coverage import coverage

        p = ctx.params
        res = coverage(ctx.db, ctx.project_id, p["subject"], p["related"], p.get("mode") or "without")
        rows = res["matching"]
        shown = ", ".join(r["ref"] for r in rows[:12]) + (f" and {len(rows) - 12} more" if len(rows) > 12 else "")
        no_b = f"no {res['related_label']}" if res["mode"] == "without" else f"a {res['related_label']}"
        return SpecialistResult(
            summary=res["summary"] + (f" They are: {shown}." if rows else ""),
            findings=[{"label": f"{r['ref']} {r['label']}".strip(),
                       "detail": (f"{r['vendor']}: " if r.get("vendor") else "") + f"has {no_b}"} for r in rows],
            evidence=[ev(r["type"], r["id"], f"{r['ref']} {r['label']}".strip(), "Project records") for r in rows],
            assumptions=[res["rule"]],
            data={"result_ids": [r["id"] for r in rows], "matching": rows, "others": res["others"],
                  "total": res["total"], "subject": res["subject"], "related": res["related"], "mode": res["mode"],
                  "other_ids": [r["id"] for r in res["rows_other"]]},
        )

    def skill_locate_document(self, ctx: StepContext) -> SpecialistResult:
        """A quotation named in the request but not attached. Several candidates: one question listing them (the
        engine asks it because the result says the request is ambiguous). None: said plainly, nothing is guessed."""
        from app.services.packages import locate_question, named_documents

        found = named_documents(ctx.db, ctx.project_id, ctx.job.instruction)
        if found is None:
            return SpecialistResult(
                status="partial", summary="The request does not point at a particular document, so none was chosen.",
                missing_information=["Which document to read"], data={"matches": [], "on_file": []})
        ms, on_file = found["matches"], found["on_file"]
        question = locate_question(found)
        if ms:
            return SpecialistResult(
                status="partial", summary="Stopped without choosing, because more than one document could be the one "
                                          "you named. " + question,
                missing_information=[f"Which document '{found['phrase']}' refers to"],
                recommendations=["Send the request again naming one of: "
                                 + "; ".join(d["title"] for d in ms[:6])],
                data={"matches": ms, "on_file": on_file, "needs_human": True, "question": question,
                      "ambiguity": {"phrase": found["phrase"], "count": len(ms),
                                    "options": [d["title"] for d in ms[:6]], "question": question}})
        return SpecialistResult(
            status="partial", summary=question,
            missing_information=[f"A quotation matching '{found['phrase']}' in the project documents"],
            recommendations=["Upload the quotation, or attach it to the request, and ask again."],
            data={"matches": [], "on_file": on_file})

    def skill_investigate(self, ctx: StepContext) -> SpecialistResult:
        provider, note = get_provider(ctx.db)
        if provider.is_deterministic:
            if ctx.tools is not None:  # no AI model: run the general rule-based checks and say what they cannot do
                return run_rules_analysis(ctx, "An AI model would be needed for anything beyond these checks: add an "
                                               "API key in backend/.env and choose it in Settings"
                                               + (f" ({note})." if note else "."))
            return SpecialistResult(
                summary="This question needs an AI model, and none is available - so Amber did not guess.",
                missing_information=["An AI model: add an API key in backend/.env and choose it in Settings"
                                     + (f" ({note})" if note else "")],
                data={"needs_human": True, "answer": ""})
        return run_agent_loop(ctx, provider)

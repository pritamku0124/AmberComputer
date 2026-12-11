"""How sure is Amber about a result? Computed from facts, never typed in by a specialist.

Start at BASE (Amber never claims certainty) and multiply by one named factor per thing
that should lower trust. Every factor becomes a reason the user can read:

    {"signal": "missing", "effect": 0.86, "detail": "2 pieces of information are missing ..."}

The factors are deliberately simple and few, so a person can check the arithmetic.
`eval/calibration.py` checks that the resulting levels mean something (sure answers are
right more often than unsure ones).
"""
from app.agents.types import SpecialistResult

BASE = 0.95
HIGH, MEDIUM = 0.8, 0.6  # level labels only; the "ask a person" threshold is a Setting
STALE_AFTER_DAYS = 3
EVIDENCE_CHECK = "Findings are backed by evidence"  # the verifier's rule (it knows which skills may skip it)


def level(score: float) -> str:
    return "high" if score >= HIGH else "medium" if score >= MEDIUM else "low"


def _unknown_share(data: dict) -> tuple[int, int]:
    checks = [c for q in data.get("comparison") or [] for c in q.get("checks", [])]
    return sum(1 for c in checks if c.get("result") == "unknown"), len(checks)


def assess(result: SpecialistResult, verification: dict | None = None, inputs_age_days: int = 0) -> dict:
    """{"score", "level", "reasons": [{signal, effect, detail}]} for one specialist result."""
    data = result.data or {}
    reasons: list[dict] = []
    # A disclosure is a plain statement of how the result was worked out (the calendar used, a review time that is
    # not stated). The person still reads it in the report, but it is not doubt about the result, so it lowers nothing.
    disclosed = {d for d in data.get("disclosures") or [] if isinstance(d, str)}
    missing_info = [m for m in result.missing_information if m not in disclosed]
    assumptions = [a for a in result.assumptions if a not in disclosed]

    def lower(signal: str, factor: float, detail: str) -> None:
        reasons.append({"signal": signal, "effect": round(factor, 3), "detail": detail})

    unreadable = data.get("unreadable") or []
    if unreadable:
        lower("unreadable", 0.6 ** min(len(unreadable), 2),
              f"Amber could not read {', '.join(unreadable)} (no text - it may be a scan).")
    if result.status == "partial":
        lower("partial", 0.7, "The task was only partly completed.")
    if missing_info:
        n = len(missing_info)
        lower("missing", max(0.7, 0.93 ** n),
              f"{n} piece(s) of information are missing: " + "; ".join(missing_info[:3]))
    new_src = int(data.get("source_conflicts_new") or 0)  # sources that disagree on a value this step relies on
    if new_src:
        # Amber asks before going on, unless this step is itself the person's approval (it then carries the warning)
        lower("source_conflict", 0.75 if data.get("source_conflicts_gated") else 0.55,
              f"{new_src} disagreement(s) between sources: " + "; ".join(result.conflicts[-new_src:][:2]))
    other = len(result.conflicts) - min(new_src, len(result.conflicts))
    if other > 0:
        lower("conflict", max(0.5, 0.75 ** other), f"{other} source(s) disagree: " + "; ".join(result.conflicts[:2]))
    amb = data.get("ambiguity")
    if isinstance(amb, dict) and (amb.get("count") or 0) > 1:  # "the pumps" matched several records: ask, never guess
        lower("ambiguous_request", 0.5, f"The request matches {amb['count']} different records ({amb.get('phrase', '')}).")
    uncertain = data.get("uncertain_items") or 0
    if uncertain:  # the vendor was vague - Amber read it correctly and did not apply it, so one flat factor
        lower("uncertain_reading", 0.9, f"{uncertain} date(s) in the replies are vague or conditional.")
    elif data.get("needs_human") and not result.conflicts and not unreadable:  # count each fact once
        lower("needs_human", 0.9, "Part of this result needs a person's judgement.")
    if assumptions:
        n = len(assumptions)
        lower("assumptions", max(0.85, 0.97 ** n),
              f"The result rests on {n} assumption(s) nobody has confirmed, e.g. \"{assumptions[0][:120]}\"")
    checks = (verification or {}).get("checks", [])
    evidence_check = next((c for c in checks if c.get("check") == EVIDENCE_CHECK), None)
    unsourced = (not evidence_check["passed"]) if evidence_check else bool(result.findings and not result.evidence)
    if unsourced:
        lower("unsourced", 0.75, "The findings are not linked to any source record or document.")
    unknown, total = _unknown_share(data)
    if total and unknown:
        u = unknown / total
        lower("unknown_checks", 1 - 0.4 * u, f"{unknown} of {total} requirement checks could not be decided.")
    dropped = data.get("dropped_citations") or []
    if dropped:
        lower("dropped_citations", 0.7 ** min(len(dropped), 3),
              f"{len(dropped)} cited source(s) did not exist and were removed.")
    if data.get("tool_calls") == 0:
        lower("no_records", 0.5, "The answer was given without reading any project record.")
    warnings = [c for c in checks if not c.get("passed") and c.get("check") != EVIDENCE_CHECK]  # counted once
    if warnings:
        lower("verification", 0.9 ** min(len(warnings), 2),
              "Amber's own checks raised a warning: " + "; ".join(c.get("detail", "") for c in warnings[:2]))
    if inputs_age_days > STALE_AFTER_DAYS:
        lower("stale", 0.9, f"The information used is {inputs_age_days} days old.")
    mc = data.get("model_confidence")
    if isinstance(mc, (int, float)):
        mc = min(1.0, max(0.0, float(mc)))
        lower("model", 0.6 + 0.4 * mc, f"The AI model rated its own answer {mc:.0%} (counted only a little).")

    score = BASE
    for r in reasons:
        score *= r["effect"]
    score = round(score, 3)
    return {"score": score, "level": level(score), "reasons": reasons}

"""Glue between a specialist step and the model reader (app/ai/reader.py): read one bid with the model when model
mode is on, merge it with the rules reading, log what happened. Model mode off (the default) = no call, no change."""
from datetime import date

from app.ai.reader import cost_line, read_bid_values, reader_llm, reconcile_bid
from app.services.journal import log_activity


def apply_model_reader(ctx, text: str, terms: dict, who: str, today: date) -> tuple[list[str], dict | None]:
    """-> (conflicts to report, the account of the reading or None when model mode is off).
    `terms` (the rules reading from extract_bid) is updated in place: model-only values are filled in and marked,
    a disputed field stays as the rules read it and is marked disputed."""
    llm = reader_llm()
    if llm is None or not (text or "").strip():
        return [], None
    account = reconcile_bid(terms, read_bid_values(llm, text, today))
    states = [f["status"] for f in account["fields"].values()]
    if account["error"]:
        log_activity(ctx.db, job_id=ctx.job.id, step_id=ctx.step.id, category="error", status="info",
                     specialist="procurement", action=f"Model reader unavailable for {who}: the rules reading stands",
                     error_details=account["error"])
    else:
        log_activity(ctx.db, job_id=ctx.job.id, step_id=ctx.step.id, category="verify", specialist="procurement",
                     action=f"Two readers on {who}: {states.count('agreed')} agreed, {states.count('disputed')} "
                            f"disputed, {states.count('model_only')} only the model, {states.count('rules_only')} only "
                            f"the rules; {len(account['dropped'])} model value(s) dropped as unverified",
                     output_summary="; ".join(f"{d['field']}: {d['reason']}" for d in account["dropped"])[:400])
    return [f"{who}: {d} Not decided: a person has to confirm which is right." for d in account["disputed"]], account


def sync_row(row: dict, terms: dict) -> None:
    """A quotation row that is missing a figure takes the one the model read (and the code verified). A figure the
    rules already put in the row is never overwritten."""
    price, lead, validity = terms.get("price"), terms.get("lead_time"), terms.get("validity")
    if row.get("amount") is None and price and price.get("read_by") == "model" and not price.get("unclear"):
        row["amount"], row["currency"] = price["amount"], price["currency"]
    if row.get("lead_time_weeks") is None and lead and lead.get("read_by") == "model" and not lead.get("unclear"):
        row["lead_time_weeks"] = lead["weeks"]
    if not row.get("valid_until") and validity and validity.get("valid_until_read_by") == "model":
        row["valid_until"] = validity["valid_until"]


def reader_summary(accounts: list[dict]) -> tuple[dict | None, str | None]:
    """(data block for the step result, the one cost sentence for the report) over every bid read in this step."""
    if not accounts:
        return None, None
    from app.ai.reader import sum_cost

    total = sum_cost(accounts)
    block = {"mode": "model" if any(a["mode"] == "model" for a in accounts) else "rules", "cost": total,
             "documents": len(accounts), "disputed": sum(len(a["disputed"]) for a in accounts),
             "dropped": sum(len(a["dropped"]) for a in accounts)}
    model = next((a["model"] for a in accounts if a.get("model")), "")
    return block, cost_line({"model": model, "cost": total})

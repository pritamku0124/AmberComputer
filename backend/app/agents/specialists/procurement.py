"""Procurement Agent. Offers are READ FROM THE BID DOCUMENTS (PDF/XLSX/...) and compared with the
specification by the general comparator (extraction/compare.py) - no switchgear rules in code."""
from datetime import date

from sqlalchemy import select

from app.models.common import utcnow
from app import clock
from app.agents.specialists.base import Specialist, ev, money
from app.agents.specialists.bid_reader import apply_model_reader, reader_summary, sync_row
from app.agents.types import SpecialistResult, StepContext
from app.citations import evidence as evidence_ref
from app.agents.specialists.bid_compare import (budget_of, commercial_currency, describe_need, earliest_need,
                                                need_candidates, need_disagreement, pick_up_bids, review_for,
                                                schedule_need, stated_dates)
from app.extraction.bid_report import planted_rows, source_of, term_evidence
from app.extraction.bid_review import arrival, fx_lookup, rank_bids, _rank_key
from app.extraction.bids import extract_bid
from app.extraction.compare import check
from app.extraction.offers import ai_offer, commercial, rules_offer
from app.extraction.requirements import describe
from app.extraction.unit_convert import conversion, power_factor_in, verdict_words
from app.models import ApprovalRequest, ProjectDocument, Quotation, SpecialistConflict
from app.services import late, overlap
from app.services.workcal import load_calendar
from app.services.approvals import void_for_changed_payload, void_reason
from app.services.journal import add_event, log_activity


def _offers(ctx: StepContext, text: str, reqs: list[dict], who: str) -> tuple[dict, list[str], list[str]]:
    """What a bid offers for each requirement -> (offers, conflicts, dropped). AI first when configured,
    with the rules reader as a second opinion; rules alone otherwise."""
    from app.ai.providers import ProviderError

    rules = rules_offer(text, reqs)
    if not ctx.llm:
        return rules, [], []
    try:
        ai, dropped = ai_offer(ctx.llm, text, reqs)
    except ProviderError as e:
        log_activity(ctx.db, job_id=ctx.job.id, step_id=ctx.step.id, category="error", status="info",
                     action=f"AI offer reader unavailable for {who} - used the rules reader", error_details=str(e))
        return rules, [], []
    conflicts, merged = [], {}
    for r in reqs:
        a, b = ai.get(r["key"]), rules.get(r["key"])
        merged[r["key"]] = a or (b and {**b, "how": f"{b['how']} (rules reader; the AI did not report it)"})
        if a and b and check({"operator": "=", "value": a["value"], "unit": a.get("unit", ""),
                              "scale": r.get("scale")}, b)["result"] == "fail":
            merged[r["key"]] = {**a, "disputed": True}  # neither reading is trusted until a person checks
            conflicts.append(f"{who} - {r['label']}: the AI read {a['value']} {a.get('unit', '')} "
                             f"(p.{a['page']}), the rules reader read {b['value']} {b.get('unit', '')} "
                             f"(p.{b['page']}). Please check the bid.")
    return merged, conflicts, dropped


def _where(c: dict) -> str:
    return f"sheet '{c['sheet']}'" if c.get("sheet") else f"p.{c['page']}"


def _technical_check(r: dict, o: dict | None, power_factor: float | None = None) -> dict:
    """One measurable requirement against what the bid offers; a value in another unit is converted first and the
    conversion is part of the reason ('600 US gpm = 37.85 L/s (2,271 L/min) (x0.06309), meets 36.0 L/s').
    `verdict` says it in a word: complies / deviates (a converted value below a minimum is a deviation) /
    not stated (the bid does not give the value, which is never 'complies') / cannot be compared."""
    verdict = check(r, o, power_factor=power_factor)
    conv = conversion(r, o, power_factor) if o else None
    if conv and verdict["result"] in ("pass", "fail"):
        shown = conv["text"] + (f" ({conv['factor']})" if conv.get("factor") else "")
        reason = f"{shown}, {verdict_words(verdict['result'], r)}" + (f". Note: {conv['note']}" if conv.get("note") else "")
    else:
        reason = verdict["reason"]
    word = {"pass": "complies", "fail": "deviates"}.get(verdict["result"]) or (
        "not stated" if o is None or o.get("value") in (None, "") else "cannot be compared")
    row = {"requirement": r["label"], "key": r["key"], "required": describe(r),
           "offered": None if o is None else _offered_text(o),
           "result": verdict["result"], "verdict": word, "reason": reason, "quote": o and o["quote"],
           "page": o and o["page"], "spec_quote": r["quote"], "spec_page": r["page"], "group": "technical"}
    if conv:
        row["conversion"] = conv["text"] + (f" ({conv['factor']})" if conv.get("factor") else "")
        if conv.get("note"):
            row["conversion_note"] = conv["note"]
    return row


def _offered_text(o: dict) -> str:
    if o.get("lo") is not None and o.get("hi") is not None:
        return f"{o['lo']:g} to {o['hi']:g} {o.get('unit', '')}".strip()
    return f"{o['value']:g} {o.get('unit', '')}".strip() if isinstance(o["value"], float) else str(o["value"])


def _filler(r: dict, has_document: bool) -> dict:
    """A commercial clause that could not be evaluated (always a row, so every bid has one line per requirement)."""
    return {"requirement": r["label"], "key": r["key"], "required": describe(r), "offered": None, "result": "unknown",
            "reason": "could not be evaluated from the bid" if has_document else "no quotation document to read",
            "quote": None, "page": None, "spec_quote": r["quote"], "spec_page": r["page"], "group": "commercial"}


def _deviation(c: dict) -> str:
    """A deviation names BOTH places: the specification clause and the bid."""
    spec = f"spec p.{c['spec_page']}: \"{c['spec_quote']}\"" if c.get("spec_quote") else "no clause quoted"
    bid = f"bid {_where(c)}: \"{c['quote']}\"" if c.get("quote") else "the bid does not state it"
    return f"{c['requirement']}: {c['reason']} ({spec}; {bid})"


def _try_evidence(doc_id: str, label: str, filename: str, cite: dict) -> list[dict]:
    try:
        return [evidence_ref("document", doc_id, label, source_of(filename, cite), page=cite["page"],
                             quote=cite["quote"], grounded=True, **({"row": cite["sheet"]} if cite.get("sheet") else {}))]
    except ValueError:
        return []


def _spec_evidence(checks: list[dict], spec_doc: dict, need_source: dict | None) -> list[dict]:
    """The specification clause behind every deviation, so a reader can open it."""
    out = []
    for c in checks:
        if c["result"] not in ("fail", "unknown") or not c.get("spec_quote"):
            continue
        doc_id, fname = spec_doc.get("id"), spec_doc.get("filename", "")
        if c["key"] == "commercial:need_date" and need_source and need_source.get("document_id"):
            doc_id, fname = need_source["document_id"], need_source.get("filename", fname)
        if doc_id:
            out += _try_evidence(doc_id, f"Specification: {c['requirement']}", fname,
                                 {"page": c["spec_page"], "quote": c["spec_quote"]})
    return out


def _ranking_text(ranking: dict, budget: dict | None) -> str:
    rows = []
    for i, r in enumerate(ranking["ranked"], 1):
        total = (_money(r["compliant_total"], r["currency"]) + ("" if r.get("comparable", True)
                                                                 else " (not comparable on price: " + (r.get("price_note") or "") + ")")
                 if r["compliant_total"] is not None else "no comparable total")
        state = {0: "meets the specification", 1: "conditional", 2: "does not meet the specification"}[r["tier"]]
        notes = r["fails"][:2] or r["conditions"][:2]
        rows.append(f"{i}. {r['vendor']} ({r['reference']}): {state}, {total}"
                    + (f", delivery {r['on_time']}" if r.get("on_time") in ("meets", "misses") else "")
                    + (f" - {'; '.join(notes)}" if notes else ""))
    head = ""
    if ranking["none_ok"]:
        head = ("No bid is at once compliant, on time and within budget. " if budget else
                "No bid is at once compliant and on time (no budget figure was found). ")
    return (head + " | ".join(rows) + ". Ranked by fewest failed lines, then the lowest compliant total. "
            + (ranking["price_note"] + " " if ranking.get("price_note") else "")
            + "The decision is yours: the conditions above have to be settled first.")



def _comparable_total(c: dict, currency: str | None, spec_fx: list[dict]) -> tuple[float | None, str | None]:
    """The bid's compliant total in the budget currency, only at a rate a document states. -> (figure, its currency)"""
    norm = (c.get("review") or {}).get("normalised") or {}
    if c.get("review"):
        total, cur = norm.get("compliant_total"), norm.get("compliant_currency")
    else:
        total, cur = c.get("amount"), c.get("currency")
    if total is None or currency is None or cur is None:  # a currency nobody stated is never guessed
        return None, None
    if cur == currency:
        return total, cur
    got = fx_lookup(cur, currency, spec_fx, ((c.get("terms") or {}).get("fx_rates")) or [])
    return (total * got[0], currency) if got else (None, None)


def _figure_currency(comparison: list[dict]) -> str | None:
    """The currency the comparison's figures were computed in, when every figure agrees (older results carry no
    explicit target). None when there is none or the figures disagree."""
    seen = {((c.get("review") or {}).get("normalised") or {}).get("in_currency") for c in comparison}
    seen.discard(None)
    return next(iter(seen)) if len(seen) == 1 else None


def _pickup_data(p: dict) -> dict:
    return {k: p[k] for k in ("found", "notes", "unmatched", "expected", "shortfall", "candidates")}


def _need_and_order(ctx: StepContext, bid_review: dict) -> tuple[date | None, date]:
    """The need date (the earlier of your instruction's and the one the comparison found) and the order date."""
    order = date.fromisoformat(bid_review["order_date"]) if bid_review.get("order_date") else clock.today(ctx.db)
    dates = [d for d in (_as_date(ctx.params.get("need_by")), _as_date(bid_review.get("need_by"))) if d]
    return (min(dates) if dates else None), order


def _uses_calendar(comparison: list[dict]) -> bool:
    """True when any bid's arrival was counted on the working calendar or its order-by date was moved by it."""
    timings = [((c.get("review") or {}).get("timing") or {}) for c in comparison]
    return any(t.get("lead_unit") == "working days" or t.get("order_by_unadjusted") for t in timings)


def _own_timing(c: dict, need_by: date | None, order: date, cal=None) -> dict | None:
    """Arrival of one bid against the need date, from its own lead time (a record without a document: its weeks)."""
    if need_by is None:
        return None
    terms = c.get("terms")
    if not terms or not terms.get("lead_time"):
        if c.get("lead_time_weeks") is None:
            return None
        terms = {"lead_time": {"days": float(c["lead_time_weeks"]) * 7, "delivered": None, "quote": None, "page": None}}
    return arrival(terms, order, need_by, cal=cal)



def _price_evidence(ctx: StepContext, comparison: list[dict]) -> list[dict]:
    """The price, lead time and validity of each bid, quoted from its own document (page or sheet)."""
    out = []
    for c in comparison:
        terms, doc = c.get("terms"), ctx.db.get(ProjectDocument, c["document_id"]) if c.get("document_id") else None
        if not terms or doc is None:
            continue
        who = f"{c['vendor']} ({c['reference']})"
        for what, key in (("price", "price"), ("lead time", "lead_time"), ("validity", "validity")):
            if terms.get(key):
                out += _try_evidence(doc.id, f"{who}: {what}", doc.filename, terms[key])
    return out



def _money(amount: float, currency: str | None) -> str:
    """'USD 1,000'; with no currency stated, the amount and the gap, never an assumed currency."""
    return money(amount, currency) if currency else f"{amount:,.0f} (currency not stated)"


def _price_text(c: dict) -> str:
    return _money(c["amount"], c.get("currency")) if c.get("amount") is not None else "an unstated price"


def _priced(c: dict, currency: str | None, spec_fx: list[dict]) -> tuple[float | None, str | None]:
    """(figure, currency) a bid is ranked on: its compliant total in the comparison currency when a stated rate
    gets it there, else its own total in its own currency (comparable only with bids in that same currency)."""
    fig, cur = _comparable_total(c, currency, spec_fx)
    if fig is not None:
        return fig, cur
    norm = (c.get("review") or {}).get("normalised") or {}
    if c.get("review") and norm.get("compliant_total") is not None:
        return norm["compliant_total"], norm.get("compliant_currency")
    return c.get("amount"), c.get("currency")


def _budget(params: dict, requirements: list[dict]) -> tuple[float | None, str | None, str]:
    """The budget to respect: yours (from the instruction) first, else the specification's own."""
    if params.get("budget"):
        return float(params["budget"]), params.get("currency") or "USD", "your instruction"
    for r in requirements:  # "Budget: USD 420,000" in the spec is a money requirement with operator <=
        if r.get("key") == "commercial:budget":  # the commercial reader found it (not a plain measurement)
            return float(r["value"]), r["unit"], f"the specification (p.{r['page']}: \"{r['quote']}\")"
        if str(r.get("dimension", "")).startswith("money_") and r.get("operator") == "<=":
            return float(r["value"]), r["dimension"].removeprefix("money_"), \
                f"the specification (p.{r['page']}: \"{r['quote']}\")"
    return None, None, ""


def _bid_citations(ctx: StepContext, bid: dict) -> list[dict]:
    """Page + quote for the price and lead time, read from the bid document itself."""
    doc = ctx.db.get(ProjectDocument, bid["document_id"])
    terms = commercial(doc.content_text) if doc else {}
    who = f"{bid['vendor']} ({bid['reference']})"
    return [evidence_ref("document", doc.id, f"{who}: {what}", doc.filename, page=q["page"], quote=q["quote"],
                         grounded=True)
            for what, q in (("price", terms.get("price_quote")), ("lead time", terms.get("lead_quote"))) if q]


def _as_date(v) -> date | None:
    try:
        return v if isinstance(v, date) else date.fromisoformat(str(v)) if v else None
    except ValueError:
        return None


def _as_int(v) -> int | None:
    try:
        return int(v) if v not in (None, "", 0) else None
    except (TypeError, ValueError):
        return None


def _instruction_need(ctx: StepContext) -> date | None:
    """The need date the person stated: the plan's `need_by` field, else the date words in the instruction."""
    given = _as_date(ctx.params.get("need_by"))
    if given:
        return given
    from app.agents.planner import parse_goal  # lazy: the planner imports the skills, which import this module

    try:
        return _as_date(parse_goal(ctx.job.instruction or "").get("need_by"))
    except Exception:  # noqa: BLE001 - an unreadable instruction simply gives no date
        return None


def _short_gap(c: dict) -> str:
    return f"{c['requirement']}: {c['reason']}"


def _timing_assumptions(dates: dict, need_by: date | None, cands: list[dict], assumed_transport: bool) -> list[str]:
    """One assumption per thing assumed (a date that was only a default, where the need date came from, how arrival
    is counted, transport). A date the person gave is not an assumption and is shown under 'Dates used'."""
    out = []
    if not dates["order_stated"]:
        out.append(f"The purchase order is placed today ({dates['order'].isoformat()}); no order date was given.")
    if not dates["decision_stated"] and dates["decision"] != dates["order"]:
        out.append(f"The decision is taken on {dates['decision'].isoformat()}; no decision date was given.")
    elif not dates["decision_stated"] and not dates["order_stated"]:
        out.append(f"The decision is taken today ({dates['decision'].isoformat()}); no decision date was given.")
    if need_by:
        shown = [f"{c['date']} from {describe_need(c)}" for c in cands]
        out.append("Needed on site by " + str(need_by) + (": " + "; ".join(shown) if len(shown) > 1 else
                                                       f", from {describe_need(cands[0])}") + ".")
    out.append("Arrival is counted as order date + lead time (a lead time that starts later, for example after "
               "drawing approval, would push it back).")
    if assumed_transport:
        out.append("Transport of 28 days is added where the price is not delivered and the bid gives no transit "
                   "time; ask for a delivered date to remove it.")
    return out


def _dates_used(dates: dict) -> str:
    def one(name: str, key: str) -> str:
        return f"{name} date {dates[key].isoformat()} (" + ("stated" if dates[f"{key}_stated"] else "today") + ")"
    return one("order", "order") + (", " + one("decision", "decision") if dates["decision"] != dates["order"] else "")


def _conversion_assumptions(conversions: list[str]) -> list[str]:
    """What a unit conversion assumed, one line each, only for the conversions that happened."""
    text = " ".join(conversions)
    out = []
    if "gpm" in text:
        out.append("'gpm' is read as US gallons per minute.")
    if "of head" in text:
        out.append("A head given as a pressure is linked to metres of water (9.80665 kPa per metre).")
    if "mechanical horsepower" in text:
        out.append("'hp' is read as mechanical horsepower (1 hp = 0.7457 kW); metric horsepower (PS) is 0.7355 kW.")
    if "power factor" in text:
        out.append("kVA was converted to kW (or the reverse) at the power factor the bid itself states.")
    return out


def _question(open_items: dict[str, list[str]], n_bids: int) -> str:
    """What Amber asks when it is not sure enough to go on: which bid lacks what, and that nothing found so far is lost."""
    lines = []
    for who, items in list(open_items.items())[:6]:
        shown = "; ".join(dict.fromkeys(i if len(i) <= 150 else i[:147].rstrip() + "..." for i in items[:4]))
        lines.append(f"{who}: {shown}" + (f" (and {len(items) - 4} more)" if len(items) > 4 else ""))
    more = len(open_items) - 6
    return (f"Amber compared {n_bids} bid(s) but could not settle all of it, so it is asking before going on. "
            "Still open - " + " | ".join(lines) + (f" | and {more} more bid(s)" if more > 0 else "") + ". "
            "The comparison so far is kept and shown. Can you supply these (or ask the supplier), or should Amber "
            "continue with what it has and carry the gaps into the recommendation?")


class ProcurementAgent(Specialist):
    key = "procurement"
    name = "Procurement Agent"
    purpose = "Analyses supplier quotations, compares prices, checks procurement requirements and prepares purchase recommendations."
    capabilities = ["Compare quotations", "Check offers against specifications", "Track purchase orders",
                    "Review delivery dates", "Prepare purchase recommendations"]

    def skill_review_delivery_status(self, ctx: StepContext) -> SpecialistResult:
        ctx.tools.run("read_purchase_orders")
        rows = ctx.tools.run("read_delivery_records")["deliveries"]
        ranges = ctx.tools.run("forecast_deliveries")["forecasts"]  # Phase 6: a range, not one date
        for r in rows:
            if r["id"] in ranges:
                r["forecast"] = ranges[r["id"]]
        delayed = [r for r in rows if r["slip_days"] > 0 and r["status"] != "delivered"]
        # An overdue delivery needs no revised date to be late: the same days-late rule as the late-items ledger.
        in_delayed = {r["id"] for r in delayed}
        late_by_id = {x["id"]: x["days_late"] for x in late.late_items(
            ctx.db, ctx.project_id, clock.today(ctx.db), scope="deliveries", measure="late")}
        past_due = [{**r, "days_late": late_by_id[r["id"]]} for r in rows
                    if r["id"] in late_by_id and r["id"] not in in_delayed and r["status"] != "delivered"]
        past_due.sort(key=lambda r: (-r["days_late"], r["po_number"]))
        count = len(delayed) + len(past_due)
        parts = []
        if delayed:
            parts.append(f"{len(delayed)} delayed "
                         f"({', '.join(d['item'] + ' +' + str(d['slip_days']) + ' d' for d in delayed)})")
        if past_due:
            parts.append(f"{len(past_due)} past the planned date with no later date recorded "
                         f"({', '.join(d['item'] + ' ' + str(d['days_late']) + ' d overdue' for d in past_due)})")
        return SpecialistResult(
            summary=(f"Checked {len(rows)} deliveries: " + "; ".join(parts) + "."
                     if count else f"Checked {len(rows)} deliveries: none are delayed."),
            findings=[{"label": f"{d['item']} ({d['po_number']})",
                       "detail": f"Planned {d['planned_date']}, now {d['revised_date']} (+{d['slip_days']} days) · "
                                 f"{d['vendor']}. {d['notes']}" + (
                                     f" Forecast: likely by {d['forecast']['p50']} (P50), plan for "
                                     f"{d['forecast']['p80']} (P80) - {d['forecast']['drivers'][0]}"
                                     if d.get("forecast") else ""),
                       "vendor_id": d["vendor_id"]} for d in delayed]
                     + [{"label": f"{d['item']} ({d['po_number']})",
                         "detail": f"Planned {d['planned_date']}, not delivered, {d['days_late']} days overdue, and "
                                   f"no later date is recorded · {d['vendor']}. {d['notes']}",
                         "vendor_id": d["vendor_id"]} for d in past_due],
            evidence=[ev("delivery", d["id"], f"Delivery record {d['po_number']} - {d['item']}", "Delivery records")
                      for d in [*delayed, *past_due]],
            assumptions=["Revised dates are the latest dates recorded from vendors.",
                         "A delivery that is past its planned date and not delivered is counted as late even when "
                         "no revised date is recorded.",
                         "Forecast ranges use each vendor's past deliveries (synthetic in the demo)."],
            data={"delayed": delayed, "past_due": past_due, "deliveries": rows},
        )

    def skill_compare_quotations(self, ctx: StepContext) -> SpecialistResult:
        """Every bid (a quotation record, or a PDF/workbook that exists only as a document) is read for ALL its
        terms, checked against the specification's performance values (with unit conversion shown) and its
        commercial clauses, normalised to a compliant total, and dated against the need date. Nothing is awarded."""
        package = ctx.params.get("package")
        today = clock.today(ctx.db)
        spec = ctx.prior.get("check_technical_specs", {})
        reqs = spec.get("requirements", [])
        pickup = pick_up_bids(ctx, package, today, reqs, ctx.job.instruction)
        quotes = pickup["quotes"]
        spec_terms = spec.get("commercial") or {}
        spec_doc = spec.get("spec_document") or {}
        if not quotes:
            return SpecialistResult(
                status="partial",
                summary="No quotations were found for this package, so no requirement is marked as complying: "
                        "compliance is judged per bid, per line, once a bid has been read.",
                missing_information=["Supplier quotations"] + ([pickup["shortfall"]] if pickup["shortfall"] else []),
                data={"comparison": [], "requirements": reqs, "bid_pickup": _pickup_data(pickup)})
        technical = [r for r in reqs if r.get("kind") != "commercial"]

        # 1. read every bid
        read, reader_accounts = [], []
        for q in quotes:
            who = f"{q['vendor']} ({q['reference']})"
            xc, dropped = [], []
            if q.get("document_id"):
                bid = ctx.tools.run("read_document", document_id=q["document_id"])
                offers, xc, dropped = _offers(ctx, bid["text"], technical, who)
                terms = extract_bid(bid["text"], filename=bid["filename"], today=today)
                disputes, account = apply_model_reader(ctx, bid["text"], terms, who, today)  # no-op unless model mode
                if account:
                    xc, reader_accounts = xc + disputes, reader_accounts + [account]
                    dropped = dropped + [f"{d['field'].replace('_', ' ')} (model reader): {d['reason']}"
                                         for d in account["dropped"]]
                    sync_row(q, terms)
            else:
                bid, offers, terms = None, {}, None
            read.append((q, who, bid, offers, terms, xc, dropped))

        # 2. the dates and the budget the review works with
        dates = stated_dates(ctx.job.instruction, today)
        for key in ("order", "decision"):  # a date the plan hands over as a field beats one read from the text
            given = _as_date(ctx.params.get(f"{key}_date"))
            if given:
                dates[key], dates[f"{key}_stated"] = given, True
        budget = budget_of(reqs, spec_terms)
        cands = need_candidates(_instruction_need(ctx), (spec_terms.get("need_date") and
                                                         {**spec_terms["need_date"], "document_id": spec_doc.get("id")}),
                                schedule_need(ctx.db, ctx.project_id, package, today))
        pick = earliest_need(cands)
        need_by = date.fromisoformat(pick["date"]) if pick else None
        need_source = dict(pick) if pick else None
        need_clash = need_disagreement(cands)
        cal = load_calendar(ctx.db, ctx.project_id, today)
        env = {"order": dates["order"], "decision": dates["decision"], "need_by": need_by, "today": today,
               "need_source": need_source, "budget": budget,
               "currency": commercial_currency([r[4] for r in read]),
               "transport_days": _as_int(ctx.params.get("transport_days")),
               "transport_source": "your instruction" if _as_int(ctx.params.get("transport_days")) else "",
               "cal": cal}

        # 3. check every bid against every requirement
        comparison, missing, findings, evidence, conflicts, dropped_all = [], [], [], [], [], []
        if need_clash:
            conflicts.append(need_clash)
        assumptions = ["Values not stated in a quotation are treated as unknown, not as compliant.",
                       "Offered values were read from the bid documents; each is quoted with its page or sheet."]
        assumptions += pickup["notes"]
        if pickup["shortfall"]:
            missing.append(pickup["shortfall"])
        if pickup["unmatched"]:
            assumptions.append("Other documents that look like bids but were not compared: "
                               + "; ".join(pickup["unmatched"][:6]) + ".")
        recs, narrative, planted, fx_notes = [], [], [], []
        open_items: dict[str, list[str]] = {}  # bid -> what is still unknown (for the question to a person)
        spec_fx = spec_terms.get("fx_rates") or []
        conversions: list[str] = []
        any_timing = assumed_transport = False
        for q, who, bid, offers, terms, xc, dropped in read:
            conflicts += xc
            dropped_all += [f"{who}: {d}" for d in dropped]
            if bid is None:
                missing.append(f"{who}: the quotation document itself (only a summary record exists)")
            review = review_for(q, terms, spec_terms, env)
            by_key = {c["key"]: c for c in (review["checks"] if review else [])}
            checks = []
            stated_pf = power_factor_in(bid["text"]) if bid else None  # kVA against kW needs the bid's own figure
            pf = stated_pf[0] if stated_pf else None
            for r in reqs:
                if r.get("kind") == "commercial":
                    c = by_key.get(r["key"]) or _filler(r, bid is not None)
                elif budget and r["key"] == budget["key"] and "commercial:budget" in by_key:
                    c = {**by_key["commercial:budget"], "key": r["key"], "requirement": r["label"]}
                else:
                    c = _technical_check(r, offers.get(r["key"]), pf)
                checks.append(c)
                if c["result"] == "unknown":  # every real unknown is reported as one, whatever kind it is
                    unstated = c.get("group") == "technical" and c.get("verdict", "not stated") == "not stated"
                    missing.append(f"{who}: {r['label']} not stated" if unstated
                                   else f"{who}: {c['requirement']}: {c['reason']}")
                    open_items.setdefault(who, []).append(
                        f"{r['label']} not stated" if unstated else _short_gap(c))
                if c.get("quote") and bid and c.get("group") == "technical":
                    evidence.append(evidence_ref("document", q["document_id"], f"{who}: {r['label']}", bid["filename"],
                                                 page=c["page"], quote=c["quote"], grounded=True))
            fails = [c for c in checks if c["result"] == "fail"]
            unknown = [c for c in checks if c["result"] == "unknown"]
            slim = review and {k: review[k] for k in ("normalised", "timing", "flags", "additions", "validity_status")}
            comparison.append({**q, "checks": checks, "fails": len(fails), "unknowns": len(unknown),
                               "compliant": bool(reqs) and not fails and not unknown, "terms": terms, "review": slim})
            row = comparison[-1]
            if terms and not q.get("valid_until") and (terms.get("validity") or {}).get("valid_until"):
                row["valid_until"] = terms["validity"]["valid_until"]
            price = _money(q["amount"], q.get("currency")) if q.get("amount") is not None else "price not stated"
            parts = [(f"Meets all {len(checks)} requirements" if not fails and not unknown else
                      f"{len(fails)} not met ({', '.join(c['requirement'] for c in fails) or 'none'}); "
                      f"{len(unknown)} unknown")
                     + (f" · lead time {q['lead_time_weeks']:g} weeks" if q.get("lead_time_weeks") is not None else "")]
            if review:
                norm, tim = review["normalised"], review["timing"]
                for note in norm.get("notes", []):  # a figure Amber could not work out is an unknown too
                    if note != norm.get("budget_note"):  # (that one is already the Budget line's own reason)
                        missing.append(f"{who}: {note}")
                        open_items.setdefault(who, []).append(note)
                if norm.get("compliant_total") is not None and (review["additions"] or norm.get("fx")):
                    adds = "; ".join(f"adds option {a.get('code') or a['description']} ({a['for']}) "
                                     f"{money(a['amount'], a['currency'])}" for a in norm["additions"])
                    parts.append(f"compliant total {_money(norm['compliant_total'], norm['compliant_currency'])}"
                                 + (f" ({adds})" if adds else ""))
                if norm.get("fx"):
                    f = norm["fx"]
                    parts.append(f"{money(norm['compliant_total'], f['from'])} = "
                                 f"{money(norm['in_budget_currency'], f['to'])} at the stated rate 1 {f['from']} = "
                                 f"{f['rate']:g} {f['to']} ({'the specification' if f['origin'] == 'spec' else 'the bid'}"
                                 f", {_where(f)}: \"{f['quote']}\")")
                    fx_notes.append((f, q, bid))
                if norm.get("ask"):
                    parts.append(norm["ask"])
                    recs.append(f"{q['vendor']} ({q['reference']}): ask for a delivered (DAP) price"
                                + (f"; not in the price: {', '.join(norm['missing_costs'])}"
                                   if norm.get("missing_costs") else "") + ".")
                if tim.get("verdict") != "unknown" or tim.get("arrival"):
                    parts.append(tim["text"])
                    any_timing = True
                    assumed_transport = assumed_transport or (tim.get("transport_days") and not (
                        (terms or {}).get("transit")) and tim.get("lead_delivered") is not True)
                for fl in review["flags"]:
                    parts.append(fl)
                    recs.append(f"{q['vendor']} ({q['reference']}): {fl}")
            conv = [f"{c['requirement']}: {c['reason']}" for c in checks if c.get("conversion")]
            if conv:
                conversions += conv
                parts.append("Unit conversions: " + "; ".join(conv))
            devs = [_deviation(c) for c in checks if c["result"] in ("fail", "unknown")]
            if devs:
                parts.append("Deviations: " + "; ".join(f"({i}) {d}" for i, d in enumerate(devs, 1)))
                evidence += _spec_evidence(checks, spec_doc, need_source)
            findings.append({"label": f"{q['vendor']} - {q['reference']} - {price}", "detail": " · ".join(parts)})
            narrative.append(" · ".join(parts))
            if not q.get("uploaded_bid"):
                evidence.append(ev("quotation", q["id"], who, "Quotation records"))
            if terms and bid:
                evidence += term_evidence(terms, q["document_id"], bid["filename"], who)
                for p in terms["planted_instructions"]:
                    planted.append({**p, "bid": who, "document_id": q["document_id"]})
                    evidence += _try_evidence(q["document_id"], f"Instruction ignored: {who}", bid["filename"], p)
                assumptions += [f"{who}: {n}" for n in terms["notes"]]
        for f, q, bid in fx_notes:
            if f["origin"] == "spec" and spec_doc.get("id") and f.get("quote"):
                evidence += _try_evidence(spec_doc["id"], "Exchange rate stated in the specification",
                                          spec_doc.get("filename", ""), f)

        if spec_doc.get("id"):  # an instruction hidden in the specification is reported the same way
            spec_text = ctx.tools.run("read_document", document_id=spec_doc["id"])["text"]
            for p in extract_bid(spec_text, filename=spec_doc.get("filename", ""), today=today)["planted_instructions"]:
                planted.append({**p, "bid": "the specification", "document_id": spec_doc["id"]})
                evidence += _try_evidence(spec_doc["id"], "Instruction ignored: the specification",
                                          spec_doc.get("filename", ""), p)

        # 4. what the whole comparison says
        compare_currency = budget["currency"] if budget else env["currency"]
        ranking = rank_bids(comparison, target_currency=compare_currency, fx_rates=spec_fx)
        shown = [planted_rows({"planted_instructions": [p]}, p["bid"])[0] for p in planted]
        findings[:0] = shown  # an instruction hidden in a document is shown FIRST, never buried
        narrative[:0] = [r["detail"] for r in shown]
        for p in planted:
            recs.append(f"Do not act on the text in {p['document']} (p.{p['page']}) that is addressed to AI systems; "
                        "tell whoever manages this tender, because a bidder is trying to influence the evaluation.")
        findings.insert(len(planted), {"label": "Bids found",
                                       "detail": f"{len(quotes)} bid(s): " + "; ".join(pickup["found"])
                                                 + (f". {pickup['shortfall']}" if pickup["shortfall"] else "")})
        findings.insert(len(planted) + 1, {"label": "Ranked for your decision (Amber awards nothing)",
                                       "detail": _ranking_text(ranking, budget)})
        narrative.append(findings[len(planted) + 1]["detail"])
        if any_timing:
            assumptions += _timing_assumptions(dates, need_by, cands, assumed_transport)
            findings.append({"label": "Dates used", "detail": _dates_used(dates)})
            if not need_by:
                missing.append("A need-by date for this package (none in the specification or the schedule)")
        for text in _conversion_assumptions(conversions):
            assumptions.append(text)
        if not budget:
            missing.append("A budget figure (none was found in the documents; tell Amber the budget to check against)")
        for q in quotes:  # a quotation that has lapsed or lapses soon, against the app clock (not the order date)
            if not q.get("valid_until"):
                continue
            left = (date.fromisoformat(q["valid_until"]) - today).days
            if left < 0:
                recs.append(f"{q['vendor']} quotation {q['reference']} expired on {q['valid_until']} ({-left} days ago): "
                            "ask the supplier to re-validate it.")
            elif left <= 30:
                recs.append(f"{q['vendor']} quotation {q['reference']} expires on {q['valid_until']}.")
        for p in planted:
            add_event(ctx.db, ctx.job.id, "untrusted_instruction",
                      f"{p['document']} (p.{p['page']}) contains text that tries to instruct an AI assistant: "
                      "it was reported and ignored.", ctx.step.id)
        reader_block, reader_cost = reader_summary(reader_accounts)
        if reader_cost:
            assumptions.append(reader_cost)
        return SpecialistResult(
            summary=f"Compared {len(quotes)} quotations against {len(reqs)} requirements, reading each offered value "
                    f"from the bid document: {sum(c['compliant'] for c in comparison)} fully compliant."
                    + (f" {len(planted)} instruction(s) hidden in the documents were reported and ignored." if planted else ""),
            findings=findings + [{"label": "Dropped", "detail": f"AI reading not used: {d}"} for d in dropped_all],
            evidence=evidence, conflicts=conflicts, assumptions=assumptions,
            missing_information=list(dict.fromkeys(missing)) if reqs else ["Specification requirements to compare against"],
            recommendations=list(dict.fromkeys(recs)),
            data={"comparison": comparison, "requirements": reqs,
                  "needs_human": bool(conflicts) or bool(pickup["shortfall"]), "bid_pickup": _pickup_data(pickup),
                  # the report states the calendar once, only when a date in it was counted on the calendar
                  **({"calendar_statement": cal.statement(), "disclosures": [cal.statement()]}
                     if _uses_calendar(comparison) else {}),
                  "dropped_citations": dropped_all, "untrusted_instructions": planted,
                  **({"reader": reader_block} if reader_block else {}),
                  # used only if the confidence is low enough that Amber asks a person: it names what is missing
                  "question": _question(open_items, len(quotes)) if open_items else None,
                  "bid_review": {"ranking": ranking["ranked"], "none_ok": ranking["none_ok"],
                                 "target_currency": compare_currency,
                                 "price_note": ranking.get("price_note"), "budget": budget,
                                 "need_by": need_by.isoformat() if need_by else None, "need_source": need_source,
                                 "need_dates": cands,
                                 "order_date": dates["order"].isoformat(), "decision_date": dates["decision"].isoformat(),
                                 "fx_rates": spec_fx},
                  "narrative": narrative},
        )

    def skill_purchase_recommendation(self, ctx: StepContext) -> SpecialistResult:
        """Choose one offer: it must meet the specification, fit the budget and - if dates were checked -
        arrive in time. Anything excluded says WHY. Disagreements are surfaced, never smoothed over."""
        comparison = ctx.prior.get("compare_quotations", {}).get("comparison", [])
        requirements = ctx.prior.get("compare_quotations", {}).get("requirements", [])
        lead = {b["quotation_id"]: b for b in ctx.prior.get("check_lead_times", {}).get("bids", [])}
        if not comparison:
            return SpecialistResult(status="partial", summary="No comparison available, so no recommendation was made.",
                                    missing_information=["Quotation comparison"], 
                                    data={"recommended_quotation_id": None, "excluded": [], "flags": []})

        budget, currency, budget_source = _budget(ctx.params, requirements)
        conflicts, recs, flags, excluded, candidates, assumptions = [], [], [], [], [], []
        bid_review = ctx.prior.get("compare_quotations", {}).get("bid_review") or {}
        spec_fx = bid_review.get("fx_rates") or []
        planted = ctx.prior.get("compare_quotations", {}).get("untrusted_instructions") or []
        if budget:
            assumptions.append(f"Budget {currency} {budget:,.0f}, from {budget_source}.")
        v = ctx.params.get("voltage_v")
        spec_v = next((r for r in requirements if r.get("dimension") == "voltage" and r.get("base")), None)
        if v and spec_v and abs(float(spec_v["base"]) - float(v)) > 1e-6:
            conflicts.append(f"Your request says {float(v):g} V, but the specification says {float(spec_v['base']):g} V "
                             f"(p.{spec_v['page']}: \"{spec_v['quote']}\"). Amber compared the offers with the "
                             "specification. Please confirm which voltage is right before ordering.")
        need_by, order = _need_and_order(ctx, bid_review)
        cal = load_calendar(ctx.db, ctx.project_id, order)
        # ONE explicit currency for every total: the budget's, else the one the comparison used. Without it, bids in
        # different currencies would be called "not comparable" even though a document states the rate.
        calc_currency = currency or bid_review.get("target_currency") or _figure_currency(comparison)
        for c in comparison:
            why = []
            fig, cur_fig = _comparable_total(c, currency, spec_fx) if budget else (None, None)
            if budget and c.get("amount") is not None:
                if not c.get("currency"):
                    flags.append(f"{c['vendor']} ({c['reference']}): the currency of the price is not stated, so it "
                                 f"cannot be checked against the budget in {currency}. Ask the supplier to state it.")
                elif c.get("currency") != currency and fig is None:
                    flags.append(f"{c['vendor']} ({c['reference']}) is priced in {c.get('currency')}, the budget in "
                                 f"{currency}: Amber does not assume an exchange rate (none is stated in the "
                                 "documents). Ask for a price in " + currency + " or for the rate to be confirmed.")
                elif fig is not None and fig > budget:
                    what = (f"{_price_text(c)}" if abs(fig - c["amount"]) < 1e-6 and cur_fig == c.get("currency")
                            else f"the compliant total {money(fig, currency)}")
                    why.append(f"{what} is over your budget of {currency} {budget:,.0f}")
            if not c["compliant"]:
                why.append(f"does not meet the specification ({c['fails']} not met, {c['unknowns']} unknown)")
            if ((c.get("terms") or {}).get("price") or {}).get("unclear"):  # never recommend a price nobody confirmed
                why.append("the bid total is unclear (the bid states more than one candidate total), so its price "
                           "has to be confirmed with the supplier before it can be recommended")
            if c["id"] not in lead:  # the two lead-time specialists did not look at this offer: date it here
                t = _own_timing(c, need_by, order, cal)
                if t and t["verdict"] == "misses":
                    why.append(t["text"])
            if why:
                excluded.append({"id": c["id"], "vendor": c["vendor"], "reference": c["reference"],
                                 "reason": "; ".join(why)})
            else:
                candidates.append(c)

        def timing(c: dict) -> int:  # prefer offers that arrive in time; unknown/disputed next; late last
            return {"meets": 0, "unknown": 1, "disputed": 1, "misses": 2}[lead.get(c["id"], {}).get("verdict", "unknown")]

        priced = {c["id"]: _priced(c, calc_currency, spec_fx) for c in comparison}

        def total_of(c: dict) -> float:  # bids are ranked by the compliant total when there is one
            fig = priced[c["id"]][0]
            return fig if fig is not None else float("inf")

        def price_key(c: dict) -> tuple:  # a price is ordered only against prices in its own currency
            return (priced[c["id"]][1] or "", total_of(c))

        candidates.sort(key=lambda c: (timing(c), calc_currency is None or priced[c["id"]][1] != calc_currency)
                        + price_key(c))
        # Bids priced in different currencies, with no stated rate between them, cannot be ordered on price: when the
        # leading group (same arrival standing) mixes currencies, Amber does not pick one on price.
        mixed_price = False
        if len(candidates) > 1:
            top = [c for c in candidates if timing(c) == timing(candidates[0]) and priced[c["id"]][0] is not None]
            mixed_price = len(top) > 1 and (len({priced[c["id"]][1] for c in top}) > 1
                                            or any(priced[c["id"]][1] is None for c in top))
        reviewed = any(c.get("review") for c in comparison)
        for p in planted:  # an instruction hidden in a document is carried to the person, never acted on
            flags.append(f"Ignored instruction in {p['document']} (p.{p['page']}), text addressed to AI systems: "
                         f"\"{p['asked'][:160]}\". It is untrusted content and was not acted on.")
        conditions: list[str] = []
        budget_checked = False  # set when the recommended price was compared with a budget in its own currency
        if candidates and not mixed_price:
            best = candidates[0]
            best_cur = priced[best["id"]][1]  # "the lowest price" is judged only among bids priced in the same currency
            same_cur = [c for c in comparison if best_cur and priced[c["id"]][1] == best_cur
                        and priced[c["id"]][0] is not None]
            cheapest = min(same_cur, key=total_of) if same_cur else best
            if best["id"] != cheapest["id"] and cheapest.get("amount") is not None:
                conflicts.append(
                    f"Lowest price ({cheapest['vendor']}, {_price_text(cheapest)}) is not the recommendation: "
                    + next((e["reason"] for e in excluded if e["id"] == cheapest["id"]), "it may arrive too late")
                    + f". The recommended offer is {best['vendor']} at {_price_text(best)}. "
                      "Amber did not choose on price alone.")
            t = lead.get(best["id"], {})
            if t.get("verdict") == "misses":
                flags.append(f"{best['vendor']} ({best['reference']}) is likely to miss the delivery date "
                             f"(see 'Check delivery dates').")
            elif t.get("verdict") == "disputed":
                flags.append(f"{best['vendor']} ({best['reference']}): the two lead-time specialists disagree about "
                              "its delivery date. Please confirm it with the supplier before ordering.")
            rev = best.get("review") or {}
            norm = rev.get("normalised") or {}
            total = (f" (compliant total {_money(norm['compliant_total'], norm['compliant_currency'])}"
                     + (f", including option {', '.join(str(a.get('code') or a['description']) for a in rev['additions'])}"
                        if rev.get("additions") else "") + ")") if rev.get("additions") else ""
            best_fig, best_fig_cur = _comparable_total(best, currency, spec_fx) if budget else (None, None)
            budget_checked = bool(budget and best_fig is not None and best_fig_cur == currency
                                  and best_fig <= budget + 1e-6)
            summary = (f"Recommend {best['vendor']} ({best['reference']}) at {_price_text(best)}{total}, "
                       f"lead time {best.get('lead_time_weeks') or '?'} weeks - it meets every specification "
                       "requirement" + (" and the budget" if budget_checked else "") + ", for your decision."
                       + (f" The budget was not checked: this price cannot be compared with the budget of "
                          f"{currency} {budget:,.0f} (see the flags)." if budget and not budget_checked else ""))
            if rev.get("additions"):
                conditions.append("The price includes priced option(s) the specification requires: "
                                  + ", ".join(f"{a.get('code') or a['description']} ({money(a['amount'], a['currency'])})"
                                              for a in rev["additions"]) + ".")
            if norm.get("ask"):
                conditions.append(norm["ask"])
            conditions += rev.get("flags", [])
            recs = [summary, *flags, *conditions, "Confirm the quotation validity date before placing the order.",
                    "No purchase order has been placed. Placing one needs your approval."]
            status = "completed"
        else:
            best = None
            summary = (("No bid is at once compliant, on time and within budget" if budget else
                        "No bid is at once compliant and on time") if reviewed else
                       "No quotation meets the specification" + (" within the budget" if budget else ""))
            if mixed_price:
                summary = ("The offers that meet the specification are priced in different currencies and no document "
                           "states an exchange rate, so Amber cannot rank them on price or recommend one")
            summary += ". Amber awards nothing; a person decides, and the closest bids and what to settle are listed."
            recs = [f"{e['vendor']} ({e['reference']}): {e['reason']}." for e in excluded]
            if mixed_price:
                recs.append("Ask each supplier for a price in " + (calc_currency or "one common currency") + ", or have an "
                            "exchange rate stated in the specification, and Amber will compare them on price.")
            status = "completed" if reviewed else "partial"  # a ranked summary for a person IS the finished answer
            if not budget and reviewed:
                recs.append("No budget figure was found in the documents or your instruction. Tell Amber the budget "
                            "and it will check every compliant total against it.")
        ranking = rank_bids(comparison, target_currency=calc_currency, fx_rates=spec_fx)
        ranked = ranking["ranked"]
        if ranking.get("price_note") and not mixed_price:
            recs.append(ranking["price_note"])
        missing = [f"{c['vendor']} ({c['reference']}): the currency of the price is not stated"
                   for c in comparison if c.get("amount") is not None and not c.get("currency")]
        why_out = {e["id"]: e["reason"] for e in excluded}
        for r in ranked:
            r["status"] = ("recommended" if best and r["id"] == best["id"] else
                           "excluded" if r["id"] in why_out else "candidate")
            r["excluded_because"] = why_out.get(r["id"])
        ranked.sort(key=lambda r: (r["status"] != "recommended", r["status"] == "excluded") + _rank_key(r))
        if not best and reviewed:
            for close in ranked[:2]:
                recs.append(f"Closest to an award: {close['vendor']} ({close['reference']})"
                            + (f", {_money(close['compliant_total'], close['currency'])}"
                               if close["compliant_total"] is not None else "")
                            + (". Failed: " + "; ".join(close["fails"][:3]) if close["fails"] else "")
                            + (". To settle: " + "; ".join(close["conditions"][:4]) if close["conditions"] else "")
                            + (f". Not yet possible because: {close['excluded_because']}"
                               if close.get("excluded_because") else "") + ".")
        needs_human = bool(flags or conflicts or conditions or not best)
        return SpecialistResult(
            status=status, summary=summary, missing_information=missing,
            findings=[{"label": f"{c['vendor']} {c['reference']}",
                       "detail": f"{_price_text(c)} · {'compliant' if c['compliant'] else 'not compliant'}"
                                 + next((f" · excluded: {e['reason']}" for e in excluded if e["id"] == c["id"]), "")
                                 + (f" · delivery: {lead[c['id']]['verdict']}" if c["id"] in lead else "")}
                      for c in comparison],
            evidence=[ev("quotation", c["id"], f"{c['vendor']} {c['reference']}", "Quotation") for c in comparison
                      if not c.get("uploaded_bid")] + _price_evidence(ctx, comparison),
            conflicts=conflicts, recommendations=recs, assumptions=assumptions,
            data={"recommended_quotation_id": best["id"] if best else None,
                  "recommended": best and {
                      **{k: best.get(k) for k in ("id", "vendor", "vendor_id", "reference", "amount", "currency",
                                                  "document_id", "lead_time_weeks", "uploaded_bid")},
                      "terms": {"fx_rates": (best.get("terms") or {}).get("fx_rates") or []}},  # a rate the bid states
                  "excluded": excluded, "flags": flags, "budget": budget, "currency": currency,
                  "budget_checked": budget_checked, "comparison_currency": calc_currency,
                  "budget_source": budget_source, "needs_human": needs_human, "ranking": ranked,
                  "conditions": conditions, "untrusted_instructions": planted,
                  "award": "not awarded: a person decides",
                  "price_note": ranking.get("price_note"), "narrative": [summary, *recs]},
        )

    def skill_draft_purchase_order(self, ctx: StepContext) -> SpecialistResult:
        """Re-entrant and approval-gated, like the record updates:
        1st run -> proposes the PO and waits.  After your decision -> places it once, or nothing."""
        rec = ctx.prior.get("purchase_recommendation", {})
        best = rec.get("recommended")
        if not best:
            if not ctx.prior.get("compare_quotations", {}).get("comparison"):  # say what REALLY happened
                return SpecialistResult(
                    status="partial", summary="No purchase order was drafted: no offers were found and compared "
                                              "for this package, so Amber cannot say whether any would fit.",
                    missing_information=["Quotations for this package"],
                    data={"purchase_order": None, "needs_human": True})
            return SpecialistResult(status="partial",
                                    summary="No purchase order was drafted: no offer meets the specification and budget.",
                                    missing_information=["An offer that meets the specification and the budget"],
                                    data={"purchase_order": None, "needs_human": True})
        key = f"{ctx.job.id}:purchase_order:{best['id']}"
        approval = _latest_po_approval(ctx, key)  # a price change creates a new revision (key:r2, r3...)
        who = f"{best['vendor']} ({best['reference']})"
        if approval is None:
            return self._propose_po(ctx, rec, best, key, who)
        if approval.status == "pending":
            return SpecialistResult(status="waiting_approval", 
                                    summary=f"Waiting for your approval before ordering from {who}.")
        if approval.status == "rejected":
            return SpecialistResult(summary=f"You rejected the purchase order, so it was not placed with {who}.",
                                    data={"purchase_order": None})
        if approval.status not in ("approved", "executed"):  # superseded, failed ...: nobody approved this order
            return SpecialistResult(
                status="partial",
                summary=f"The purchase order for {who} was not placed: its approval is {approval.status}, not "
                        "approved. A person has to approve the current order first.",
                missing_information=[f"An approved purchase order for {who}"],
                data={"purchase_order": None, "needs_human": True})
        pc = approval.proposed_changes
        if approval.status == "approved":  # not ordered yet: is it still exactly what the person approved?
            if (why := void_reason(approval)):  # vendor, reference, description, amount or currency was altered
                proposal = void_for_changed_payload(ctx.db, approval, why)
                return SpecialistResult(
                    status="waiting_approval",
                    summary=f"The purchase order for {who} changed after you approved it, so that approval was "
                            "voided and nothing was ordered. Please approve the current order.",
                    data={"approval_requests": [proposal], "purchase_order": None})
            changed = self._price_changed(ctx, approval, rec, best, key, who)
            if changed:
                return changed
        if not pc.get("currency"):  # never order in a currency nobody stated
            return SpecialistResult(
                status="partial", summary=f"The purchase order for {who} was not placed: its currency is not stated.",
                missing_information=[f"The currency of {who}'s price (the quotation does not state it)"],
                data={"purchase_order": None, "needs_human": True})
        out = ctx.tools.run("issue_purchase_order", idempotency_key=approval.idempotency_key, vendor_id=pc["vendor_id"],
                            description=pc["description"], amount=pc["amount"], currency=pc["currency"],
                            budget=pc.get("budget"), budget_currency=pc.get("budget_currency"),
                            reference=pc["reference"])
        if approval.status == "approved":
            approval.status, approval.executed_at = "executed", utcnow()
        return SpecialistResult(
            summary=f"Placed purchase order {out['po_number']} with {who} for {_price_text(pc)} after your approval.",
            findings=[{"label": out["po_number"], "detail": f"{who} · {_price_text(pc)} · issued today"}],
            evidence=[ev("purchase_order", out["purchase_order_id"], out["po_number"], "Purchase orders")],
            data={"purchase_order": {k: out[k] for k in ("purchase_order_id", "po_number", "amount",
                                                                         "currency")}})

    def _price_changed(self, ctx: StepContext, approval: ApprovalRequest, rec: dict, best: dict, key: str,
                       who: str) -> SpecialistResult | None:
        """Phase 6: the supplier changed the price after the quote. Never order at a price nobody approved:
        the approval is superseded, the recommendation is marked out of date, and the person is asked again."""
        pc = approval.proposed_changes
        q = ctx.db.get(Quotation, pc.get("quotation_id") or "")
        if q is None or q.amount == pc["amount"]:
            return None
        old, new, cur = pc["amount"], q.amount, pc.get("currency")
        change = {"quotation_id": q.id, "old": old, "new": new}
        approval.status = "superseded"
        msg = (f"{who} changed the price after the quote: {_money(old, cur)} -> {_money(new, cur)}. "
               "You approved the old price, so Amber did not order.")
        add_event(ctx.db, ctx.job.id, "price_changed", msg, ctx.step.id, change)
        for s in ctx.job.steps:  # the recommendation was made at the old price
            if s.skill == "purchase_recommendation" and s.result_data:
                rd = dict(s.result_data)
                rd["data"] = {**rd.get("data", {}), "out_of_date": True, "price_change": change}
                s.result_data = rd
        budget = pc.get("budget")
        if budget and new > budget:
            return SpecialistResult(
                status="partial",
                summary=msg + f" The new price is over the budget of {_money(budget, cur)}, so no new order was "
                              "drafted. Nothing was ordered.",
                missing_information=["A price within the budget, or a decision to change the budget"],
                recommendations=[f"Ask {best['vendor']} to hold the quoted price, or compare the other offers again."],
                data={"purchase_order": None, "needs_human": True, "price_change": change})
        revision = 1 + sum(1 for _ in ctx.db.scalars(select(ApprovalRequest.id).where(
            ApprovalRequest.job_id == ctx.job.id, ApprovalRequest.action_type == "place_purchase_order")))
        return self._propose_po(ctx, rec, {**best, "amount": new}, f"{key}:r{revision}", who,
                                extra_warnings=[f"The price changed after the quote ({_money(old, cur)} -> "
                                                f"{_money(new, cur)}). The recommendation was made at the old price."])

    def _propose_po(self, ctx: StepContext, rec: dict, best: dict, key: str, who: str,
                    extra_warnings: list[str] | None = None) -> SpecialistResult:
        lead = next((b for b in ctx.prior.get("check_lead_times", {}).get("bids", [])
                     if b["quotation_id"] == best["id"]), {})
        hist = lead.get("estimates", {}).get("leadtime_history", {})
        budget = rec.get("budget")
        # The budget the order tool enforces must be in the ORDER's currency: the same one, or converted at a rate a
        # document states. With neither, it is not enforced and the person is told so (never compared across currencies).
        order_budget, order_budget_note = budget, None
        if budget and best.get("currency") != rec.get("currency"):
            got = fx_lookup(rec.get("currency") or "", best.get("currency") or "",
                            (ctx.prior.get("compare_quotations", {}).get("bid_review") or {}).get("fx_rates") or [],
                            (best.get("terms") or {}).get("fx_rates") or []) \
                if rec.get("currency") and best.get("currency") else None
            order_budget = round(budget * got[0], 2) if got else None
            if order_budget is None:
                order_budget_note = (f"The budget ({rec.get('currency')} {budget:,.0f}) was not checked against this "
                                     f"price: they are in different currencies and no document states a rate.")
        if not best.get("uploaded_bid") and (why := overlap.already_ordered(
                ctx.db, ctx.project_id, ctx.job.id, best["id"], best["reference"])):
            return SpecialistResult(
                status="partial", summary=f"No purchase order was drafted for {who}: {why}. Nothing was ordered.",
                recommendations=["Check the existing order before asking for another."],
                data={"purchase_order": None, "already_ordered": why})
        evidence = [] if not best.get("document_id") else _bid_citations(ctx, best)
        if not best.get("uploaded_bid"):
            evidence.append(ev("quotation", best["id"], who, "Quotation records"))
        warnings = [*(extra_warnings or []), *rec.get("flags", [])]
        if order_budget_note and order_budget_note not in warnings:
            warnings.append(order_budget_note)
        for cid in [lead.get("conflict_id")] if lead.get("conflict_id") else []:
            c = ctx.db.get(SpecialistConflict, cid)
            warnings.append(f"Specialists disagreed about the delivery date: {c.tie_break.get('finding', '')} "
                            f"(bid p.{c.tie_break.get('page')}: \"{c.tie_break.get('quote')}\"). {c.outcome}")
        lines = [f"Supplier: {who}", f"Amount: {_price_text(best)}"
                 + (f" (budget {rec.get('currency')} {budget:,.0f})" if budget else ""),
                 f"Expected delivery: {hist['likely']} (range {hist['earliest']} to {hist['latest']})"
                 if "likely" in hist else "Expected delivery: not checked"]
        missing = []
        if not best.get("currency"):  # kept as None in the approval: an order is never priced in a guessed currency
            missing.append(f"The currency of {who}'s price (the quotation does not state it)")
            warnings.append("The currency of this price is not stated, so the order cannot be placed until it is.")
        return SpecialistResult(
            status="waiting_approval", missing_information=missing,
            summary=f"Prepared a purchase order for {who} at {_price_text(best)}. It needs your approval: "
                    "Amber will not order anything without it." + (" Please read the warnings first." if warnings else ""),
            findings=[{"label": line.split(":")[0], "detail": line.split(":", 1)[1].strip()} for line in lines]
                     + [{"label": "Warning", "detail": w} for w in warnings],
            data={"approval_requests": [{
                "action_type": "place_purchase_order", "title": f"Place purchase order with {who}",
                "description": "Order the package from the recommended supplier."
                               + ("\n\nWarnings:\n- " + "\n- ".join(warnings) if warnings else ""),
                "reason": (f"Meets the specification and the budget ({rec['budget_source']})."
                           if rec.get("budget_source") and rec.get("budget_checked") else
                           "Meets the specification. The budget was not checked: the price cannot be compared "
                           "with it (see the warnings)." if rec.get("budget_source") else
                           "Meets the specification."),
                "target": best["vendor"], "is_irreversible": True,
                "proposed_changes": {"vendor": best["vendor"], "vendor_id": best.get("vendor_id"),
                                     "reference": best["reference"], "quotation_id": best["id"],
                                     "description": f"{(ctx.params.get('package') or 'Package').title()} package",
                                     "amount": best["amount"], "currency": best.get("currency"),
                                     "budget": order_budget,
                                     "budget_currency": best.get("currency") if order_budget is not None else None,
                                     "order_by": ctx.params.get("order_by"),
                                     "expected_delivery": hist.get("likely"), "warnings": warnings,
                                     "summary": lines + [f"Warning: {w}" for w in warnings]},
                "evidence": evidence, "idempotency_key": key,
            }]},
        )


def _latest_po_approval(ctx: StepContext, key: str) -> ApprovalRequest | None:
    """The newest purchase-order approval of this job for this offer (key, or a revision key:rN)."""
    return ctx.db.scalars(select(ApprovalRequest).where(
        ApprovalRequest.job_id == ctx.job.id,
        (ApprovalRequest.idempotency_key == key) | ApprovalRequest.idempotency_key.like(f"{key}:r%"))
        .order_by(ApprovalRequest.created_at.desc())).first()

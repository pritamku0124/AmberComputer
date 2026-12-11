"""Review of bids against a specification's commercial clauses.

Pure functions, no database: the Procurement Agent passes in what it read.

    spec_commercial(text)            -> the specification's commercial clauses, each with page and quote
    review_bid(bid, spec, ...)       -> commercial checks, a normalised (compliant) total, an arrival date
    rank_bids(rows, ...)             -> a ranked summary with conditions, for a person to decide

Rules (all general, nothing about one product or project):
  * a bid is compared with each clause of the specification, and a deviation names both places: the clause
    (page and quote) and the bid (page or sheet, and quote);
  * a required item that the bid excludes but prices as an option is ADDED to give a compliant total; an item
    the specification does not require is never added;
  * another currency is converted only at a rate a document states (and that rate is cited); otherwise one
    single figure cannot be given and Amber says what is missing;
  * a price that is not delivered (EXW, FCA, ...) is not a landed price: freight, insurance, duty and unloading
    are listed as missing and a delivered (DAP) price is suggested;
  * arrival = order date + lead time (+ transport if the price basis is not delivered); a bid that arrives after the
    need date is flagged, whatever its price;
  * nothing here awards anything: the ranking is a summary and its conditions for a person to decide.
"""
import re
from datetime import date, timedelta

from app.extraction.bids import (DELIVERED_TERMS, INCLUSION, _flat, _qty_time, _cite, find_money, fx_rates,
                                 incoterm_in, statements)
from app.services.workcal import WorkCalendar
from app.textdates import find_dates, fmt

DEFAULT_TRANSPORT_DAYS = 28  # an ASSUMPTION, always said out loud; a bid's own stated transit time wins
LANDED_ELEMENTS = (  # what a price that is not delivered still needs
    ("freight to site", r"freight|carriage|transport|shipping|haulage"),
    ("insurance in transit", r"insurance|cargo"),
    ("import duty and taxes", r"duty|duties|customs|tariff|\bvat\b|\btax"),
    ("unloading at site", r"unload|offload|crane|hoist"),
)
_COVERED_BY_BASIS = {  # which landed elements the Incoterm already puts in the price
    "DDP": {"freight to site", "insurance in transit", "import duty and taxes", "unloading at site"},
    "DAP": {"freight to site", "insurance in transit"}, "DPU": {"freight to site", "insurance in transit",
                                                                 "unloading at site"},
    "DAT": {"freight to site", "insurance in transit", "unloading at site"},
    "CIF": {"freight to site", "insurance in transit"}, "CIP": {"freight to site", "insurance in transit"},
    "CFR": {"freight to site"}, "CPT": {"freight to site"},
}
_STOP = {"the", "and", "for", "all", "any", "with", "shall", "must", "will", "are", "is", "be", "to", "of", "in", "on",
         "included", "include", "includes", "including", "price", "bid", "offer", "total", "set", "supply", "supplied",
         "required", "item", "items", "per", "each", "unit", "units", "work", "works", "provided", "by", "as", "a", "an",
         "their", "its", "this", "that", "from", "not", "than", "have", "has", "also", "complete", "full", "fully"}


# ---------------------------------------------------------------- word matching (for "is X included?")
def keywords(text: str) -> set[str]:
    """Key words of a phrase, singular, plus initials of 3-5 word runs ('variable frequency drive' -> 'vfd')."""
    toks = [t for t in re.findall(r"[a-z][a-z0-9]+", text.lower())]
    stems = [t[:-1] if t.endswith("s") and len(t) > 3 and not t.endswith("ss") else t for t in toks]
    words = {t for t in stems if t not in _STOP and len(t) > 2}
    for n in (3, 4, 5):
        for i in range(len(stems) - n + 1):
            words.add("".join(w[0] for w in stems[i:i + n]))
    return words


def same_thing(a: str, b: str) -> bool:
    """Do two phrases name the same item? (two key words in common, or the one key word the shorter one has)"""
    ka, kb = keywords(a), keywords(b)
    plain_a = {w for w in ka if len(w) > 3 or w in kb}
    common = ka & kb
    if not common:
        return False
    core = min(len([w for w in ka if len(w) > 3]), len([w for w in kb if len(w) > 3]))
    return len(common) >= min(2, max(core, 1)) or bool({w for w in common if len(w) == 3} & (ka | kb)
                                                      and any(len(w) == 3 for w in common))


# ---------------------------------------------------------------- the specification's commercial clauses
_NEED_CUE = re.compile(r"required\s+(?:on\s+site\s+)?(?:by|on|before)|on[- ]?site\s+(?:by|date|no\s+later)|"
                       r"need(?:ed)?\s+(?:date|by|on)|deliver(?:y|ed)?\s+(?:date\s+)?(?:required\s+)?(?:by|before)|"
                       r"no\s+later\s+than|not\s+later\s+than|latest\s+deliver|material\s+on\s+site|"
                       r"required\s+date|completion\s+of\s+deliver|to\s+be\s+(?:delivered|on\s+site)\s+by", re.I)
_BUDGET_CUE = re.compile(r"budget|ceiling|cost\s+limit|not\s+to\s+exceed|maximum\s+(?:contract|bid|total|price)|"
                         r"funds?\s+available|approved\s+amount", re.I)
_INCLUDE_REQ = re.compile(r"(?P<subj>[^.;]{3,160}?)\s+(?:shall|must|are\s+to|is\s+to|to)\s+be\s+(?:supplied\s+and\s+)?"
                          r"included(?:\s+in\s+(?:the\s+)?(?:bid|offer|tender|quoted|contract|base|lump[- ]?sum)?\s*"
                          r"(?:price|sum|total|scope|supply))?|"
                          r"(?:bid|offer|tender|contract|quoted)\s+price\s+(?:shall|must|is\s+to)\s+(?:include|cover)\s+"
                          r"(?P<obj>[^.;]{3,200})|"
                          r"(?:price|bid|offer)\s+shall\s+be\s+inclusive\s+of\s+(?P<obj2>[^.;]{3,200})", re.I)


def _clause_text(st: dict) -> str:
    return re.sub(r"^\s*\d+(?:\.\d+)*\s+", "", _flat(st)).strip()


def _need_date(sts: list[dict], today: date | None) -> dict | None:
    best = None
    for st in sts:
        text = _flat(st)
        if not _NEED_CUE.search(text):
            continue
        found = [f for f in find_dates(text, today or date(2000, 1, 1)) if f.has_year]
        if found:
            cand = {"date": found[0].value.isoformat(), "raw": found[0].raw, **_cite(st),
                    "on_site": bool(re.search(r"on[- ]?site", text, re.I))}
            if best is None or (cand["on_site"] and not best["on_site"]):
                best = cand
    return best


def spec_commercial(text: str, *, today: date | None = None) -> dict:
    """The commercial clauses of a specification: validity, retention, need date, delivery basis, budget,
    items that must be included in the price, and any exchange rate it states."""
    sts = statements(text)
    out: dict = {"validity": None, "retention": None, "need_date": _need_date(sts, today), "delivery_basis": None,
                 "budget": None, "inclusions": [], "fx_rates": fx_rates(sts)}
    for st in sts:
        t = _flat(st)
        if out["validity"] is None and re.search(r"\bvalid(?:ity)?\b", t, re.I) \
                and re.search(r"shall|must|not\s+less|minimum|at\s+least|remain", t, re.I):
            q = [x for x in _qty_time(t) if x["unit"].startswith(("day", "working", "calendar", "week", "month"))]
            if q:
                frm = re.search(r"\bfrom\s+[^.;,]{3,60}", t[q[0]["end"]:], re.I)
                out["validity"] = {"days": round(q[0]["days"]), "from": frm.group(0) if frm else "", **_cite(st)}
        if out["retention"] is None and re.search(r"retention", t, re.I):
            m = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|per\s*cent|percent)", t)
            if m:
                out["retention"] = {"percent": float(m.group(1)), **_cite(st)}
        if out["delivery_basis"] is None and re.search(r"deliver|incoterm|terms|basis|price", t, re.I):
            got = incoterm_in(t)
            if got and not got.get("from_words"):
                out["delivery_basis"] = {**got, **_cite(st)}
        if out["budget"] is None and _BUDGET_CUE.search(t):
            money = find_money(t)
            if money:
                out["budget"] = {"amount": money[0]["amount"], "currency": money[0]["currency"], **_cite(st)}
        m = _INCLUDE_REQ.search(_clause_text(st))
        if m and not re.search(r"\bnot\b", t, re.I):
            subject = m.group("subj") or m.group("obj") or m.group("obj2") or ""
            parts = [p.strip(" .:;-") for p in re.split(r",|\band\b", subject)] if (m.group("obj") or m.group("obj2")) \
                else [subject.strip(" .:;-")]
            for p in parts:
                p = re.sub(r"^(?:the|all|any)\s+", "", p, flags=re.I)
                if 2 < len(p) < 100:
                    out["inclusions"].append({"text": p[0].upper() + p[1:], **_cite(st)})
    return out


def _same_clause(a: str, b: str) -> bool:
    na, nb = re.sub(r"\W+", " ", a.lower()).strip(), re.sub(r"\W+", " ", b.lower()).strip()
    return bool(na and nb and (na in nb or nb in na))


def _pseudo(key: str, label: str, op: str, value, unit: str, text: str, cite: dict) -> dict:
    r = {"key": key, "label": label, "kind": "commercial", "dimension": "commercial", "operator": op, "value": value,
         "unit": unit, "quote": cite["quote"], "page": cite["page"], "base": None, "explicit_op": True,
         "words": sorted(keywords(label)), "source": "rules", "text": text}
    if cite.get("sheet"):
        r["sheet"] = cite["sheet"]
    return r


def commercial_requirements(spec: dict, reqs: list[dict]) -> list[dict]:
    """The requirements of a specification with its commercial clauses read properly: a bid-validity or retention
    clause the general reader took for a measurement is replaced by one that compares the right bid term, and the
    clauses it cannot express as a measurement (items to include, delivery terms, the need date) are added.
    Every added requirement carries the page and quote of its clause."""
    out = list(reqs)

    def supersede(cite: dict | None, dims: tuple[str, ...]) -> None:
        if not cite:
            return
        out[:] = [r for r in out if not (r.get("dimension") in dims and r.get("page") == cite["page"]
                                         and _same_clause(r["quote"], cite["quote"]))]

    v, rt, nd, db_ = spec.get("validity"), spec.get("retention"), spec.get("need_date"), spec.get("delivery_basis")
    if v:
        supersede(v, ("time",))
        out.append(_pseudo("commercial:validity", "Bid validity", ">=", float(v["days"]), "days",
                           f"at least {v['days']} days" + (f" {v['from']}" if v.get("from") else ""), v))
    if rt:
        supersede(rt, ("percent",))
        out.append(_pseudo("commercial:retention", "Retention", ">=", rt["percent"], "%",
                           f"retention of {rt['percent']:g}% (the bid must not propose less)", rt))
    if db_ and db_.get("delivered"):
        out.append(_pseudo("commercial:delivery_terms", "Delivery terms", "yes", db_["code"], "",
                           f"priced {db_['code']} (delivered to the site)", db_))
    for n, inc in enumerate(spec.get("inclusions", []), 1):
        out.append(_pseudo(f"commercial:include:{n}", f"Included in price: {inc['text']}", "yes", "included", "",
                           "included in the price", inc))
    bud = spec.get("budget")
    if bud and not any(str(r.get("dimension", "")).startswith("money_") and r.get("operator") == "<="
                       and _same_clause(r["quote"], bud["quote"]) for r in out):
        out.append(_pseudo("commercial:budget", "Budget", "<=", bud["amount"], bud["currency"],
                           f"at most {bud['currency']} {bud['amount']:,.0f}", bud))
    if nd:
        out.append(_pseudo("commercial:need_date", "Delivery date", "<=", nd["date"], "",
                           f"on site by {_fmt_date(nd['date'])}", nd))
    return out


# ---------------------------------------------------------------- exchange rates and landed cost
def fx_lookup(src: str, dst: str, *rate_lists: list[dict]) -> tuple[float, dict] | None:
    """A rate STATED in a document (first list wins), direct or inverse -> (rate src->dst, the cited statement)."""
    if src == dst:
        return 1.0, {}
    for rates in rate_lists:
        for r in rates or []:
            if r["from"] == src and r["to"] == dst:
                return r["rate"], r
            if r["from"] == dst and r["to"] == src and r["rate"]:
                return 1.0 / r["rate"], r
    return None


def landed_gaps(bid: dict) -> list[str]:
    """Cost elements a NOT-delivered price leaves out, minus those the bid says are included."""
    basis = bid.get("price_basis") or {}
    if basis.get("delivered"):
        return []
    covered = set(_COVERED_BY_BASIS.get(basis.get("code"), set()))
    inc = " ".join(i["quote"] for i in bid.get("inclusions", []))
    for name, rx in LANDED_ELEMENTS:
        if re.search(rf"(?:{rx})", inc, re.I):
            covered.add(name)
    return [name for name, _ in LANDED_ELEMENTS if name not in covered]


EXPIRING_DAYS = 14  # a quotation that lapses within this many days of today is called 'expiring'


def validity_status(val: dict | None, bid_date: date | None, today: date | None) -> dict:
    """Is the quotation still open on `today` (the app clock)? -> {state: valid|expiring|expired|unknown|none, until,
    days_left, text}. A validity in days with no bid date cannot be dated: that is said, not guessed."""
    if not val:
        return {"state": "none", "until": None, "days_left": None, "text": "the bid states no validity"}
    until = date.fromisoformat(val["valid_until"]) if val.get("valid_until") else None
    if until is None:
        return {"state": "unknown", "until": None, "days_left": None,
                "text": f"valid {val.get('days')} days, but the bid date is not stated, so the expiry date cannot be "
                        "worked out"}
    if today is None:
        return {"state": "unknown", "until": until.isoformat(), "days_left": None, "text": ""}
    left = (until - today).days
    basis = "" if not val.get("derived") else " (counted from the bid date)"
    if left < 0:
        return {"state": "expired", "until": until.isoformat(), "days_left": left,
                "text": f"The quotation expired on {_fmt_date(until.isoformat())}{basis}, {-left} days before today "
                        f"({_fmt_date(today.isoformat())}): ask the supplier to re-validate it before ordering."}
    if left <= EXPIRING_DAYS:
        return {"state": "expiring", "until": until.isoformat(), "days_left": left,
                "text": f"The quotation expires on {_fmt_date(until.isoformat())}{basis}, in {left} days "
                        f"(today is {_fmt_date(today.isoformat())}): order before then or ask for an extension."}
    return {"state": "valid", "until": until.isoformat(), "days_left": left,
            "text": f"valid to {_fmt_date(until.isoformat())}, {left} days from today"}


def price_flags(price: dict | None) -> list[str]:
    """What a person must confirm about the bid's price: an unclear total (with every candidate cited), or a total
    that Amber added up from line items because the bid states none."""
    if not price:
        return []
    if price.get("unclear"):
        shown = "; ".join(f"{c['currency']} {c['amount']:,.2f} ({'sheet ' + c['sheet'] if c.get('sheet') else 'p.' + str(c['page'])}: "
                          f"\"{c['quote'][:70]}\")" for c in (price.get("candidates") or [])[:4])
        return [f"The bid total is unclear: {shown or 'no labelled total'}. Amber used {price['currency']} "
                f"{price['amount']:,.2f} for now: confirm the real total with the supplier."]
    if price.get("method") == "sum_of_line_items":
        return [f"The bid states no total: {price['currency']} {price['amount']:,.2f} is the sum of "
                f"{len(price.get('line_items') or [])} line items. Confirm it, and whether tax or freight is extra."]
    return []


def _fmt_date(iso: str | None) -> str:
    return fmt(iso) if iso else "no date"


def _money(amount: float | None, cur: str | None) -> str:
    return "an unstated price" if amount is None else f"{cur or '?'} {amount:,.0f}"


# ---------------------------------------------------------------- one bid against the specification
def _row(label: str, key: str, required: str, offered: str | None, result: str, reason: str, bid_cite: dict | None,
        spec_cite: dict | None, **extra) -> dict:
    return {"requirement": label, "key": key, "required": required, "offered": offered, "result": result,
            "reason": reason, "quote": (bid_cite or {}).get("quote"), "page": (bid_cite or {}).get("page"),
            **({"sheet": bid_cite["sheet"]} if bid_cite and bid_cite.get("sheet") else {}),
            "spec_quote": (spec_cite or {}).get("quote"), "spec_page": (spec_cite or {}).get("page"),
            "group": "commercial", **extra}


def arrival(bid: dict, order: date, need_by: date | None, transport_days: int | None = None,
            transport_source: str = "", cal: WorkCalendar | None = None) -> dict:
    """Order date + lead time (+ transport when the price is not delivered) against the need date.
    With a project calendar `cal`: a lead time stated in working days is counted on it (weeks and calendar days stay
    calendar days, transport too), and the latest order date, if it falls on a day nobody works, moves to the working
    day before it and the text says so."""
    lead = bid.get("lead_time")
    if not lead:
        return {"verdict": "unknown", "text": "no lead time stated, so no arrival date can be worked out",
                "need_by": need_by.isoformat() if need_by else None}
    days = float(lead["days"])
    working = cal is not None and str(lead.get("unit") or "").startswith("working")
    ready = cal.add_working_days(order, round(days)) if working else order + timedelta(days=round(days))
    unit = "working days" if working else "days"
    delivered = lead.get("delivered")
    transit = (bid.get("transit") or {}).get("days")
    if delivered:
        extra, how = 0, "the lead time is to the site (delivered)"
    elif delivered is None and not transit and not transport_days:
        extra, how = 0, "the bid does not say whether the lead time is ex-works or delivered, so no transport was added"
    else:
        extra = int(transit or transport_days or DEFAULT_TRANSPORT_DAYS)
        src = "stated in the bid" if transit else (transport_source or "an assumption (not stated in any document)")
        how = f"{extra} days transport added: {src}"
    arrive = ready + timedelta(days=extra)
    out = {"order_date": order.isoformat(), "lead_days": round(days), "lead_unit": unit, "ready_date": ready.isoformat(),
           "transport_days": extra, "arrival": arrive.isoformat(), "lead_delivered": delivered, "how": how,
           "need_by": need_by.isoformat() if need_by else None, "verdict": "unknown", "days_late": None,
           "lead_quote": lead.get("quote"), "lead_page": lead.get("page")}
    if need_by is None:
        out["text"] = f"arrives {_fmt_date(out['arrival'])}; no need date is known to compare it with"
        return out
    latest_ready = need_by - timedelta(days=extra)
    latest_order = (cal.subtract_working_days(latest_ready, round(days)) if working
                    else latest_ready - timedelta(days=round(days)))  # the last day an order still arrives in time
    moved = ""
    if cal is not None and not cal.is_working(latest_order):  # nobody can place an order that day: the day before
        earlier = cal.last_working_day_of(latest_order - timedelta(days=30), latest_order)
        moved = (f" ({_fmt_date(latest_order.isoformat())} is not a working day on the project calendar, so the "
                 "order date moves to the working day before it)")
        out["order_by_unadjusted"] = latest_order.isoformat()
        latest_order = earlier
    out["order_by"] = latest_order.isoformat()
    by_text = (f" Latest order date to arrive on time: {_fmt_date(out['order_by'])}{moved}"
               + (f" (already {(order - latest_order).days} days past)" if latest_order < order else "") + ".")
    late = (arrive - need_by).days
    out["days_late"] = max(late, 0)
    if late > 0:
        out["verdict"] = "misses"
        out["text"] = (f"misses the need date {_fmt_date(need_by.isoformat())} by {late} days: order "
                       f"{_fmt_date(order.isoformat())} + {round(days)} {unit} lead time"
                       + (f" + {extra} days transport" if extra else "") + f" = {_fmt_date(out['arrival'])} ({how})."
                       + by_text)
    elif delivered is None and extra == 0:
        out["verdict"] = "unknown"
        out["text"] = (f"ready {_fmt_date(out['arrival'])}, {-late} days before the need date, but {how}")
    else:
        out["verdict"] = "meets"
        out["text"] = (f"arrives {_fmt_date(out['arrival'])}, {-late} days before the need date "
                       f"{_fmt_date(need_by.isoformat())} ({how})." + by_text)
    return out


def review_bid(bid: dict, spec: dict, *, order_date: date, decision_date: date, need_by: date | None = None,
               need_source: dict | None = None, budget: dict | None = None, target_currency: str | None = None,
               transport_days: int | None = None, transport_source: str = "", who: str = "this bid",
               today: date | None = None, cal: WorkCalendar | None = None) -> dict:
    """Commercial checks, normalised total, arrival and flags for one bid.
    `need_source` / `budget` are {..., quote, page, source} dicts naming where the figure came from.
    `today` is the app's clock: a quotation whose validity ended before it is EXPIRED, one that ends within
    EXPIRING_DAYS is expiring (both are flags for a person, with the date)."""
    checks: list[dict] = []
    flags: list[str] = []
    price = bid.get("price")
    cur = price["currency"] if price else None
    bid_fx = bid.get("fx_rates", [])
    spec_fx = spec.get("fx_rates", [])

    # ---- validity
    val = bid.get("validity")
    bid_date = date.fromisoformat(bid["bid_date"]["value"]) if bid.get("bid_date") else None
    eff_days = None
    status = validity_status(val, bid_date, today)
    if val:
        until = date.fromisoformat(val["valid_until"]) if val.get("valid_until") else None
        eff_days = (until - bid_date).days if until and bid_date and not val.get("derived") else val.get("days")
        stated = (f"valid to {_fmt_date(val['valid_until'])}" if val.get("valid_until") and not val.get("derived")
                  else f"valid {val.get('days')} days")
        if val.get("derived") and val.get("valid_until"):
            stated += f" (to {_fmt_date(val['valid_until'])} counted from the bid date)"
        if eff_days is not None and bid_date and not val.get("derived"):
            stated += f", {eff_days} days from the bid date {_fmt_date(bid_date.isoformat())}"
        status = validity_status(val, bid_date, today)
        if status["state"] == "expired":
            flags.append(status["text"])
        elif status["state"] == "expiring" and (not until or until >= decision_date):
            flags.append(status["text"])
        if until and until < decision_date and status["state"] != "expired":
            flags.append(f"The quotation is valid to {_fmt_date(until.isoformat())}, before the decision date "
                         f"{_fmt_date(decision_date.isoformat())}: it will have lapsed, ask for it to be extended.")
    sv = spec.get("validity")
    if sv:
        need_txt = f"at least {sv['days']} days" + (f" {sv['from']}" if sv.get("from") else "")
        if not val:
            checks.append(_row("Bid validity", "commercial:validity", need_txt, None, "unknown",
                               "the bid states no validity period", None, sv))
        elif eff_days is None:
            checks.append(_row("Bid validity", "commercial:validity", need_txt, stated, "unknown",
                               "the validity is a date but the bid date is not stated, so the number of days "
                               "cannot be counted", val, sv))
        elif eff_days < sv["days"]:
            checks.append(_row("Bid validity", "commercial:validity", need_txt, stated, "fail",
                               f"{stated}: that is {sv['days']-eff_days:g} days short of the {sv['days']} days required",
                               val, sv))
        elif val.get("valid_until") and date.fromisoformat(val["valid_until"]) < decision_date:
            checks.append(_row("Bid validity", "commercial:validity", need_txt, stated, "fail",
                               f"{stated}, but that is before the decision date {_fmt_date(decision_date.isoformat())}",
                               val, sv))
        else:
            checks.append(_row("Bid validity", "commercial:validity", need_txt, stated, "pass",
                               f"{stated}: meets the {sv['days']} days required", val, sv))

    # ---- retention
    sr, br = spec.get("retention"), bid.get("retention")
    if sr:
        need_txt = f"retention of {sr['percent']:g}%"
        if not br:
            checks.append(_row("Retention", "commercial:retention", need_txt, None, "unknown",
                               "the bid does not state its retention", None, sr))
        elif br["percent"] < sr["percent"]:
            checks.append(_row("Retention", "commercial:retention", need_txt, f"{br['percent']:g}%", "fail",
                               f"the bid proposes {br['percent']:g}% retention, the specification holds "
                               f"{sr['percent']:g}%", br, sr))
        else:
            checks.append(_row("Retention", "commercial:retention", need_txt, f"{br['percent']:g}%", "pass",
                               f"{br['percent']:g}% meets the {sr['percent']:g}% held", br, sr))

    # ---- delivery terms (price basis)
    sb, bb = spec.get("delivery_basis"), bid.get("price_basis")
    gaps = landed_gaps(bid)
    if sb and sb.get("delivered"):
        if bb and bb.get("delivered"):
            checks.append(_row("Delivery terms", "commercial:delivery_terms", f"{sb['code']} (delivered)",
                               bb["text"], "pass", f"priced {bb['text']}: delivered to the site", bb, sb))
        elif bb:
            checks.append(_row("Delivery terms", "commercial:delivery_terms", f"{sb['code']} (delivered)", bb["text"],
                               "unknown", f"priced {bb['text']}, not delivered: " + ", ".join(gaps or ["freight"])
                               + " are not in the price. Ask for a delivered (" + sb["code"] + ") price.", bb, sb))
        else:
            checks.append(_row("Delivery terms", "commercial:delivery_terms", f"{sb['code']} (delivered)", None,
                               "unknown", "the bid does not state its price basis (Incoterm)", None, sb))

    # ---- items that must be in the price
    additions: list[dict] = []
    for n, inc in enumerate(spec.get("inclusions", []), 1):
        key = f"commercial:include:{n}"
        label = f"Included in price: {inc['text']}"
        excl = next((e for e in bid.get("exclusions", []) if any(same_thing(inc["text"], it) for it in e["items"])
                     or same_thing(inc["text"], e["quote"])), None)
        opt = next((o for o in bid.get("options", []) if same_thing(inc["text"], o["description"])), None)
        stated = next((i for i in bid.get("inclusions", []) if same_thing(inc["text"], i["quote"])), None)
        if excl:
            if opt and opt["status"] != "included" and opt.get("amount") is not None:
                additions.append({"for": inc["text"], "code": opt.get("code"), "description": opt["description"],
                                  "amount": opt["amount"], "currency": opt["currency"] or cur,
                                  "quote": opt["quote"], "page": opt["page"], **({"sheet": opt["sheet"]}
                                                                                  if opt.get("sheet") else {})})
                checks.append(_row(label, key, "included in the price", "excluded from the price, priced as an option",
                                   "pass",
                                   f"excluded from the base price ({excl['quote']}) but priced as option "
                                   f"{opt.get('code') or ''} at {_money(opt['amount'], opt['currency'] or cur)}: added "
                                   "to the compliant total".replace("option  ", "option "), opt, inc, adjusted=True,
                                   exclusion_quote=excl["quote"], exclusion_page=excl["page"]))
            else:
                checks.append(_row(label, key, "included in the price", "excluded", "fail",
                                   f"the bid excludes it ({excl['quote']}) and gives no price for it: ask for the "
                                   "price, the total is not complete without it", excl, inc))
        elif stated:
            checks.append(_row(label, key, "included in the price", "stated as included", "pass",
                               "the bid states it is included", stated, inc))
        elif opt and opt["status"] == "included":
            checks.append(_row(label, key, "included in the price", "included", "pass",
                               "the bid lists it as included", opt, inc))
        else:
            checks.append(_row(label, key, "included in the price", None, "unknown",
                               "the bid does not say whether it is included", None, inc))

    # ---- normalised total
    norm = _normalise(bid, additions, spec_fx, bid_fx, target_currency, gaps, price)

    # ---- arrival
    timing = arrival(bid, order_date, need_by, transport_days, transport_source, cal)
    if need_by is not None:
        src = need_source or {}
        res = {"meets": "pass", "misses": "fail"}.get(timing["verdict"], "unknown")
        checks.append(_row("Delivery date", "commercial:need_date", f"on site by {_fmt_date(need_by.isoformat())}",
                           _fmt_date(timing.get("arrival")) if timing.get("arrival") else None, res,
                           timing["text"],
                           {"quote": timing.get("lead_quote"), "page": timing.get("lead_page")}
                           if timing.get("lead_quote") else None, src))

    # ---- budget
    if budget:
        b_txt = f"at most {budget['currency']} {budget['amount']:,.0f}"
        figure, why = norm.get("in_budget_currency"), norm.get("budget_note")
        if figure is None:
            checks.append(_row("Budget", "commercial:budget", b_txt, None, "unknown",
                               why or "the bid has no price that can be compared", bid.get("price"), budget))
        elif figure > budget["amount"] + 1e-6:
            checks.append(_row("Budget", "commercial:budget", b_txt, _money(figure, budget["currency"]), "fail",
                               f"the compliant total {_money(figure, budget['currency'])} is over the budget of "
                               f"{_money(budget['amount'], budget['currency'])}", bid.get("price"), budget))
        else:
            caveat = (" (before " + ", ".join(norm["missing_costs"]) + ", which are not priced)"
                      if norm.get("missing_costs") else "")
            checks.append(_row("Budget", "commercial:budget", b_txt, _money(figure, budget["currency"]), "pass",
                               f"the compliant total {_money(figure, budget['currency'])} is within the budget of "
                               f"{_money(budget['amount'], budget['currency'])}{caveat}", bid.get("price"), budget))
    # ---- the price itself: a total Amber could not settle, or worked out from the lines, is for a person to confirm
    flags += price_flags(price)
    return {"checks": checks, "normalised": norm, "timing": timing, "flags": flags, "additions": additions,
            "validity_status": status}


def _normalise(bid: dict, additions: list[dict], spec_fx: list[dict], bid_fx: list[dict], target: str | None,
               gaps: list[str], price: dict | None) -> dict:
    out: dict = {"quoted": price["amount"] if price else None, "currency": price["currency"] if price else None,
                 "additions": [], "missing_costs": gaps, "compliant_total": None, "in_budget_currency": None,
                 "in_currency": None, "fx": None, "landed": False, "ask": None, "notes": []}
    if not price:
        out["notes"].append("no price was found in the bid")
        return out
    cur = price["currency"]
    total = price["amount"]
    for a in additions:
        a_cur = a["currency"] or cur
        conv = fx_lookup(a_cur, cur, spec_fx, bid_fx)
        if conv is None:
            out["notes"].append(f"option {a.get('code') or a['description']} is priced in {a_cur}, the bid in {cur}, "
                                "and no document gives a rate: it could not be added")
            continue
        add = a["amount"] * conv[0]
        total += add
        out["additions"].append({**a, "added": add, "currency_of_total": cur})
    out["compliant_total"] = total
    out["compliant_currency"] = cur
    unresolved = [a for a in additions if a["description"] not in [x["description"] for x in out["additions"]]]
    if unresolved:
        out["compliant_total"] = None
    want = target or cur
    if out["compliant_total"] is not None:
        conv = fx_lookup(cur, want, spec_fx, bid_fx)
        if conv is None:
            out["budget_note"] = (f"the bid is in {cur} and the budget in {want}; no document states an exchange rate, "
                                  "so Amber does not convert")
            out["notes"].append(out["budget_note"])
        else:
            out["in_budget_currency"] = out["compliant_total"] * conv[0]
            out["in_currency"] = want  # the currency THIS figure is in: a later ranking must not relabel it
            if cur != want:
                out["fx"] = {"from": cur, "to": want, "rate": conv[0], "quote": conv[1].get("quote"),
                             "page": conv[1].get("page"), "origin": "spec" if any(conv[1] is r for r in spec_fx) else "bid",
                             **({"sheet": conv[1]["sheet"]} if conv[1].get("sheet") else {})}
    out["landed"] = bool((bid.get("price_basis") or {}).get("delivered")) and out["compliant_total"] is not None
    if not (bid.get("price_basis") or {}).get("delivered"):
        what = ", ".join(gaps) if gaps else "freight, insurance, duty and unloading"
        basis = (bid.get("price_basis") or {}).get("text")
        out["ask"] = ((f"Priced {basis}, " if basis else "The price basis is not stated; ")
                      + f"so one landed figure cannot be given: {what} are not in the price. "
                        "Ask the supplier for a delivered (DAP) price.")
    return out


# ---------------------------------------------------------------- ranking for a person
def _rank_key(r: dict) -> tuple:
    """Fewest failed lines first; among bids with no failed line the lowest compliant total; among bids that fail,
    the fewest open questions, then the lowest total. A total counts for ordering only against totals in the SAME
    currency: within one tier a bid whose total cannot be put in the comparison currency (no stated rate) comes
    after the comparable ones and is ordered only among bids in its own currency. (Explained in the ranked summary.)"""
    comparable = r.get("comparable", True)
    total = r["compliant_total"]
    price = (total is None, 0 if total is None else total)
    group = (0, "") if comparable else (1, r.get("currency") or "")
    return (r["tier"], len(r["fails"])) + (() if r["tier"] < 2 else (r.get("unknowns", 0),)) + (group, price)


def _reference_currency(figures: list[tuple[float | None, str | None]], target_currency: str | None) -> str | None:
    """The one currency totals are compared in: the target (budget) currency, else the currency every priced bid
    shares. None when the bids are priced in different currencies and nothing names one."""
    if target_currency:
        return target_currency
    seen = {cur for total, cur in figures if total is not None}
    return next(iter(seen)) if len(seen) == 1 and None not in seen else None


def _figure_for_ranking(r: dict, target_currency: str | None, fx_rates: list[dict]) -> tuple[float | None, str | None]:
    """(total, currency) a bid is ranked on. A figure is always labelled with the currency it was computed in
    (`in_currency`), never with whatever target the ranking happens to use. With a target: the bid's own total when
    it is in that currency, else its figure if it was already computed there, else its total converted at a rate a
    document states (the specification's `fx_rates` or the bid's own), else its own total in its own currency
    (then it is not comparable). Without a target: the figure as computed, in the currency it was computed in."""
    norm = (r.get("review") or {}).get("normalised") or {}
    total, cur = norm.get("compliant_total"), norm.get("compliant_currency")
    figure = norm.get("in_budget_currency")
    # an older record with no `in_currency`: the figure was computed in the target of the time, else the bid's own
    # (the key present but empty means the bid states no currency: it stays unknown, never the target's)
    fig_cur = norm["in_currency"] if "in_currency" in norm else (target_currency or cur)
    if not target_currency:
        return (figure, fig_cur) if figure is not None else (total, cur)
    if total is None or cur is None:
        return (figure, fig_cur) if figure is not None else (total, cur)
    if cur == target_currency:
        return total, cur
    if figure is not None and fig_cur == target_currency:
        return figure, fig_cur
    got = fx_lookup(cur, target_currency, fx_rates or [], ((r.get("terms") or {}).get("fx_rates")) or [])
    return (total * got[0], target_currency) if got else (total, cur)


def rank_bids(rows: list[dict], *, target_currency: str | None, fx_rates: list[dict] | None = None) -> dict:
    """rows: comparison rows with `checks`, `review` (from review_bid) and `terms`. `fx_rates`: the rates the
    specification states (a bid's own are read from its terms).
    -> {ranked: [...], none_ok: bool, mixed_currency: bool, price_note: text or None}. The tiers: 0 all clear
    (specification met, on time, within budget), 1 conditional (no failed line, but something to confirm), 2 has a
    failed line. A price is ranked only against prices in the same currency: a bid in another currency is converted
    only at a rate a document states; with no stated rate it is listed after the comparable bids, flagged, and never
    ranked or recommended on price against them."""
    staged = [_figure_for_ranking(r, target_currency, fx_rates or []) for r in rows]
    reference = _reference_currency(staged, target_currency)
    ranked = []
    for r, (total, cur) in zip(rows, staged):
        checks = r["checks"]
        fails = [c for c in checks if c["result"] == "fail"]
        unknown = [c for c in checks if c["result"] == "unknown"]
        rev = r.get("review") or {}
        norm = rev.get("normalised") or {}
        tier = 2 if fails else 1 if unknown or rev.get("additions") or rev.get("flags") else 0
        conditions = [f"{c['requirement']}: {c['reason']}" for c in unknown]
        conditions += [f"add {a.get('code') or a['description']} ({a['for']}) {_money(a['amount'], a['currency'])}"
                       for a in rev.get("additions", [])]
        if norm.get("ask"):
            conditions.append(norm["ask"])
        conditions += rev.get("flags", [])
        comparable = total is not None and cur is not None and cur == reference
        price_note = None
        if total is not None and not comparable:
            price_note = (f"priced in {cur}" if cur else "priced in a currency the bid does not state")
            price_note += (f"; no exchange rate to {reference} is stated, so it cannot be ranked on price"
                           if reference else "; the bids are in different currencies and no exchange rate is stated, "
                                             "so they cannot be ranked on price")
            conditions.append(f"Price not comparable: {price_note}. Ask for a price in {reference or 'one currency'}"
                              " or for the rate to be stated.")
        ranked.append({"id": r["id"], "vendor": r["vendor"], "reference": r["reference"], "tier": tier,
                       "unknowns": len(unknown), "compliant_total": total, "currency": cur,
                       "comparable": comparable, "price_note": price_note,
                       "fails": [f"{c['requirement']}: {c['reason']}" for c in fails],
                       "conditions": conditions,
                       "on_time": (rev.get("timing") or {}).get("verdict"),
                       "within_budget": next((c["result"] for c in checks if c["key"] == "commercial:budget"), None)})
    ranked.sort(key=_rank_key)
    none_ok = not any(x["tier"] == 0 and x["on_time"] != "misses" and x["within_budget"] != "fail" for x in ranked)
    loose = [x for x in ranked if x["price_note"]]
    note = None
    if loose:
        note = (("Bids in different currencies cannot be ranked on price without an exchange rate stated in a document: "
                 if reference is None else f"No exchange rate to {reference} is stated for some bids, so they cannot be "
                                           "ranked on price against the others: ")
                + ", ".join(f"{x['vendor']} ({x['currency'] or 'currency not stated'})" for x in loose)
                + ". They are listed after the comparable bids within their group.")
    return {"ranked": ranked, "none_ok": none_ok, "mixed_currency": bool(loose), "price_note": note}

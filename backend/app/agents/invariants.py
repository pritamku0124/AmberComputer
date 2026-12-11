"""Invariants: things that must ALWAYS be true about a result, whoever produced it.

They need no second opinion and no database: a result that breaks one is impossible, so it is wrong.
  * totals add up         (a bid with 1 failed check cannot be "compliant"; counts match their lists)
  * dates are in order    (order date <= earliest <= likely <= latest)
  * nothing over budget   (the recommended offer fits the budget it was chosen against)

violations(skill, data) -> plain-English problems (empty list = all hold). The verifier treats any
violation as an error, so the step is retried and then fails rather than passing on an impossible answer.
"""
from datetime import date


def _d(v) -> date | None:
    try:
        return date.fromisoformat(str(v)) if v else None
    except ValueError:
        return None


def _compare(data: dict) -> list[str]:
    out = []
    n_reqs = len(data.get("requirements", []))
    for b in data.get("comparison", []):
        results = [c.get("result") for c in b.get("checks", [])]
        fails, unknowns = results.count("fail"), results.count("unknown")
        who = b.get("reference") or b.get("id")
        if (b.get("fails"), b.get("unknowns")) != (fails, unknowns):
            out.append(f"{who}: totals do not add up (says {b.get('fails')} failed / {b.get('unknowns')} unknown, "
                       f"its checks show {fails} / {unknowns}).")
        if b.get("compliant") != (n_reqs > 0 and fails == 0 and unknowns == 0):
            out.append(f"{who}: marked {'compliant' if b.get('compliant') else 'not compliant'}, but it has "
                       f"{fails} failed and {unknowns} unknown check(s).")
    return out


def _lead_times(data: dict) -> list[str]:
    out = []
    order = _d(data.get("order_date"))
    for b in data.get("bids", []):
        for name, e in (b.get("estimates") or {}).items():
            if "likely" not in e:
                continue
            first, mid, last = _d(e.get("earliest")), _d(e.get("likely")), _d(e.get("latest"))
            if None in (first, mid, last) or not (first <= mid <= last) or (order and first < order):
                out.append(f"{b.get('reference')} ({name}): dates out of order - earliest {e.get('earliest')}, "
                           f"likely {e.get('likely')}, latest {e.get('latest')} (order date {data.get('order_date')}).")
    return out


def _recommendation(data: dict) -> list[str]:
    out = []
    rec, budget = data.get("recommended") or {}, data.get("budget")
    if rec and budget and rec.get("amount") is not None and rec.get("currency") \
            and rec["currency"] == data.get("currency") \
            and rec["amount"] > budget:
        out.append(f"The recommended offer ({rec.get('currency')} {rec['amount']:,.0f}) is over the budget "
                   f"({data.get('currency')} {budget:,.0f}).")
    if data.get("recommended_quotation_id") in {e.get("id") for e in data.get("excluded", [])}:
        out.append("The recommended offer is also on the excluded list.")
    return out


def _deliveries(data: dict) -> list[str]:
    ids = {d.get("id") for d in data.get("deliveries", [])}
    out = [f"{d.get('po_number')}: reported as delayed but " + ("not in the delivery records" if d.get("id") not in ids
                                                                 else f"its slip is {d.get('slip_days')} days")
           for d in data.get("delayed", []) if d.get("id") not in ids or (d.get("slip_days") or 0) <= 0]
    # a delivery past its planned date with no later date: late by the days since the planned date, never by a slip
    out += [f"{d.get('po_number')}: reported as past due but " + ("not in the delivery records" if d.get("id") not in ids
                                                                  else f"it is {d.get('days_late') or 0} days late")
            for d in data.get("past_due", []) if d.get("id") not in ids or (d.get("days_late") or 0) <= 0]
    return out


def _overdue(data: dict) -> list[str]:
    t = data.get("threshold", 0)
    return [f"{r.get('number')}: reported overdue by {r.get('days_overdue')} days, not more than {t}."
            for r in data.get("overdue", []) if (r.get("days_overdue") or 0) <= t]


RULES = {"compare_quotations": _compare, "check_lead_times": _lead_times, "purchase_recommendation": _recommendation,
         "review_delivery_status": _deliveries, "find_overdue_submittals": _overdue}


def violations(skill: str, data: dict) -> list[str]:
    rule = RULES.get(skill)
    return rule(data or {}) if rule else []

"""The general comparator: does an offered value meet a requirement?

One function, no built-in answers. It knows only operators (>=, <=, =, yes), units
(via units.py) and ordered scales (from domain.json):

    check({"operator": ">=", "value": 4000, "unit": "A"}, {"value": 4, "unit": "kA"})  -> pass
    check({"operator": "<=", "value": 14, "unit": "weeks"}, {"value": 120, "unit": "days"}) -> fail
    check(requirement, None)                                                         -> unknown

"Not stated" is UNKNOWN, never FAIL - Amber does not punish a bid for silence,
and does not reward it either (it is not compliant until confirmed).

A tolerance or a band is a RANGE requirement ({"operator": "range", "lo": 373.5, "hi": 456.5, ...}, from "415 V
+/- 10%" or "400-440 V"): an offered value complies when it lies inside. An offer that is itself a band
({"value": 415, "lo": 380, "hi": 440}) complies when the whole band lies inside the requirement.
"""
from app.extraction.mentions import domain
from app.extraction.unit_convert import head_pair, needs_power_factor, power_pair, range_text
from app.extraction.units import UnitError, comparable, to_base

TOLERANCE = 1e-6


def _scale_rank(scale: str, value: str) -> tuple[int, ...] | None:
    sc = domain()["scales"].get(scale)
    if not sc:
        return None
    v = str(value).strip()
    if sc.get("compare") == "digits":  # IP54: each digit must be at least as good
        digits = "".join(ch for ch in v if ch.isdigit())
        return tuple(int(ch) for ch in digits) or None
    order = [o.lower() for o in sc["order"]]
    v = v.lower().removeprefix(sc.get("prefix", "").lower()).strip()
    return (order.index(v),) if v in order else None


def _num(req_value, req_unit: str, off_value, off_unit: str) -> tuple[float, float] | None:
    try:
        r, o = float(req_value), float(off_value)
    except (TypeError, ValueError):
        return None
    if not req_unit and not off_unit:
        return r, o
    if not comparable(req_unit or "", off_unit or ""):
        return None
    try:
        return to_base(r, req_unit), to_base(o, off_unit)
    except UnitError:
        return None


def _bound(value, unit: str, offer_unit_space: bool = False):
    """A range bound in base units (None stays None)."""
    if value is None:
        return None
    return to_base(float(value), unit) if unit else float(value)


def check(req: dict, offer: dict | None, *, power_factor: float | None = None) -> dict:
    """-> {"result": pass|fail|unknown, "reason": plain words}. `power_factor` is one the bid states, needed to
    compare kVA with kW."""
    if offer is None or offer.get("value") in (None, ""):
        return {"result": "unknown", "reason": "not stated in the offer"}
    if offer.get("disputed"):
        return {"result": "unknown", "reason": "two readers disagree about the offered value - a person must check"}
    if offer.get("negated"):
        return {"result": "unknown", "reason": "the offer says this is still to follow / not included"}
    op = req["operator"]

    if op == "yes":
        ok = offer["value"] is True or (str(offer["value"]).lower().replace(" ", "")
                                        == str(req["value"]).lower().replace(" ", ""))
        return {"result": "pass" if ok else "unknown",
                "reason": "stated in the offer" if ok else "compliance not stated"}

    if req.get("scale"):
        r, o = _scale_rank(req["scale"], req["value"]), _scale_rank(req["scale"], offer["value"])
        if r is None or o is None or len(r) != len(o):
            return {"result": "unknown", "reason": f"cannot place '{offer['value']}' on the {req['scale']} scale"}
        if op == ">=":
            ok = all(a >= b for a, b in zip(o, r))
        elif op == "<=":
            ok = all(a <= b for a, b in zip(o, r))
        else:
            ok = o == r
        return {"result": "pass" if ok else "fail", "reason": f"{offer['value']} vs required {req['value']}"}

    pair = _num(req["value"], req.get("unit", ""), offer["value"], offer.get("unit", ""))
    unit_space = "base"
    if pair is None:  # a pump 'head' asked in metres and offered in kPa (or the reverse): water, stated in the report
        head = head_pair(req, offer)
        pair = head[:2] if head else None
        unit_space = "required"
    if pair is None and power_factor:  # kVA against kW, at a power factor the bid states
        pw = power_pair(req, offer, power_factor)
        pair = pw[:2] if pw else None
        unit_space = "required"
    if pair is None:
        if needs_power_factor(req, offer):
            return {"result": "unknown",
                    "reason": f"{offer.get('value')} {offer.get('unit', '')} (apparent power) cannot be compared with "
                              f"{req['value']} {req.get('unit', '')} (real power) without a power factor, and the offer "
                              "does not state one".replace("  ", " ")}
        return {"result": "unknown",
                "reason": f"cannot compare {offer.get('value')} {offer.get('unit', '')} with "
                          f"{req['value']} {req.get('unit', '')} (different units)"}
    r, o = pair
    unit = "" if unit_space == "required" else req.get("unit", "")  # head/power pairs are already in the required unit
    off_lo, off_hi = o, o
    if offer.get("lo") is not None and offer.get("hi") is not None and unit_space == "base":
        try:
            off_lo = _bound(offer["lo"], offer.get("unit", ""))
            off_hi = _bound(offer["hi"], offer.get("unit", ""))
        except (UnitError, TypeError, ValueError):
            off_lo = off_hi = o
    if op == "range":
        lo = _bound(req.get("lo"), unit if unit_space == "base" else "")
        hi = _bound(req.get("hi"), unit if unit_space == "base" else "")
        ok = (lo is None or off_lo >= lo - TOLERANCE * max(1.0, abs(lo))) \
            and (hi is None or off_hi <= hi + TOLERANCE * max(1.0, abs(hi)))
        return {"result": "pass" if ok else "fail",
                "reason": f"offered {_offered_text(offer)} vs required {range_text(req)}"}
    eps = TOLERANCE * max(1.0, abs(r))
    ok = off_lo >= r - eps if op == ">=" else off_hi <= r + eps if op == "<=" else abs(o - r) <= eps
    return {"result": "pass" if ok else "fail",
            "reason": f"offered {_offered_text(offer)} vs required {op} {req['value']} "
                      f"{req.get('unit', '')}".replace("  ", " ").strip()}


def _offered_text(offer: dict) -> str:
    """'400 V', or '380 to 440 V' for an offer that is itself a band."""
    unit = offer.get("unit", "")
    if offer.get("lo") is not None and offer.get("hi") is not None:
        return f"{offer['lo']:g} to {offer['hi']:g} {unit}".strip()
    return f"{offer['value']} {unit}".strip()

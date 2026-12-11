"""Engineering unit conversion, SHOWN in plain words so a person can check it.

    show(600, "US gpm", "L/s")               -> "600 US gpm = 37.85 L/s (2,271 L/min)"
    conversion(req, offer)                    -> {"text": ..., "converted": 37.85, "unit": "L/s"} or None
    head_pair(req, offer)                     -> (required, offered) in one unit, for "head" given as m or kPa

The factors live in units.py (gpm, psi, HP, ft, inches, deg F, ...). A value in a different unit is converted
to the specification's own unit BEFORE it is compared, and the conversion is part of the answer.

Pump "head" is a length (m, ft) or a pressure (kPa, bar, psi) depending on who writes it. Water is assumed
for the link (1 m of head = 9.80665 kPa); that is stated wherever it is used.
"""
import re

from app.extraction.units import FAHRENHEIT, UNITS, UnitError, dimension, from_base, to_base

HEAD_KPA_PER_M = 9.80665  # 1 m of water column, in kPa
_EXTRA = {"flow": ("L/min",), "pressure": ("bar", "kPa"), "power": ("kW",), "length": ("m", "mm"),
          "temperature": ("°C",)}
_SHOWN = {"l/s": "L/s", "l/min": "L/min", "kw": "kW", "kpa": "kPa", "°c": "°C", "m3/h": "m3/h", "mm": "mm"}


def fmt(v: float) -> str:
    """36.0 -> '36.0'; 37.8541 -> '37.85'; 2271.2 -> '2,271'; 0.0123 -> '0.0123'."""
    a = abs(v)
    if a >= 1000:
        return f"{v:,.0f}"
    if a >= 100:
        t = f"{v:.1f}"
        return t[:-2] if t.endswith(".0") else t
    if a >= 1:
        s = f"{v:.2f}".rstrip("0")
        return s + "0" if s.endswith(".") else s
    return f"{v:.4g}"


def _name(unit: str) -> str:
    return _SHOWN.get(unit.strip().lower(), unit.strip())


def same_unit(a: str, b: str) -> bool:
    """Do two spellings mean the same unit with the same size ('L/s' and 'l/s'; not 'kA' and 'A')?"""
    try:
        return dimension(a) == dimension(b) and abs(to_base(1, a) - to_base(1, b)) < 1e-9 * max(1.0, abs(to_base(1, b))) \
            and abs(to_base(0, a) - to_base(0, b)) < 1e-9
    except UnitError:
        return a.strip().lower() == b.strip().lower()


def convert(value: float, unit: str, to_unit: str) -> float:
    """Value in `unit` -> the same quantity in `to_unit` (same dimension only; raises UnitError otherwise)."""
    if dimension(unit) != dimension(to_unit):
        raise UnitError(f"'{unit}' and '{to_unit}' measure different things")
    return from_base(to_base(value, unit), to_unit)


def show(value: float, unit: str, to_unit: str) -> str:
    """'600 US gpm = 37.85 L/s (2,271 L/min)': the conversion, with the other usual units of that quantity."""
    got = convert(value, unit, to_unit)
    extras = []
    for e in _EXTRA.get(dimension(to_unit), ()):
        if e.lower() != to_unit.strip().lower() and not same_unit(e, to_unit) and not same_unit(e, unit):
            extras.append(f"{fmt(convert(value, unit, e))} {_name(e)}")
    return f"{value:g} {unit.strip()} = {fmt(got)} {_name(to_unit)}" + (f" ({', '.join(extras)})" if extras else "")


def head_pair(req: dict, offer: dict) -> tuple[float, float, str] | None:
    """When a 'head' is required in one dimension (m, ft) and offered in the other (kPa, bar, psi), both numbers
    in the REQUIRED unit. -> (required, offered_converted, note) or None.
    units.py stores length in metres and pressure in pascals; 1 m of water = 9.80665 kPa = 9806.65 Pa."""
    label = f"{req.get('label', '')} {' '.join(req.get('words') or [])}".lower()
    if "head" not in label:
        return None
    ru, ou = req.get("unit", ""), offer.get("unit", "")
    try:
        rd, od = dimension(ru), dimension(ou)
        r, o = float(req["value"]), float(offer["value"])
    except (UnitError, KeyError, TypeError, ValueError):
        return None
    link = f"water, {HEAD_KPA_PER_M} kPa per m"
    if rd == "pressure" and od == "length":  # required kPa/bar/psi, offered m or ft
        metres = to_base(o, ou)
        pascals = metres * HEAD_KPA_PER_M * 1000.0
        got = from_base(pascals, ru)
        return r, got, f"{o:g} {ou.strip()} of head = {fmt(got)} {_name(ru)} ({link})"
    if rd == "length" and od == "pressure":  # required m or ft, offered kPa/bar/psi
        metres = to_base(o, ou) / 1000.0 / HEAD_KPA_PER_M
        got = from_base(metres, ru)
        return r, got, f"{o:g} {ou.strip()} = {fmt(got)} {_name(ru)} of head ({link})"
    return None


def linear_factor(unit: str, to_unit: str) -> float | None:
    """How many `to_unit` one `unit` is (1 CFM -> 1.699 m3/h), or None for a conversion with an offset (deg F)."""
    try:
        if dimension(unit) != dimension(to_unit):
            return None
        if abs(to_base(0, unit)) > 1e-12 or abs(to_base(0, to_unit)) > 1e-12:
            return None
        return convert(1.0, unit, to_unit)
    except UnitError:
        return None


def _factor_text(unit: str, to_unit: str) -> str | None:
    f = linear_factor(unit, to_unit)
    if f is None:
        if unit.strip().lower() in FAHRENHEIT:
            return "(deg F - 32) / 1.8"
        return None
    return f"x{f:.4g}"


def _hp_note(unit: str, to_unit: str, value: float) -> str | None:
    """'hp' is the mechanical horsepower (0.7457 kW); the metric horsepower (PS, 0.7355 kW) gives a slightly smaller
    figure. Said wherever an hp figure is converted, so the reader knows which was used."""
    u = unit.strip().lower()
    if u not in ("hp", "bhp"):
        return None
    metric = convert(value, "PS", to_unit)
    return (f"'{unit.strip()}' is read as mechanical horsepower (1 hp = 0.7457 kW); if the supplier means metric "
            f"horsepower (1 PS = 0.7355 kW) the figure is {fmt(metric)} {_name(to_unit)}")


def conversion(req: dict, offer: dict | None, power_factor: float | None = None) -> dict | None:
    """The shown conversion of an offered value into the requirement's unit, or None when no conversion was needed
    (same unit, or a requirement that is not a plain quantity). The result also carries the `factor` text
    ('x1.699') and a `note` where an assumption was made (mechanical or metric hp, a stated power factor)."""
    if not offer or offer.get("value") in (None, "") or req.get("kind") not in ("quantity", None):
        return None
    ru, ou = req.get("unit", ""), offer.get("unit", "")
    if not ru or not ou:
        return None
    try:
        value = float(offer["value"])
        if dimension(ru) == dimension(ou):
            if same_unit(ru, ou):
                return None
            got = convert(value, ou, ru)
            return {"text": show(value, ou, ru), "converted": got, "unit": ru, "factor": _factor_text(ou, ru),
                    "note": _hp_note(ou, ru, value)}
    except (UnitError, TypeError, ValueError):
        return None
    pair = head_pair(req, offer)
    if pair:
        return {"text": pair[2], "converted": pair[1], "unit": ru, "factor": None, "note": None}
    pf = power_pair(req, offer, power_factor)
    if pf and pf[2]:
        return {"text": pf[2], "converted": pf[1], "unit": ru, "factor": f"x{power_factor:g} (power factor)",
                "note": None}
    return None


# ---------------------------------------------------------------- kVA and kW need a power factor
_PF = re.compile(r"(?:power\s*factor|\bp\.?\s?f\.?|cos\s*(?:φ|phi|ϕ))\s*(?:of|is|=|:|@|at\s+full\s+load)?\s*"
                 r"(?:of\s+|=\s*|:\s*)?(0?\.\d{1,3}|1(?:\.0+)?)(?![\d%])", re.I)


def power_factor_in(text: str) -> tuple[float, str] | None:
    """A power factor a document states ('power factor 0.8', 'PF: 0.85', 'cos phi = 0.9') -> (value, the words)."""
    for m in _PF.finditer(text or ""):
        v = float(m.group(1))
        if 0.3 <= v <= 1.0:
            return v, re.sub(r"\s+", " ", m.group(0)).strip()
    return None


def power_pair(req: dict, offer: dict, power_factor: float | None) -> tuple[float, float, str] | None:
    """kVA asked and kW offered (or the reverse): both in the REQUIRED unit, at a power factor the bid states.
    -> (required, offered_converted, note); None when the pair is not kVA/kW or no power factor is known."""
    ru, ou = req.get("unit", ""), offer.get("unit", "")
    try:
        rd, od = dimension(ru), dimension(ou)
        r, o = float(req["value"]), float(offer["value"])
    except (UnitError, KeyError, TypeError, ValueError):
        return None
    if {rd, od} != {"power", "apparent_power"}:
        return None
    if not power_factor:
        return None
    watts = to_base(o, ou)
    if od == "apparent_power":  # offered kVA, required kW: kW = kVA x pf
        got = from_base(watts * power_factor, ru)
        return r, got, f"{o:g} {ou.strip()} x power factor {power_factor:g} = {fmt(got)} {_name(ru)}"
    got = from_base(watts / power_factor, ru)  # offered kW, required kVA: kVA = kW / pf
    return r, got, f"{o:g} {ou.strip()} / power factor {power_factor:g} = {fmt(got)} {_name(ru)}"


def needs_power_factor(req: dict, offer: dict | None) -> bool:
    """Is this a kVA against kW comparison (which cannot be made without a power factor)?"""
    try:
        return bool(offer and {dimension(req.get("unit", "")), dimension(offer.get("unit", ""))}
                    == {"power", "apparent_power"})
    except UnitError:
        return False


def range_text(req: dict) -> str:
    """'415 V +/-10% (373.5 to 456.5 V)' or '400 to 440 V': a range requirement in plain words."""
    unit = _name(req.get("unit", ""))
    lo, hi = req.get("lo"), req.get("hi")
    span = (f"{fmt(lo)} to {fmt(hi)}" if lo is not None and hi is not None else
            f"at least {fmt(lo)}" if lo is not None else f"at most {fmt(hi)}")
    if req.get("tolerance"):
        return f"{fmt(float(req['value']))} {unit} {req['tolerance']} ({span} {unit})".replace("  ", " ").strip()
    return f"{span} {unit}".strip()


def verdict_words(result: str, req: dict) -> str:
    """'meets 36.0 L/s' / 'does not meet 36.0 L/s' / 'cannot be compared with ...'"""
    try:
        v = fmt(float(req["value"]))
    except (TypeError, ValueError):
        v = str(req["value"])
    target = f"{v} {_name(req.get('unit', ''))}".strip()
    if req.get("operator") == "range":
        target = range_text(req)
        op = "the range "
    else:
        op = {">=": "", "<=": "the limit of ", "=": "exactly "}.get(req.get("operator"), "")
    return (f"meets {op}{target}" if result == "pass" else f"does not meet {op}{target}" if result == "fail"
            else f"cannot be compared with {target}")

"""Units: read "4000 A", "65 kA", "14 weeks", "USD 420,000" and compare them fairly.

Every unit belongs to a *dimension* (current, voltage, time, ...) and has a
factor to that dimension's *base* unit:   65 kA -> 65 x 1000 = 65 000 A.
Two values can only be compared when their dimensions match - "12 weeks" can
never be compared with "65 kA". Money keeps one dimension per currency, because
exchange rates change and Amber must not guess them.
"""
import re

# unit (lower case) -> (dimension, factor to the base unit, base unit shown to people)
UNITS: dict[str, tuple[str, float, str]] = {
    # electrical
    "a": ("current", 1, "A"), "amp": ("current", 1, "A"), "amps": ("current", 1, "A"),
    "ka": ("current", 1000, "A"),
    "v": ("voltage", 1, "V"), "kv": ("voltage", 1000, "V"),
    "hz": ("frequency", 1, "Hz"),
    "va": ("apparent_power", 1, "VA"), "kva": ("apparent_power", 1000, "VA"), "mva": ("apparent_power", 1e6, "VA"),
    "w": ("power", 1, "W"), "kw": ("power", 1000, "W"), "mw": ("power", 1e6, "W"),
    "tr": ("power", 3516.85, "W"), "rt": ("power", 3516.85, "W"),  # tons of refrigeration (cooling)
    "btu/h": ("power", 0.29307107, "W"), "btuh": ("power", 0.29307107, "W"), "btu/hr": ("power", 0.29307107, "W"),
    "mbh": ("power", 293.07107, "W"), "kbtu/h": ("power", 293.07107, "W"), "kcal/h": ("power", 1.163, "W"),
    # time
    "day": ("time", 1, "days"), "days": ("time", 1, "days"),
    "week": ("time", 7, "days"), "weeks": ("time", 7, "days"),
    "month": ("time", 30.4375, "days"), "months": ("time", 30.4375, "days"),
    "year": ("time", 365.25, "days"), "years": ("time", 365.25, "days"),
    # short durations (withstand times, response times) - kept apart from "time" (lead times in days), so a
    # 1 s withstand rating can never be compared with a 14-week delivery requirement
    "s": ("duration", 1, "s"), "sec": ("duration", 1, "s"), "second": ("duration", 1, "s"),
    "seconds": ("duration", 1, "s"), "ms": ("duration", 0.001, "s"),
    # mechanical
    "mm": ("length", 0.001, "m"), "m": ("length", 1, "m"),
    "pa": ("pressure", 1, "Pa"), "kpa": ("pressure", 1000, "Pa"), "bar": ("pressure", 100_000, "Pa"),
    "mbar": ("pressure", 100, "Pa"), "kg/cm2": ("pressure", 98066.5, "Pa"), "kg/cm²": ("pressure", 98066.5, "Pa"),
    "l/s": ("flow", 1, "l/s"), "m3/h": ("flow", 1 / 3.6, "l/s"), "cfm": ("flow", 0.4719474, "l/s"),
    "kg": ("mass", 1, "kg"),
    "db": ("sound", 1, "dB"), "dba": ("sound", 1, "dB"), "db(a)": ("sound", 1, "dB"),
    "%": ("percent", 1, "%"),
    "°c": ("temperature", 1, "°C"), "degc": ("temperature", 1, "°C"), "ºc": ("temperature", 1, "°C"),
    # US / imperial units as bids and datasheets write them: converted, never compared as bare numbers
    "gpm": ("flow", 0.0630902, "l/s"), "us gpm": ("flow", 0.0630902, "l/s"), "usgpm": ("flow", 0.0630902, "l/s"),
    "igpm": ("flow", 0.0757682, "l/s"), "imp gpm": ("flow", 0.0757682, "l/s"),
    "l/min": ("flow", 1 / 60, "l/s"), "lpm": ("flow", 1 / 60, "l/s"), "m3/s": ("flow", 1000, "l/s"),
    "psi": ("pressure", 6894.757, "Pa"), "psig": ("pressure", 6894.757, "Pa"), "mpa": ("pressure", 1e6, "Pa"),
    "hp": ("power", 745.69987, "W"), "bhp": ("power", 745.69987, "W"),  # mechanical (imperial) horsepower
    "ps": ("power", 735.49875, "W"), "metric hp": ("power", 735.49875, "W"),  # metric horsepower (PS, CV)
    # fan and filter pressure is written in inches (or mm) of water gauge: 1 in wg = 249.0889 Pa
    "in.wg": ("pressure", 249.08891, "Pa"), "in wg": ("pressure", 249.08891, "Pa"), "inwg": ("pressure", 249.08891, "Pa"),
    "in. wg": ("pressure", 249.08891, "Pa"), "in.w.g.": ("pressure", 249.08891, "Pa"),
    "in. w.g.": ("pressure", 249.08891, "Pa"), "in w.g.": ("pressure", 249.08891, "Pa"),
    "in.wc": ("pressure", 249.08891, "Pa"), "in wc": ("pressure", 249.08891, "Pa"), "inwc": ("pressure", 249.08891, "Pa"),
    "iwg": ("pressure", 249.08891, "Pa"), "inh2o": ("pressure", 249.08891, "Pa"),
    "mmwg": ("pressure", 9.80665, "Pa"), "mm wg": ("pressure", 9.80665, "Pa"), "mmh2o": ("pressure", 9.80665, "Pa"),
    "mm.wg": ("pressure", 9.80665, "Pa"), "mmwc": ("pressure", 9.80665, "Pa"),
    "m³/h": ("flow", 1 / 3.6, "l/s"), "m3/hr": ("flow", 1 / 3.6, "l/s"), "m³/hr": ("flow", 1 / 3.6, "l/s"),
    "cmh": ("flow", 1 / 3.6, "l/s"), "lps": ("flow", 1, "l/s"), "l/sec": ("flow", 1, "l/s"),
    "ft3/min": ("flow", 0.4719474, "l/s"), "ft³/min": ("flow", 0.4719474, "l/s"), "m³/s": ("flow", 1000, "l/s"),
    "cfs": ("flow", 28.316847, "l/s"),
    "ft": ("length", 0.3048, "m"), "inch": ("length", 0.0254, "m"), "inches": ("length", 0.0254, "m"),
    "cm": ("length", 0.01, "m"),
    "°f": ("temperature", 1, "°C"), "degf": ("temperature", 1, "°C"), "ºf": ("temperature", 1, "°C"),
}

# Temperatures are not a plain factor: 104 °F is (104 - 32) / 1.8 = 40 °C.
FAHRENHEIT = {"°f", "degf", "ºf"}

# Written forms that must match case-sensitively (a lone "a" or "m" is usually a word, not a unit).
CASE_SENSITIVE = {"A", "V", "W", "m", "TR", "RT", "MVA", "MW", "mm", "s", "ms", "PS", "CMH"}  # "0.5S" is a class, not seconds

CURRENCIES = {"usd": "USD", "us$": "USD", "$": "USD", "eur": "EUR", "€": "EUR", "gbp": "GBP", "£": "GBP",
              "inr": "INR", "rs": "INR", "rs.": "INR", "₹": "INR", "aed": "AED", "sgd": "SGD", "s$": "SGD",
              "sar": "SAR", "qar": "QAR", "kwd": "KWD", "omr": "OMR", "bhd": "BHD", "cad": "CAD", "aud": "AUD",
              "chf": "CHF", "jpy": "JPY", "cny": "CNY", "rmb": "CNY", "nzd": "NZD", "hkd": "HKD", "myr": "MYR",
              "zar": "ZAR"}
# 'lakh' / 'crore' (Indian) and 'million' words after an amount: INR 2.47 crore = 24,700,000
MULTIPLIERS = {"lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "crore": 1e7, "crores": 1e7, "cr": 1e7,
               "million": 1e6, "mn": 1e6, "billion": 1e9, "bn": 1e9, "thousand": 1e3}
MULTIPLIER_PATTERN = r"lakhs?|lacs?|crores?|cr\b\.?|million|mn|billion|bn|thousand"


class UnitError(ValueError):
    pass


def dimension(unit: str) -> str:
    u = unit.strip().lower()
    if u in UNITS:
        return UNITS[u][0]
    if u in CURRENCIES:
        return f"money_{CURRENCIES[u]}"
    raise UnitError(f"Unknown unit '{unit}'")


def to_base(value: float, unit: str) -> float:
    """65, "kA" -> 65000.0 (amps). Money is already in its base unit."""
    u = unit.strip().lower()
    if u in CURRENCIES:
        return float(value)
    if u not in UNITS:
        raise UnitError(f"Unknown unit '{unit}'")
    if u in FAHRENHEIT:
        return (float(value) - 32) / 1.8
    return float(value) * UNITS[u][1]


def from_base(value: float, unit: str) -> float:
    u = unit.strip().lower()
    if u in CURRENCIES:
        return float(value)
    if u not in UNITS:
        raise UnitError(f"Unknown unit '{unit}'")
    if u in FAHRENHEIT:
        return float(value) * 1.8 + 32
    return float(value) / UNITS[u][1]


def comparable(unit_a: str, unit_b: str) -> bool:
    try:
        return dimension(unit_a) == dimension(unit_b)
    except UnitError:
        return False


def parse_number(text: str) -> float:
    """'420,000' -> 420000.0 ; '0.5' -> 0.5"""
    return float(text.replace(",", "").replace(" ", ""))


# ---------------------------------------------------------------- finding quantities in text
# plain, western (1,234,567) and Indian (12,34,567 / 2,47,00,000) digit grouping
_NUM = r"(\d{1,2}(?:,\d{2})+,\d{3}(?:\.\d+)?|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_unit_words = sorted(UNITS, key=len, reverse=True)
UNIT_PATTERN = "|".join(re.escape(u) for u in _unit_words)
# "65 kA/1 s" holds two values; "1/2" (a digit before the slash) is a fraction, not a value
QUANTITY = re.compile(rf"(?<![\w.,-])(?<!\d/){_NUM}\s?({UNIT_PATTERN})(?!\w)", re.I)
_CUR_WORDS = "|".join(re.escape(c) for c in sorted((k for k in CURRENCIES if k.isalpha() or k.endswith(("$", "."))
                                                   and k not in ("$",)), key=len, reverse=True))
MONEY = re.compile(r"(?<![A-Za-z$])(" + _CUR_WORDS + r"|[$€£₹])\s?" + _NUM
                   + rf"(?:\s?(?P<mult>{MULTIPLIER_PATTERN})(?!\w))?", re.I)


def find_quantities(text: str) -> list[dict]:
    """Every "<number> <unit>" and "<currency> <number>" in the text, with its position.
    Returns [{value, unit, dimension, base, start, end}] in reading order."""
    out = []
    for m in QUANTITY.finditer(text):
        unit = m.group(2)
        key = unit.lower()
        if unit in CASE_SENSITIVE or key in {u.lower() for u in CASE_SENSITIVE}:
            # e.g. "a", "m", "w": only the exact written capitalisation counts
            canonical = next((c for c in CASE_SENSITIVE if c.lower() == key), None)
            if canonical and unit != canonical:
                continue
        value = parse_number(m.group(1))
        out.append({"value": value, "unit": unit, "dimension": UNITS[key][0], "base": to_base(value, key),
                    "start": m.start(), "end": m.end()})
    for m in MONEY.finditer(text):
        cur = CURRENCIES[m.group(1).lower()]
        value = parse_number(m.group(2))
        if m.group("mult"):
            value *= MULTIPLIERS[m.group("mult").lower().rstrip(".")]
        out.append({"value": value, "unit": cur, "dimension": f"money_{cur}", "base": value,
                    "start": m.start(), "end": m.end()})
    return sorted(out, key=lambda q: q["start"])


# ---------------------------------------------------------------- tolerances and bands
# "415 V +/- 10 %", "415 V plus or minus 10 percent", "+10%/-5%", "400-440 V", "between 400 and 440 V".
# Each one is a RANGE with a nominal value (a tolerance) or only bounds (a band); never two separate requirements.
_N = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_PM = r"(?:±|\+\s?/\s?[-\u2212\u2013]|\+\s?[-\u2212\u2013]|plus\s+or\s+minus|plus\s*/\s*minus|plus-minus)"
_U = UNIT_PATTERN
_PCT = r"%|percent|per\s*cent"
_RANGE_PATTERNS = (
    ("tolerance", re.compile(rf"(?:within\s+)?{_PM}\s*(?P<tol>{_N})\s*(?P<tolu>{_PCT})\s*(?:of|on|around|about)\s+"
                             rf"(?P<nom>{_N})\s?(?P<unit>{_U})(?!\w)", re.I)),
    ("tolerance", re.compile(rf"(?<![\w.,-])(?P<nom>{_N})\s?(?P<unit>{_U})(?!\w)\s*\(?\s*{_PM}\s*(?P<tol>{_N})\s*"
                             rf"(?P<tolu>(?:{_PCT}|{_U})(?!\w))?\s*\)?", re.I)),
    ("asymmetric", re.compile(rf"(?<![\w.,-])(?P<nom>{_N})\s?(?P<unit>{_U})(?!\w)\s*\(?\s*\+\s*(?P<up>{_N})\s*"
                              rf"(?P<tolu>{_PCT}|{_U})?\s*[,/]?\s*(?:and\s*)?[-\u2212\u2013]\s*(?P<dn>{_N})\s*"
                              rf"(?:{_PCT}|{_U})?\s*\)?", re.I)),
    ("band", re.compile(rf"(?<![\w.,/-])(?:between\s+)?(?P<lo>{_N})\s?(?:{_U})?\s*(?:-|\u2013|\u2014|to|and)\s*(?P<hi>{_N})\s?"
                        rf"(?P<unit>{_U})(?!\w)", re.I)),
)


def _unit_case_ok(unit: str) -> bool:
    """The same capitalisation rule find_quantities applies ('s', 'm', 'a' need their exact written case)."""
    canonical = next((c for c in CASE_SENSITIVE if c.lower() == unit.lower()), None)
    return not (canonical and unit != canonical)


def find_ranges(text: str) -> list[dict]:
    """Every tolerance or band in the text, in reading order, each as
    {start, end, unit, dimension, lo, hi, value, base, kind, tolerance?} (lo/hi/value in the written unit).
    '415 V +/- 10%' -> lo 373.5, hi 456.5, value 415, tolerance '+/-10%'; '400-440 V' -> lo 400, hi 440, value 420."""
    out: list[dict] = []
    for kind, rx in _RANGE_PATTERNS:
        for m in rx.finditer(text):
            unit = m.group("unit")
            key = unit.lower()
            if key not in UNITS or not _unit_case_ok(unit):
                continue
            if any(m.start() < o["end"] and o["start"] < m.end() for o in out):
                continue
            if kind == "band":
                lo, hi = parse_number(m.group("lo")), parse_number(m.group("hi"))
                if not lo < hi:
                    continue
                if kind == "band" and m.group(0).lower().startswith("between") is False and re.search(
                        r"\band\b", m.group(0), re.I) and "between" not in text[max(0, m.start() - 12):m.start()].lower():
                    continue  # "4 and 6 kW" is not a band unless it follows 'between'
                value, tol = (lo + hi) / 2, None
            else:
                nom = parse_number(m.group("nom"))
                tu = (m.group("tolu") or "").strip().lower()
                try:
                    if kind == "asymmetric":
                        up, dn = parse_number(m.group("up")), parse_number(m.group("dn"))
                        pct = bool(re.fullmatch(_PCT, tu, re.I)) or not tu
                        if tu and not pct:
                            f = to_base(1, tu) / to_base(1, key)
                            lo, hi = nom - dn * f, nom + up * f
                            tol = f"+{up:g} {tu}/-{dn:g} {tu}"
                        else:
                            lo, hi = nom * (1 - dn / 100), nom * (1 + up / 100)
                            tol = f"+{up:g}%/-{dn:g}%"
                    else:
                        t = parse_number(m.group("tol"))
                        if re.fullmatch(_PCT, tu, re.I):
                            delta, tol = nom * t / 100, f"+/-{t:g}%"
                        elif tu and tu in UNITS:
                            delta = t * to_base(1, tu) / to_base(1, key)
                            tol = f"+/-{t:g} {m.group('tolu').strip()}"
                            if dimension(tu) != dimension(key):
                                continue
                        else:
                            delta, tol = t, f"+/-{t:g}"
                        lo, hi = nom - delta, nom + delta
                except (UnitError, ZeroDivisionError):
                    continue
                value = nom
            out.append({"start": m.start(), "end": m.end(), "unit": unit, "dimension": UNITS[key][0], "lo": lo,
                        "hi": hi, "value": value, "base": to_base(value, key), "kind": kind, "tolerance": tol})
    return sorted(out, key=lambda r: r["start"])

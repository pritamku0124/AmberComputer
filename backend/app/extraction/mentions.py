"""Find every measurable MENTION in a document - the rules-based reader.

A mention is one value the text states, with everything needed to use and cite it:
    {kind, dimension, value, unit, base, operator, label, words, quote, page, negated}
  kind      quantity ("4000 A") | ratio ("COP not less than 6.1") | scale ("Form 4b", "IP54")
            | standard ("IEC 61439-2")
  base      the value in the dimension's base unit (65 kA -> 65000), for fair comparison
  operator  ">=" | "<=" | "=" | "yes", read from wording like "minimum", "no later than"
  words     the label's key words, used to match a requirement with an offer
  quote     the exact clause it came from (so it can be cited and checked), on `page`

It is deliberately GENERAL: nothing here knows about switchgear, chillers or
transformers. Domain facts (ordered scales, synonyms, cue words) live in domain.json.
It is the offline reader, and the "second opinion" next to an AI model.
"""
import json
import re
from functools import cache
from pathlib import Path

from app.citations import pages
from app.extraction.units import UNIT_PATTERN, find_quantities, find_ranges, to_base

DIMENSION_LABELS = {
    "current": "Current", "voltage": "Voltage", "frequency": "Frequency", "apparent_power": "Rated power",
    "power": "Power", "time": "Duration", "length": "Length", "pressure": "Pressure", "flow": "Flow rate",
    "mass": "Mass", "duration": "Withstand / response time", "sound": "Sound level", "percent": "Percentage", "temperature": "Temperature",
}
CONDITION_WORDS = {"at", "for", "@"}  # "85 dBA at 1 m": the 1 m is a test condition
NEGATIONS = re.compile(r"\b(to follow|pending|not included|excluded|not offered|n/a|not available|tbc|tba|"
                       r"not provided|by others|will follow)\b", re.I)
_RATIO = re.compile(r"(?P<cue>not less than|no less than|at least|minimum(?: of)?|not exceed(?:ing)?|"
                    r"not more than|no more than|maximum(?: of)?|≥|≤|>=|<=)\s*(?P<num>\d+(?:\.\d+)?)(?!\s*[\w%°$€£₹])",
                    re.I)


@cache
def domain() -> dict:
    data = json.loads((Path(__file__).with_name("domain.json")).read_text(encoding="utf-8"))
    data["_scales"] = {k: {**v, "re": re.compile(v["pattern"], re.I)} for k, v in data["scales"].items()}
    data["_standard_re"] = re.compile(data["standards_pattern"])
    data["_stop"] = set(data["label_stopwords"])
    groups = [set(g) for g in data["synonyms"]]
    data["_syn"] = {w: g for g in groups for w in g}
    return data


def words(text: str) -> set[str]:
    """Key words of a label, expanded with synonyms (so 'lead time' meets 'delivery')."""
    d = domain()
    low = text.lower()
    whole = set(re.findall(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+", low))  # "no-load" stays a word of its own
    parts = set(re.findall(r"[a-z][a-z0-9]*", re.sub(r"\bno-\w+", " ", low)))
    found = {w for w in whole | parts if w not in d["_stop"] and len(w) > 1}
    expanded = set(found)
    for w in found:
        expanded |= d["_syn"].get(w, set())
    return expanded


def _operator(segment: str, default: str = "=") -> str:
    s = segment.lower()
    d = domain()
    has_min = any(c in s for c in d["min_cues"])
    has_max = any(c in s for c in d["max_cues"])
    if has_min and not has_max:
        return ">="
    if has_max and not has_min:
        return "<="
    if has_min and has_max:  # both: the cue nearest the end of the label wins
        last_min = max(s.rfind(c) for c in d["min_cues"])
        last_max = max(s.rfind(c) for c in d["max_cues"])
        return ">=" if last_min > last_max else "<="
    return default


def worded_operator(text: str) -> str:
    """The operator the WORDS give ('minimum' -> '>='), or '' if the text has no such wording."""
    return _operator(text, "")


def _strip_cues(text: str) -> str:
    d = domain()
    out = text
    for c in sorted(d["min_cues"] + d["max_cues"], key=len, reverse=True):
        if c != "budget":
            out = re.sub(re.escape(c), " ", out, flags=re.I)
    out = re.sub(r"^\s*\d+(?:\.\d+)*\s+", " ", out)  # clause numbering like "2.1 Ratings"
    return re.sub(r"\s+", " ", out).strip(" :;,.-")


def clean_label(text: str) -> str:
    """A requirement's name, tidied. Only the last table cell counts ('... | Fan motor rating |' -> 'Fan motor
    rating'), the tail of a previous row is dropped ('wet bulb) Fan motor rating' -> 'Fan motor rating': a closing
    bracket with no opening one marks where the other row ended), and stray pipes, brackets, bullets and
    punctuation at either end go."""
    cells = [c.strip() for c in re.split(r"\s*\|\s*", text or "") if c.strip()]
    t = cells[-1] if cells else ""
    depth, cut = 0, -1
    for i, ch in enumerate(t):  # a ')' that closes nothing belongs to the row before
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                cut = i
            else:
                depth -= 1
    if cut >= 0:
        t = t[cut + 1:]
    t = re.sub(r"\([^)]*$", " ", t)  # an opening bracket that never closes (its content was cut off)
    t = re.sub(r"^[\s:;,.\-\u2013\u2014|/\\*\u2022\u25aa\u25cf)\]]+|[\s:;,.\-\u2013\u2014|/\\(\[]+$", "", t)
    t = re.sub(r"^\(?(?:[a-z]|\d{1,2})\)\s+", "", t)  # '(a)' / '2)' list marks
    t = re.sub(r"^\d+(?:\.\d+)*[.)]?\s+", "", t)  # clause numbers: '2.1 Fan motor rating' 
    t = re.sub(r"(?:\s+(?:shall|shall\s+be|must|must\s+be|should|should\s+be|will\s+be|is|are|to\s+be|of|at|for))+$", "", t,
               flags=re.I)  # a label does not end on 'shall be', 'must be', 'is' ...
    return re.sub(r"\s+", " ", t).strip(" :;,.-|")


def _label(text: str) -> str:
    """Last few meaningful words before the value, e.g. 'Main busbar'."""
    cleaned = clean_label(_strip_cues(text))
    tokens = cleaned.split()
    return clean_label(" ".join(tokens[-6:]))


_ENDS_IN_VALUE = re.compile(rf"\d\s?(?:{UNIT_PATTERN}|%)?\s*\)?$", re.I)


def _sentences(page_text: str) -> list[str]:
    """A short line with no full stop is a heading: it ends there. Long lines are wrapped text and continue.
    A table row ('A | B | C') is always a statement of its own, and so is a line that follows one that already ended
    in a value (a new row of a table written without bars)."""
    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    chunks: list[tuple[str, str]] = []  # ("text", joined lines) or ("row", one table row)
    joined, prev = "", ""
    for ln in lines:
        if " | " in ln or ln.endswith("|") or ln.startswith("|"):
            if joined.strip():
                chunks.append(("text", joined))
            joined, prev = "", ln
            chunks.append(("row", ln.strip("| ").strip()))
            continue
        if joined and prev and _ENDS_IN_VALUE.search(prev) and ln[:1].isupper():
            chunks.append(("text", joined))  # the previous line was a complete value: this is a new item
            joined = ""
        joined += ln + (". " if len(ln) < 60 and not re.search(r"[.:;,]$", ln) else " ")
        prev = ln
    if joined.strip():
        chunks.append(("text", joined))
    out: list[str] = []
    for kind, body in chunks:
        if kind == "row":
            out.append(body)
            continue
        flat = re.sub(r"\s+", " ", body).strip()
        out += [s.strip() for s in re.split(r"(?<=[.;!?])\s+(?=[A-Z0-9(\"'])", flat) if s.strip()]
    return out


def _clauses(sentence: str) -> list[str]:
    return [c.strip() for c in re.split(r"(?<!\d),\s+|;\s+|,\s+(?=[A-Za-z])", sentence) if c.strip()]


def _clean_quote(clause: str) -> str:
    return clause.strip().rstrip(".;,")


_NUMU = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_CELL_OP = r">=|<=|≥|≤|>|<|min\.?|max\.?|minimum|maximum"
_PMC = r"(?:±|\+\s?/\s?[-\u2212\u2013]|\+\s?[-\u2212\u2013]|plus\s+or\s+minus|plus\s*/\s*minus)"
_CELL_TOL = rf"{_PMC}\s*(?P<tol>{_NUMU})\s*(?P<tolu>%|percent|per\s*cent|(?:{UNIT_PATTERN}))?"
_CELL_VALUE = re.compile(
    rf"(?P<op>{_CELL_OP})?\s*(?P<lo>[-+]?(?:{_NUMU}))(?:\s*(?:-|\u2013|\u2014|to)\s*(?P<hi>{_NUMU}))?"
    rf"(?:\s?(?P<unit>{UNIT_PATTERN}))?(?:\s*\(?{_CELL_TOL}\)?)?", re.I)
_CELL_TOL_ONLY = re.compile(rf"\(?{_CELL_TOL}\)?", re.I)
_CELL_UNIT = re.compile(rf"(?:{UNIT_PATTERN})", re.I)
_OP_WORD = {">=": "minimum", "≥": "minimum", ">": "minimum", "min": "minimum", "min.": "minimum", "minimum": "minimum",
            "<=": "maximum", "≤": "maximum", "<": "maximum", "max": "maximum", "max.": "maximum", "maximum": "maximum"}
_NUMBERING = re.compile(r"^(?:\(?[a-z]\)|\(?\d{1,3}(?:\.\d+)*[.)]?|[-*•])$", re.I)


def _table_row(line: str) -> str | None:
    """A table row as one clause, or None. 'Rated flow | 36.0 | L/s | minimum' (or 'Rated flow | L/s | >= 36.0',
    'Fan motor rating | 7.5 kW', 'Supply voltage | 415 | V | +/-10%', 'Supply | 400-440 V', 'Total head (m) | 45')
    becomes 'Rated flow minimum 36.0 L/s'. The label is the cell(s) BEFORE the value, cut at the cell boundary: the
    neighbouring rows and the pipes never get into it. The value and its unit may sit in one cell or two (either
    order); a 'minimum'/'maximum' cell, or a >= / <= sign, sets the operator; a tolerance or a band is kept."""
    if " | " not in line:
        return None
    cells = [c.strip() for c in line.split(" | ")]
    head = ("unit", "units", "value", "requirement")
    for i in range(1, len(cells)):
        m = _CELL_VALUE.fullmatch(cells[i])
        if not m:
            continue
        unit, ui = m.group("unit"), None
        label_unit = False
        if not unit:
            for j in (i + 1, i - 1):  # the unit is the next cell (or the one before it)
                if 0 < j < len(cells) and _CELL_UNIT.fullmatch(cells[j]):
                    unit, ui = cells[j], j
                    break
        if not unit:  # 'Total head (m) | 45': the unit is in the label
            lm = re.search(rf"\(\s*({UNIT_PATTERN})\s*\)\s*$", cells[0], re.I)
            if lm:
                unit, label_unit = lm.group(1), True
        if not unit:
            continue
        first, last = (min(i, ui), max(i, ui)) if ui is not None else (i, i)
        if any(c.lower() in head for c in cells[: last + 1]):
            continue
        label_cells = [c for c in cells[:first] if c and not _NUMBERING.match(c)
                       and not (")" in c and "(" not in c)]  # 'wet bulb)': the end of the row above, wrapped
        if label_unit:
            label_cells = [re.sub(r"\s*\([^)]*\)\s*$", "", c) if k == 0 else c for k, c in enumerate(label_cells)]
        label = " ".join(label_cells)
        rest = [c for c in cells[last + 1:] if c]
        tol, tolu = m.group("tol"), m.group("tolu")
        if tol is None and rest and (tm := _CELL_TOL_ONLY.fullmatch(rest[0])):  # a tolerance in its own cell
            tol, tolu, rest = tm.group("tol"), tm.group("tolu"), rest[1:]
        basis = " ".join(rest)
        word = _OP_WORD.get((m.group("op") or "").lower().strip()) or _OP_WORD.get(basis.lower().strip()) or ""
        basis = basis if word == "" and worded_operator(basis) else ""  # 'exact' and the like add nothing
        value = m.group("lo") + (f"-{m.group('hi')}" if m.group("hi") else "")
        extra = f"±{tol}{'%' if tolu and tolu.lower().startswith(('%', 'per')) else ' ' + tolu if tolu else ''}" if tol else ""
        return re.sub(r"\s+", " ", f"{label} {word} {basis} {value} {unit} {extra}").strip()
    return None


def _split_table_rows(body: str) -> tuple[list[tuple[str, str]], str]:
    """(rows as (original line, clause), the rest of the page text)."""
    rows, rest = [], []
    for line in body.splitlines():
        clause = _table_row(line.strip()) if " | " in line else None
        if clause:
            rows.append((line.strip(), clause))
        else:
            rest.append(line)
    return rows, "\n".join(rest)


def mentions_in(text: str) -> list[dict]:
    """All mentions in a document's extracted text (with '[Page N]' markers)."""
    d = domain()
    out: list[dict] = []
    for page, body in pages(text).items():
        rows, body = _split_table_rows(body)
        for line, clause in rows:  # the quote stays the ORIGINAL row, so it is found on its page
            for m in _clause_mentions(clause, page, d):
                m["quote"] = _clean_quote(line)
                out.append(m)
        for sentence in _sentences(body):
            last_in_sentence: dict | None = None
            for clause in _clauses(sentence):
                found = _clause_mentions(clause, page, d)
                if not found and last_in_sentence and _operator(clause, "") and len(clause.split()) <= 3:
                    # ", minimum." on its own refers back to the value before it
                    last_in_sentence["operator"] = _operator(clause)
                    last_in_sentence["explicit_op"] = True
                out += found
                if found:
                    last_in_sentence = found[-1]
    return out


def _clause_mentions(clause: str, page: int, d: dict) -> list[dict]:
    found: list[dict] = []
    taken: list[tuple[int, int]] = []  # character spans already explained
    quote = _clean_quote(clause)
    negated = bool(NEGATIONS.search(clause))

    def free(a: int, b: int) -> bool:
        return all(b <= s or a >= e for s, e in taken)

    # 1. standards: "type-tested to IEC 61439-2"
    for m in d["_standard_re"].finditer(clause):
        name = f"{m.group(1)} {m.group(2)}".strip()
        taken.append((m.start(), m.end()))
        label = _label(clause[: m.start()]) or "Complies with"
        found.append({"kind": "standard", "dimension": "standard", "value": name, "unit": "", "base": None,
                      "operator": "yes", "explicit_op": True,
                      "label": f"{label} {name}".strip(), "words": words(label) | {name.lower()},
                      "quote": quote, "page": page, "negated": negated, "start": m.start()})

    # 2. ordered scales from domain.json: "Form 4b", "IP54"
    for key, sc in d["_scales"].items():
        for m in sc["re"].finditer(clause):
            if not free(m.start(), m.end()):
                continue
            taken.append((m.start(), m.end()))
            value = m.group(1).upper() if sc.get("compare") == "digits" else m.group(1)
            value = f"{sc.get('prefix', '')}{value}" if sc.get("compare") == "digits" else value
            found.append({"kind": "scale", "dimension": f"scale:{key}", "scale": key, "value": value, "unit": "",
                          "base": None, "operator": _operator(clause, sc.get("default_operator", ">=")),
                          "explicit_op": bool(_operator(clause, "")),
                          "label": sc["label"], "words": words(sc["label"]) | words(_label(clause[: m.start()])),
                          "quote": quote, "page": page, "negated": negated, "start": m.start()})

    # 2b. tolerances and bands are ONE requirement with a range: "415 V +/- 10%", "400-440 V"
    for rg in find_ranges(clause):
        if not free(rg["start"], rg["end"]):
            continue
        taken.append((rg["start"], rg["end"]))
        before = clause[: rg["start"]]
        label = _label(before)
        labelled = bool(words(label))
        label = label if labelled else DIMENSION_LABELS.get(rg["dimension"], rg["dimension"])
        worded = "" if rg["tolerance"] else _operator(before[-40:] + " " + clause[rg["end"]:][:20], "")
        if worded == ">=":  # 'at least 10-12 weeks': the lower bound is the requirement
            op, value, extra = ">=", rg["lo"], {}
        elif worded == "<=":  # 'within 10-12 weeks': the upper bound
            op, value, extra = "<=", rg["hi"], {}
        else:
            op, value = "range", rg["value"]
            extra = {"lo": rg["lo"], "hi": rg["hi"], "tolerance": rg["tolerance"]}
        found.append({"kind": "quantity", "dimension": rg["dimension"], "value": value, "unit": rg["unit"],
                      "base": to_base(value, rg["unit"]), "operator": op, "explicit_op": True, "label": label,
                      "words": words(label) if labelled else set(), "labelled": labelled, "quote": quote,
                      "page": page, "negated": negated, "start": rg["start"], **extra})
        prev_end = rg["end"]

    # 3. quantities with units: "4000 A", "USD 420,000", "14 weeks"
    prev_end = 0
    for q in find_quantities(clause):
        if not free(q["start"], q["end"]):
            continue
        before = clause[prev_end: q["start"]]
        tail = before.split()[-1:] if before.split() else []
        if tail and tail[0].lower().strip(":") in CONDITION_WORDS:  # "at 1 m", "for 1 s": a condition
            taken.append((q["start"], q["end"]))
            continue
        nxt = clause[q["end"]:]
        after = nxt[: (re.search(r"\d", nxt).start() if re.search(r"\d", nxt) else len(nxt))]
        label = _label(re.sub(r"\b(?:at|for|@)\s+\d[\d.,]*\s*\S+", " ", clause[:q["start"]]))
        labelled = bool(words(label))
        if prev_end and re.fullmatch(r"\s*/\s*", before):  # "65 kA/1 s": the second half of one rating
            labelled = False                                # has no name of its own ("kA/" is not a label)
        label = label if labelled else DIMENSION_LABELS.get(q["dimension"], q["dimension"].replace("money_", "Amount "))
        default = ("<=" if q["dimension"].startswith("money_") and "budget" in clause.lower()
                   else d["unworded_operator"].get(q["dimension"], "="))
        found.append({"kind": "quantity", "dimension": q["dimension"], "value": q["value"], "unit": q["unit"],
                      "base": q["base"], "operator": _operator(before + " " + after, default),
                      # False = no 'minimum'/'maximum' wording: the operator is Amber's assumption, not the text's
                      "explicit_op": bool(_operator(before + " " + after, "")) or "budget" in clause.lower(),
                      "label": label, "words": words(label) if labelled else set(), "labelled": labelled,
                      "quote": quote, "page": page, "negated": negated, "start": q["start"]})
        taken.append((q["start"], q["end"]))
        prev_end = q["end"]

    # 4. bare numbers ruled by a cue: "COP not less than 6.1"
    for m in _RATIO.finditer(clause):
        if not free(m.start("num"), m.end("num")):
            continue
        label = _label(clause[: m.start()]) or "Value"
        value = float(m.group("num"))
        found.append({"kind": "ratio", "dimension": "ratio",
                      "value": value, "unit": "", "base": value, "operator": _operator(m.group("cue")),
                      "explicit_op": True,
                      "label": label, "words": words(label), "quote": quote, "page": page,
                      "negated": negated, "start": m.start()})
    return sorted(found, key=lambda f: f["start"])

"""P3 prompt hygiene (technique 11): no prompt in app/ may contain anything from our own worlds.

A prompt that names a vendor, an id, a number with its unit or a whole sentence from the seed data or from a test
world would "work" on that world and prove nothing on a new one (the same trap a held-out set exists to catch).
The scan reads, offline:
  prompts   every string assigned to a name like SYSTEM / PROMPT / TEMPLATE / INSTRUCTIONS in app/, every string given
            straight to complete_json or complete_with_tools, and prompt files (app/**/prompts/*, *.prompt)
  terms     vendor and person names, ids (PO-1004), numbers of 4 or more digits, "<number> <unit>" pairs and any
            run of six words, taken from app/seed/*.py, the test worlds (tests/*world*.py, tests/accb_docs.py) and a
            demo-pack folder when one exists
A hit fails the test and lists the prompt, where it is and the term. A deliberate, harmless overlap goes in ALLOWED.
"""
import ast
import re
from pathlib import Path

import pytest

from app.citations import _find_token_span, _fold
from app.extraction.units import find_quantities

BACKEND = Path(__file__).resolve().parent.parent
APP = BACKEND / "app"
REPO = BACKEND.parent

PROMPT_NAME = re.compile(r"(?i)(?:^|_)(?:system|prompt|prompts|template|templates|instruction|instructions)(?:_|$)")
LLM_CALLS = {"complete_json", "complete_with_tools"}
PROMPT_FILE_GLOBS = ("**/prompts/**/*.txt", "**/prompts/**/*.md", "**/prompts/**/*.json", "**/*.prompt", "**/*.j2")
SKIP_PROMPT_SOURCES = {"app/ai/fake.py"}  # a scripted test double, it holds no prompt

# Words that are names in our worlds but ordinary English or standard trade words in a prompt. Keep this short and
# justified: every entry removes protection.
ALLOWED_TERMS = {
    "project manager", "project", "construction", "electrical", "mechanical", "systems", "power", "controls",
    "demo", "alpha", "morgan", "main", "site", "form", "type", "class", "metering", "tier",
}


# ---------------------------------------------------------------- strings out of Python source
def _strings(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _target_names(node: ast.AST) -> list[str]:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    return [t.id for t in targets if isinstance(t, ast.Name)]


def prompts_in_source(source: str) -> list[tuple[str, str]]:
    """[(where, text)] for every prompt-like string in one Python file."""
    out: list[tuple[str, str]] = []
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            for name in _target_names(node):
                if PROMPT_NAME.search(name):
                    out += [(f"{name} (line {node.lineno})", s) for s in _strings(node.value)]
        elif isinstance(node, ast.Call):
            fn = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if fn in LLM_CALLS:
                for arg in node.args[:2]:
                    out += [(f"{fn} argument (line {node.lineno})", s) for s in _strings(arg)
                            if isinstance(arg, (ast.Constant, ast.JoinedStr, ast.BinOp))]
    return [(w, t) for w, t in out if t.strip()]


def collect_prompts() -> list[tuple[str, str, str]]:
    """[(file, where, text)] over app/."""
    found = []
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(BACKEND).as_posix()
        if rel in SKIP_PROMPT_SOURCES or "/seed/" in rel or "__pycache__" in rel:
            continue
        found += [(rel, w, t) for w, t in prompts_in_source(path.read_text(encoding="utf-8"))]
    for pattern in PROMPT_FILE_GLOBS:
        for path in sorted(APP.glob(pattern)):
            found.append((path.relative_to(BACKEND).as_posix(), "file", path.read_text(encoding="utf-8")))
    return found


# ---------------------------------------------------------------- what must not appear
def fixture_files() -> list[Path]:
    files = sorted((APP / "seed").glob("*.py"))
    files += sorted((BACKEND / "tests").glob("*world*.py"))
    files += [p for p in [BACKEND / "tests" / "accb_docs.py"] if p.exists()]
    files = [p for p in files if not p.name.startswith("gamma_")]
    for root in (REPO / "demo-pack", BACKEND / "demo-pack", BACKEND / "demo_pack", REPO / "docs" / "demo-pack"):
        if root.is_dir():
            files += [p for p in sorted(root.rglob("*")) if p.suffix.lower() in {".txt", ".md", ".csv", ".json"}]
    return files


def fixture_text(path: Path) -> list[str]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".py":
        return [s for s in _strings(ast.parse(raw)) if s.strip()]
    return raw.splitlines()


_ID = re.compile(r"\b[A-Z]{1,6}-[A-Z]?\d{2,6}\b")
_NAME = re.compile(r"^[A-Z][A-Za-z&'.]{2,}(?: [A-Z][A-Za-z&'.]{2,}){1,3}$")
_NUMBER = re.compile(r"(?<![\w.])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\w])|(?<![\w.,])\d{4,}(?:\.\d+)?(?![\w])")
_WORD = re.compile(r"[a-z0-9]+(?:[-'][a-z0-9]+)*")


def _numbers(text: str) -> set[str]:
    out = set()
    for m in _NUMBER.finditer(text):
        digits = m.group(0).replace(",", "")
        if re.fullmatch(r"(?:19|20)\d\d", digits):
            continue  # a year
        out.add(digits)
    return out


def collect_terms(texts: list[str]) -> dict[str, set]:
    """{"names", "ids", "numbers", "quantities", "shingles"} found in the fixture strings."""
    names, ids, numbers, quantities, shingles = set(), set(), set(), set(), set()
    for text in texts:
        ids |= set(_ID.findall(text))
        numbers |= _numbers(text)
        stripped = text.strip()
        if _NAME.match(stripped):
            low = stripped.lower()
            names.add(low)
            first = low.split()[0]
            if len(first) >= 5:
                names.add(first)
        for q in find_quantities(text):
            quantities.add((round(q["value"], 6), q["unit"].lower()))
        words = _WORD.findall(text.lower())
        for i in range(len(words) - 5):
            shingles.add(" ".join(words[i:i + 6]))
    return {"names": names - ALLOWED_TERMS, "ids": ids, "numbers": numbers, "quantities": quantities,
            "shingles": shingles}


def find_hits(prompts: list[tuple[str, str, str]], terms: dict[str, set]) -> list[str]:
    hits = []
    for file, where, text in prompts:
        folded = _fold(text)
        label = f"{file} {where}"
        for name in sorted(terms["names"]):
            if _find_token_span(folded, name) is not None:
                hits.append(f"{label}: name '{name}'")
        for id_ in sorted(terms["ids"]):
            if _find_token_span(folded, id_.lower()) is not None:
                hits.append(f"{label}: id '{id_}'")
        for n in sorted(_numbers(text) & terms["numbers"]):
            hits.append(f"{label}: number {n}")
        for q in find_quantities(text):
            if (round(q["value"], 6), q["unit"].lower()) in terms["quantities"]:
                hits.append(f"{label}: quantity '{text[q['start']:q['end']]}'")
        words = _WORD.findall(text.lower())
        for gram in sorted({" ".join(words[i:i + 6]) for i in range(len(words) - 5)} & terms["shingles"]):
            hits.append(f"{label}: sentence fragment '{gram}'")
    return hits


# ---------------------------------------------------------------- the tests
def test_the_scanner_finds_the_prompts_we_have():
    prompts = collect_prompts()
    files = {f for f, _, _ in prompts}
    assert len(prompts) >= 5, "the scanner is not finding the prompts: it would pass on anything"
    assert "app/agents/loop.py" in files and "app/agents/planner.py" in files
    assert any("extraction/requirements.py" in f for f in files)


def test_the_scanner_finds_our_world_terms():
    terms = collect_terms([s for p in fixture_files() for s in fixture_text(p)])
    assert terms["ids"], "no ids found in the seed and test worlds"
    assert terms["names"], "no names found in the seed and test worlds"
    assert any("voltline" in n for n in terms["names"])
    assert terms["quantities"] and terms["numbers"] and terms["shingles"]


def test_detector_flags_planted_leaks():
    terms = collect_terms(["Voltline Electrical Systems", "PO-1004 busway for MV-77", "Total 405,000 USD",
                           "main busbar rated 4000 A and short circuit 65 kA", "the busway is delayed by the supplier again"])
    planted = [("app/x.py", "PROMPT (line 1)",
                "Example: Voltline quoted PO-1004 at 405,000, busbar 4000 A. The busway is delayed by the supplier again.")]
    hits = " | ".join(find_hits(planted, terms))
    assert "name 'voltline electrical systems'" not in hits and "name 'voltline'" in hits
    assert "id 'PO-1004'" in hits and "number 405000" in hits and "quantity '4000 A'" in hits
    assert "sentence fragment" in hits
    clean = [("app/x.py", "PROMPT", "You read a pump data sheet. Example: flow 12 l/s at 40 m head, supplier Zephyr Ltd.")]
    assert find_hits(clean, terms) == []


def test_prompt_collection_reads_assignments_and_calls():
    src = 'SYSTEM = "alpha " + "beta"\ndef f(llm, x):\n    prompt = f"read {x} now"\n    other = "not a prompt"\n' \
          '    llm.complete_json("sys text", "user text")\n'
    got = {t for _, t in prompts_in_source(src)}
    assert {"alpha ", "beta", "read ", " now", "sys text", "user text"} <= got and "not a prompt" not in got


def test_no_prompt_contains_anything_from_our_worlds():
    terms = collect_terms([s for p in fixture_files() for s in fixture_text(p)])
    hits = find_hits(collect_prompts(), terms)
    assert not hits, "prompt text overlaps our own seed or test worlds (move the example to an unrelated trade):\n  " + \
        "\n  ".join(hits)

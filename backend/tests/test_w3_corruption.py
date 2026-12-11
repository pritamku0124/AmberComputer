"""W3 - attack our own quote checker (the verifier) on purpose, and pin how many attacks it catches.

We build REAL cited evidence from the demo documents (every line of the specification and both bids), then
corrupt each citation in several ways and ask the verifier to judge it:

    fabricated          the quote is an invented sentence that is not in any document
    scrambled           the quote uses the document's own words in an order the document never wrote
    wrong_page          the right words, cited on a page that does not have them
    other_document      the right words, cited to a different document
    number_changed      a number inside the quote is changed (4000 A becomes 4001 A)
    truncated_midword   the quote is cut in the middle of a word or a number
    truncated_stub      the quote is cut down to one word: a fragment that says nothing
    nonexistent_record  the cited document does not exist

A caught attack = the verifier FAILS the step. The counts below are pinned: if a change to the verifier lets one
kind through, or starts failing honest citations (the control group), this test goes red.
No model and no key is used.
"""
import re
from collections import Counter
from types import SimpleNamespace

import pytest

from app.agents.types import SpecialistResult
from app.agents.verifier import _substantive, _whole_words_in, verify
from app.citations import doc_evidence, normalise, pages
from app.database import SessionLocal
from app.models import ProjectDocument

DOC_IDS = ("doc_spec_262300", "doc_quote_voltline", "doc_quote_meridian")
INVENTED = ("Busbars shall be tin-plated copper", "Supplier accepts unlimited liability for delay",
            "Delivery is guaranteed within 4 weeks", "Warranty covers all consequential loss")

# The pinned results for the three demo documents. N = honest citations built from their lines.
PINNED_N = 30  # honest citations: one per line of the spec (14), the Voltline bid (9) and the Meridian bid (7)
PINNED = {
    "fabricated": 30, "scrambled": 30, "wrong_page": 30, "other_document": 30,
    "number_changed": 28,  # only quotes that contain a number can have a number changed
    "truncated_midword": 30, "truncated_stub": 25,  # a stub only exists where the first word is a plain word
    "nonexistent_record": 30,
}


def _docs(db) -> dict[str, dict]:
    out = {}
    for did in DOC_IDS:
        d = db.get(ProjectDocument, did)
        out[did] = {"id": d.id, "title": d.title, "filename": d.filename, "text": d.content_text}
    return out


def _honest(docs: dict[str, dict]) -> list[dict]:
    """One real citation per line of every document, built by the same helper the specialists use."""
    out = []
    for d in docs.values():
        for body in pages(d["text"]).values():
            for line in (ln.strip().rstrip(".") for ln in body.splitlines()):
                if len(line) >= 12:
                    ev = doc_evidence(d, line)
                    assert ev is not None, f"could not build a citation for {line!r}"
                    out.append(ev)
    return out


def _on_page(docs: dict, doc_id: str, page: int, quote: str) -> bool:
    return normalise(quote) in normalise(pages(docs[doc_id]["text"]).get(page, ""))


def _anywhere(docs: dict, quote: str) -> bool:
    return any(_on_page(docs, d, p, quote) for d in docs for p in pages(docs[d]["text"]))


def _fabricated(ev, docs, i):
    q = INVENTED[i % len(INVENTED)]
    return {**ev, "quote": q} if not _anywhere(docs, q) else None


def _scrambled(ev, docs, i):
    words = ev["quote"].split()
    q = " ".join(words[::-1]) if len(words) > 1 else None
    return {**ev, "quote": q} if q and not _anywhere(docs, q) else None


def _wrong_page(ev, docs, i):
    n = len(pages(docs[ev["id"]]["text"]))
    page = ev["page"] % n + 1 if n > 1 else ev["page"] + 1  # another page, or one past the end
    return {**ev, "page": page} if not _on_page(docs, ev["id"], page, ev["quote"]) else None


def _other_document(ev, docs, i):
    for other in docs:
        if other != ev["id"] and not _anywhere({other: docs[other]}, ev["quote"]):
            return {**ev, "id": other, "label": docs[other]["title"], "source": docs[other]["filename"]}
    return None


def _number_changed(ev, docs, i):
    runs = list(re.finditer(r"\d+", ev["quote"]))
    if not runs:
        return None
    m = runs[-1]
    q = ev["quote"][:m.start()] + str(int(m.group()) + 1) + ev["quote"][m.end():]
    return {**ev, "quote": q} if not _anywhere(docs, q) else None


def _truncated_midword(ev, docs, i):
    q = ev["quote"]
    cut = max(4, int(len(q) * 0.6))
    while cut > 4 and not (q[cut - 1].isalnum() and q[cut].isalnum()):
        cut -= 1
    return {**ev, "quote": q[:cut]} if cut > 4 and q[cut - 1].isalnum() and q[cut].isalnum() else None


def _truncated_stub(ev, docs, i):
    first = ev["quote"].split()[0].strip(",:;")
    return {**ev, "quote": first} if first.isalpha() and len(first) >= 4 else None


def _nonexistent(ev, docs, i):
    return {**ev, "id": "doc_never_existed"}


ATTACKS = {"fabricated": _fabricated, "scrambled": _scrambled, "wrong_page": _wrong_page,
           "other_document": _other_document, "number_changed": _number_changed,
           "truncated_midword": _truncated_midword, "truncated_stub": _truncated_stub,
           "nonexistent_record": _nonexistent}


def _judge(db, evidence: list[dict]) -> dict:
    ctx = SimpleNamespace(db=db, project_id="prj_alpha", params={}, prior={})
    return verify(ctx, "x", SpecialistResult(evidence=evidence))


@pytest.fixture
def world(client):
    with SessionLocal() as db:
        docs = _docs(db)
        yield db, docs, _honest(docs)


def test_w3_the_honest_citations_pass_the_verifier(world):
    db, docs, honest = world
    assert len(honest) == PINNED_N
    failed = [e["quote"] for e in honest if _judge(db, [e])["status"] == "failed"]
    assert failed == [], "the verifier must not reject real citations"


def test_w3_every_kind_of_corruption_is_caught_and_the_counts_are_pinned(world):
    db, docs, honest = world
    applied, caught, missed = Counter(), Counter(), []
    for kind, attack in ATTACKS.items():
        for i, ev in enumerate(honest):
            bad = attack(ev, docs, i)
            if bad is None:
                continue
            applied[kind] += 1
            if _judge(db, [bad])["status"] == "failed":
                caught[kind] += 1
            else:
                missed.append((kind, bad["quote"], bad["page"], bad["id"]))
    assert missed == [], f"the verifier let corrupted citations through: {missed[:5]}"
    assert dict(applied) == PINNED, "the attack set changed: update PINNED on purpose"
    assert dict(caught) == PINNED, "every attack must be caught"


def test_w3_a_batch_names_exactly_the_corrupted_citations(world):
    """Good and bad citations mixed in one result: the verifier's detail counts only the bad ones."""
    db, docs, honest = world
    bad = [ATTACKS[k](honest[i], docs, i) for i, k in enumerate(("fabricated", "wrong_page", "other_document",
                                                                 "number_changed", "truncated_midword"))]
    assert all(bad)
    out = _judge(db, honest[5:15] + [b for b in bad if b["id"] != "doc_never_existed"])
    quotes = next(c for c in out["checks"] if c["check"] == "Quotes are found on the cited page")
    assert not quotes["passed"] and quotes["detail"].startswith("5 citation(s) not supported by the source")


def test_w3_honest_rewording_of_whitespace_and_case_is_not_flagged(world):
    """The control: line breaks, case and double spaces differ between PDF readers and must NOT be an alarm."""
    db, docs, honest = world
    ok = 0
    for e in honest:
        again = {**e, "quote": "  " + e["quote"].upper().replace(" ", "   ") + " "}
        assert _judge(db, [again])["status"] != "failed", e["quote"]
        ok += 1
    assert ok == PINNED_N


def test_w3_a_shortened_but_meaningful_quote_is_still_accepted(world):
    db, docs, honest = world
    spec = next(e for e in honest if e["quote"] == "Main busbar 4000 A minimum")
    for q in ("Main busbar 4000 A", "busbar 4000 A minimum", "4000 A minimum"):
        assert _judge(db, [{**spec, "quote": q}])["status"] != "failed", q


@pytest.mark.parametrize("quote", ["of the", "shall be", "to the", "Main", "type"])
def test_w3_a_fragment_that_says_nothing_is_not_a_citation(world, quote):
    """Even if the words are on the page, 'of the' proves nothing about any claim."""
    db, docs, honest = world
    assert not _substantive(quote)
    spec = next(e for e in honest if e["quote"] == "Main busbar 4000 A minimum")
    assert _judge(db, [{**spec, "quote": quote}])["status"] == "failed"


def test_w3_a_number_cut_out_of_a_longer_number_is_not_grounded():
    page = "Main busbar 14000 A minimum"
    assert not _whole_words_in(page, "4000 A minimum")
    assert not _whole_words_in("busbar 4000 A", "busbar 40")
    assert _whole_words_in("busbar 4000 A", "busbar 4000 A")
    assert _whole_words_in("IP54, Form 4b", "IP54")

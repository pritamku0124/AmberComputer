"""Document tools: search, read and extract information from project documents."""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.extraction.bid_review import spec_commercial
from app.extraction.bids import extract_bid
from app.extraction.compare import check
from app.extraction.offers import commercial, rules_offer
from app.extraction.requirements import describe, rules_requirements
from app.extraction.unit_convert import conversion, power_factor_in
from app.models import ProjectDocument
from app.tools.runner import tool

STOPWORDS = {"the", "and", "for", "all", "any", "with", "that", "this", "from", "our", "are", "which",
             "review", "find", "check", "identify", "prepare", "every", "project", "alpha"}


def _doc_ref(d: ProjectDocument) -> dict:
    return {"id": d.id, "title": d.title, "filename": d.filename, "doc_type": d.doc_type}


@tool("search_documents", "Search project files by keywords", "document")
def search_documents(db: Session, project_id: str, query: str, doc_type: str | None = None, limit: int = 5) -> dict:
    terms = [t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) > 2 and t not in STOPWORDS]
    stmt = select(ProjectDocument).where(ProjectDocument.project_id == project_id)
    if doc_type:
        stmt = stmt.where(ProjectDocument.doc_type == doc_type)
    scored = []
    for d in db.scalars(stmt):
        hay = f"{d.title} {d.filename} {' '.join(d.tags or [])} {d.content_text}".lower()
        score = sum(hay.count(t) for t in terms)
        if score:
            idx = min((hay.find(t) for t in terms if t in hay), default=0)
            snippet = d.content_text[max(0, idx - 40): idx + 160]
            scored.append((score, {**_doc_ref(d), "score": score, "snippet": snippet}))
    scored.sort(key=lambda x: -x[0])
    results = [r for _, r in scored[:limit]]
    return {
        "results": results,
        "_summary": f"{len(results)} matching document(s) for '{query}'",
        "_message": f"Searched project documents for '{query}' - {len(results)} found",
    }


@tool("read_document", "Read the text of a project document", "document")
def read_document(db: Session, project_id: str, document_id: str) -> dict:
    d = db.get(ProjectDocument, document_id)
    if not d or d.project_id != project_id:
        raise ValueError(f"Document {document_id} not found in this project")
    return {**_doc_ref(d), "text": d.content_text,
            "_summary": f"Read {d.filename} ({len(d.content_text)} characters)",
            "_message": f"Read document '{d.title}'"}


def _doc(db: Session, project_id: str, document_id: str) -> ProjectDocument:
    d = db.get(ProjectDocument, document_id)
    if not d or d.project_id != project_id:
        raise ValueError(f"Document {document_id} not found in this project")
    return d


@tool("extract_spec_requirements",
      "Extract measurable requirements from a specification or datasheet (any trade), each with its page and "
      "exact quote", "document")
def extract_spec_requirements(db: Session, project_id: str, document_id: str) -> dict:
    """The general rules reader - no trade-specific patterns. (An AI reader, when configured, runs in the
    Document Intelligence Agent and this reader becomes its second opinion.)"""
    d = _doc(db, project_id, document_id)
    reqs = rules_requirements(d.content_text)
    return {"document": _doc_ref(d), "requirements": reqs, "unreadable": not d.content_text.strip(),
            "warning": (d.meta or {}).get("warning"),
            "commercial": spec_commercial(d.content_text, today=clock.today(db)),  # validity, retention, need date...
            "_summary": f"Extracted {len(reqs)} requirements from {d.filename}, each with page and quote",
            "_message": f"Extracted {len(reqs)} measurable requirements from '{d.title}'"}


@tool("check_offer_against_spec",
      "Read a quotation/offer document and check what it offers against a specification's requirements "
      "(each offered value is quoted with its page; values not stated are 'unknown', not 'fail')", "document")
def check_offer_against_spec(db: Session, project_id: str, document_id: str, spec_document_id: str) -> dict:
    bid, spec = _doc(db, project_id, document_id), _doc(db, project_id, spec_document_id)
    reqs = rules_requirements(spec.content_text)
    offers = rules_offer(bid.content_text, reqs)
    pf = power_factor_in(bid.content_text)  # a stated power factor lets kVA be compared with kW
    checks = []
    for r in reqs:
        offer = offers[r["key"]]
        got = check(r, offer, power_factor=pf[0] if pf else None)
        conv = conversion(r, offer, pf[0] if pf else None) if offer else None
        checks.append({"requirement": r["label"], "key": r["key"], "required": describe(r), "offered": offer, **got,
                       # what the bid says about this line, in a word: never 'complies' for a value it does not state
                       "verdict": {"pass": "complies", "fail": "deviates"}.get(got["result"])
                                  or ("not stated" if offer is None else "cannot be compared"),
                       **({"conversion": conv["text"] + (f" ({conv['factor']})" if conv.get("factor") else "")}
                          if conv else {})})
    terms = commercial(bid.content_text)
    all_terms = extract_bid(bid.content_text, filename=bid.filename, today=clock.today(db))
    fails = sum(c["result"] == "fail" for c in checks)
    unknown = sum(c["result"] == "unknown" for c in checks)
    return {"offer_document": _doc_ref(bid), "spec_document": _doc_ref(spec), "commercial": terms, "terms": all_terms, "checks": checks,
            "_summary": f"{len(checks)} requirements: {len(checks) - fails - unknown} met, {fails} not met, "
                        f"{unknown} not stated",
            "_message": f"Checked '{bid.title}' against '{spec.title}'"}

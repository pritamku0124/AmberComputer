"""Read a package name and a named quotation out of a plain-English request, and check both against the records.

package_phrase()   "compare the bids for the booster pump package", "booster pump package bids", "quotes for pumps"
                   all give the package; each candidate is checked against the project's own package names,
                   quotation and specification titles and purchase order descriptions (no fixed word list).
named_documents()  "pull the commercial terms from the <vendor> quote" with nothing attached: finds that document
                   in the project. One match is read, several are listed in one question, none is said plainly.
plan_context()     what the planner needs from the project, in one small dict. The planner itself stays pure.

Nothing here knows a product, a vendor or a project: names come from the records of the project being planned.
"""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ProjectDocument, Quotation, Vendor

_KIND_STEMS = frozenset("procurement package quotation quote bid tender offer proposal specification spec".split())
# words that are never part of a package name
_STOP = frozenset("""
the a an this that these those our all my your its their each every any both other another same new latest
final revised original best lowest cheapest highest price prices pricing cost costs total
compare comparing review check get send chase draft pull extract read open show find list give make do see
rank recommend recommendation evaluate evaluating assess analyse analyze choose pick select order buy
vendor vendors supplier suppliers contractor contractors subcontractor subcontractors technical commercial
project job please then also and or but of for on in to from with by at as is are be was were has have had
we i you me us it they what which who how when where why whether if so than about between against over under
late overdue pending outstanding received missing open closed every two three four five six seven eight nine ten
one first second third next last current existing full complete short long main whole
""".split())
_KIND = r"(?:procurement|packages?|quotations?|quotes?|bids?|tenders?|offers?|proposals?|specifications?|specs?)"
_ASKED_FOR = r"(?:bids?|quotes?|quotations?|tenders?|offers?|proposals?|pricing|prices?)"
_TAIL = (r"(?=\s+(?:package|packages|procurement|bids?|quotes?|quotations?|and|to|from|against|with|by|within|so|"
         r"then|before|please|in|for|on|that|which|as|vs|versus)\b|[.,;:?!()]|$)")
_P_FOR = re.compile(rf"\b{_ASKED_FOR}\s+(?:for|on|of)\s+((?:[a-z][a-z\-]+\s+){{0,3}}?[a-z][a-z\-]+?){_TAIL}")
_P_BEFORE = re.compile(rf"((?:[a-z][a-z\-]+\s+){{0,3}}[a-z][a-z\-]+)\s+{_KIND}\b")
_P_FOR_KIND = re.compile(rf"\bfor\s+(?:the\s+)?((?:[a-z][a-z\-]+\s+){{0,3}}?[a-z][a-z\-]+?)\s+{_KIND}\b")
# no kind word at all ("a supplier for the cooling tower", "procurement of chillers"): only believed when the
# project's own records contain the words
_P_OF = re.compile(rf"\b(?:procurement|purchase|supply|tender|order|buy)\s+(?:of|for)\s+(?:the\s+)?"
                   rf"((?:[a-z][a-z\-]+\s+){{0,3}}?[a-z][a-z\-]+?){_TAIL}")
_P_FOR_ANY = re.compile(rf"\bfor\s+(?:the\s+)?((?:[a-z][a-z\-]+\s+){{0,3}}?[a-z][a-z\-]+?){_TAIL}")
_PROCUREMENT_WORDS = re.compile(r"\b(?:quot|bids?\b|tender|offers?\b|proposals?\b|packages?\b|procure|specification|"
                                r"specs?\b|recommend|supplier|purchase|order(?:ed)?\b|buy)")


def _words(s: str) -> list[str]:
    return [w for w in re.findall(r"[a-z]{2,}", s.lower().replace("-", " "))]


def _stem(w: str) -> str:
    """'pumps' -> 'pump', 'batteries' -> 'battery', 'switches' -> 'switch': enough to match plural to singular."""
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("ches", "shes", "sses", "xes", "zes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def _trim(phrase: str, vendor_words: frozenset[str]) -> str | None:
    """The words of the package name: drop leading filler, stop at the first filler or vendor word."""
    ws = phrase.lower().replace("-", " ").split()
    while ws and (ws[0] in _STOP or ws[0] in vendor_words):
        ws.pop(0)
    out: list[str] = []
    for w in ws:
        if w in _STOP or w in vendor_words or not re.fullmatch(r"[a-z]{2,}", w):
            break
        out.append(w)
    while out and _stem(out[-1]) in _KIND_STEMS:  # "booster pump package" -> "booster pump"
        out.pop()
    return " ".join(out[:3]) or None


def _significant(name: str) -> set[str]:
    return {_stem(w) for w in _words(name) if len(w) >= 3 and w not in _STOP}


def phrase_candidates(text: str, vendor_words: set[str] | frozenset[str] | None = None) -> list[tuple[str, bool]]:
    """The package phrases a request could mean, best first, as (words, has_a_kind_word).

    Word orders handled: "<X> package|bids|quotes", "bids|quotes for [the] <X>", "for the <X> package", and,
    when the project's records can confirm them, "procurement of <X>" and "for the <X>"."""
    text = (text or "").lower()
    vw = frozenset(vendor_words or ())
    out: list[tuple[str, bool]] = []

    def add(rx: re.Pattern, strong: bool, first_only: bool = False) -> None:
        for m in rx.finditer(text):
            cand = _trim(m.group(1), vw)
            if cand and (cand, strong) not in out:
                out.append((cand, strong))
                if first_only:
                    return

    for rx in (_P_FOR, _P_FOR_KIND):  # "for X" names what the bids are FOR, so it beats a bare "<X> bids"
        add(rx, True)
    before = []
    for m in _P_BEFORE.finditer(text):
        cand = _trim(m.group(1), vw)
        if cand:
            before.append((m.start(1), cand))
    for _, cand in sorted(before):
        if (cand, True) not in out:
            out.append((cand, True))
    add(_P_OF, False)
    add(_P_FOR_ANY, False)
    return out


def _record_words(records: dict | None) -> dict[str, dict[str, str]]:
    """source -> {stem: word as the record writes it}, from the project's package names, quotation documents,
    specification titles and purchase order descriptions."""
    out: dict[str, dict[str, str]] = {}
    for source, key in (("packages", "packages"), ("documents", "documents"), ("orders", "purchase_orders")):
        words: dict[str, str] = {}
        for name in (records or {}).get(key) or []:
            for w in _words(str(name)):
                if w not in _STOP:
                    words.setdefault(_stem(w), w)
        out[source] = words
    return out


def _check_against_records(words: list[str], records: dict) -> str | None:
    """The phrase, kept only as far as the project's records back it. Quotation package names win (the packages
    being bid); document titles and purchase order descriptions confirm it otherwise. Words no record uses are
    dropped, and a word is written the way the records write it ('pumps' -> 'pump') so a plain substring search
    of the package names finds it."""
    names = [str(n) for n in records.get("packages") or []]
    want = {_stem(w): w for w in words if len(w) >= 2}
    scored = []
    for n in names:
        have = {_stem(w): w for w in _words(n)}
        scored.append((len(want.keys() & have.keys()), have))
    best = max((s for s, _ in scored), default=0)
    if best:
        forms: dict[str, list[str]] = {}
        for s, have in scored:
            if s == best:
                for k in want.keys() & have.keys():
                    forms.setdefault(k, [want[k]]).append(have[k])

        def pick(fs: list[str]) -> str:
            common = [f for f in fs if all(g.startswith(f) for g in fs)]
            return min(common, key=len) if common else fs[1]

        return " ".join(pick(forms[_stem(w)]) for w in words if _stem(w) in forms) or None
    vocab = _record_words(records)
    other = {**vocab["orders"], **vocab["documents"]}
    kept = [w for w in words if _stem(w) in other]
    return " ".join(dict.fromkeys(kept)) or None


def check_package(phrase: str | None, records: dict | None) -> str | None:
    """A package name from elsewhere (an AI model), kept only as far as the project's records back it, or None."""
    words = _words(phrase or "")
    if not words or not records:
        return None
    return _check_against_records(words, records)


def _from_records(text: str, records: dict) -> str | None:
    """No usable phrase in the request: a record whose words the request uses. Only when exactly one record
    (best match) fits, and only for requests about quotations, specifications or ordering."""
    if not _PROCUREMENT_WORDS.search(text):
        return None
    have = {_stem(w) for w in _words(text) if w not in _STOP}
    for key in ("packages", "documents", "purchase_orders"):
        scored = [(len(_significant(n) & have), n) for n in records.get(key) or []]
        best = max((s for s, _ in scored), default=0)
        if not best:
            continue
        winners = {" ".join(sorted(_significant(n))) for s, n in scored if s == best}
        if len(winners) == 1:
            name = next(n for s, n in scored if s == best)
            keep = _significant(name) & have
            return " ".join(w for w in _words(name) if _stem(w) in keep) or None
    return None


def package_phrase(text: str, packages: list[str] | None = None, vendor_words: set[str] | None = None,
                   records: dict | None = None) -> str | None:
    """The package the request is about, or None.

    Without records it is the user's own words (the first phrase with a kind word: "package", "bids" ...).
    With the project's records ({packages, documents, purchase_orders, vendor_words}) every candidate is checked
    against them; one that no record backs is kept only when nothing else is found, never preferred."""
    text = (text or "").lower()
    recs = dict(records or {})
    if packages and "packages" not in recs:
        recs["packages"] = packages
    vw = set(vendor_words or ()) | set(recs.get("vendor_words") or ())
    cands = phrase_candidates(text, vw)
    has_records = any(recs.get(k) for k in ("packages", "documents", "purchase_orders"))
    if not has_records:
        return next((c for c, strong in cands if strong), None)
    for phrase, _strong in cands:
        hit = _check_against_records(phrase.split(), recs)
        if hit:
            return hit
    if (hit := _from_records(text, recs)):
        return hit
    return next((c for c, strong in cands if strong), None)  # unconfirmed: the user's own words, reported as such


# ---------------------------------------------------------------- a quotation named but not attached
# singular only: "the Acme quote" names one document, "the quotes for the pumps" asks about a set of them
_DOC_KIND = re.compile(r"\b(?:quote|quotation|bid|proposal|offer|tender)\b")
_READ_CUE = re.compile(r"\b(?:pull|extract|read|open|summari[sz]e|go\s+through|look\s+(?:at|in|up)|show|get|find|"
                       r"what(?:'s|\s+is|\s+does|\s+are)|terms?\s+(?:from|in|of|on)|retention|warranty|validity|"
                       r"payment|commercial\s+terms|exclusions?|incoterms?|lead\s*time\s+(?:in|from|on))\b")
_GOAL_CUE = re.compile(r"\b(?:compare|rank|recommend|evaluate|choose|pick|select|order|purchase|buy|draft|award|"
                       r"cheapest|lowest|best)\b")
_GENERIC_NAME = frozenset("""systems system electrical mechanical power services service industries industry group
ltd limited inc llc plc company co corp corporation engineering solutions supply supplies trading contracting
contractors construction technologies technology international global national enterprises associates partners
holdings manufacturing equipment and the of""".split())
_DOC_WORD = re.compile(r"quot|bid|proposal|offer|tender", re.I)


def _vendor_keys(name: str) -> set[str]:
    full = " ".join(_words(name))
    keys = {full} if full else set()
    keys |= {w for w in _words(name) if len(w) >= 4 and w not in _GENERIC_NAME and w not in _STOP}
    return keys


def vendor_words(db: Session, project_id: str) -> set[str]:
    out: set[str] = set()
    for name in db.scalars(select(Vendor.name).where(Vendor.project_id == project_id)):
        out |= {k for k in _vendor_keys(name) if " " not in k}
    return out


_NAMED_QUOTE = re.compile(r"\b(?:the|our|that|this|a|an)\s+((?:[a-z][a-z0-9&.\-]+\s+){0,2}[a-z][a-z0-9&.\-]+)\s+"
                          r"(?:quote|quotation|bid|offer|proposal|tender)\b")
_NOT_A_NAME = frozenset("attached uploaded enclosed above below latest recent earlier previous supplier's vendor's "
                        "terms term details detail document file".split())


def _unknown_name(db: Session, project_id: str, low: str, docs: list, vendors: list) -> str | None:
    """'the Zephyrion quote' where no document, vendor, quotation package or purchase order uses that name:
    the words the request used, so the answer can say plainly that nothing by that name is on file. None when the
    request names nothing in particular ('the quote') or names something the project does have records of."""
    known: set[str] = set()
    for d in docs:
        known |= {_stem(w) for w in _words(f"{d.title} {d.filename}")}
    for v in vendors:
        known |= {_stem(w) for w in _words(v.name)}
    known |= {_stem(w) for p in db.scalars(select(Quotation.package).where(Quotation.project_id == project_id))
              for w in _words(p)}
    for m in _NAMED_QUOTE.finditer(low):
        words = [w for w in m.group(1).replace("-", " ").split()
                 if re.fullmatch(r"[a-z]{3,}", w) and w not in _STOP and w not in _NOT_A_NAME]
        if words and not any(_stem(w) in known for w in words):
            return " ".join(words)
    return None


def named_documents(db: Session, project_id: str, text: str) -> dict | None:
    """When the request asks to read a quotation it does not attach, find it among the project's documents.

    Returns None when the request does not do that (so nothing changes for other jobs). Otherwise:
    {"matches": [...], "on_file": [...], "who": str, "phrase": str}. A match is {id, title, filename, doc_type}."""
    low = (text or "").lower()
    if not _DOC_KIND.search(low) or not _READ_CUE.search(low) or _GOAL_CUE.search(low):
        return None
    vendors = list(db.scalars(select(Vendor).where(Vendor.project_id == project_id)))
    named = [v for v in vendors if any(re.search(rf"\b{re.escape(k)}\b", low) for k in _vendor_keys(v.name))]
    if len(named) > 1:
        return None  # two vendors named: that is a comparison, not "read this document"
    docs = list(db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == project_id)))

    def row(d: ProjectDocument) -> dict:
        return {"id": d.id, "title": d.title, "filename": d.filename, "doc_type": d.doc_type}

    def is_bid(d: ProjectDocument) -> bool:
        return d.doc_type == "quotation" or bool(_DOC_WORD.search(f"{d.title} {d.filename}"))

    bids = [d for d in docs if is_bid(d)]
    if named:
        v = named[0]
        keys = _vendor_keys(v.name)

        def mentions(d: ProjectDocument, head: bool) -> bool:
            hay = f"{d.title} {d.filename}".lower() + (" " + (d.content_text or "")[:2000].lower() if head else "")
            return any(re.search(rf"\b{re.escape(k)}\b", hay) for k in keys)

        matches = [d for d in bids if mentions(d, True)] or [d for d in docs if mentions(d, False)]
        who, phrase = v.name, v.name
    else:
        want = {w for w in _words(low) if len(w) >= 4 and w not in _STOP and not _DOC_KIND.fullmatch(w)}
        want -= {"terms", "term", "document", "documents", "file", "files", "attached", "details", "detail",
                 "number", "date", "from", "pull", "extract"}
        scored = []
        for d in bids:
            overlap = want & set(_words(f"{d.title} {d.filename}"))
            if overlap:
                scored.append((len(overlap), d))
        if not scored:
            unknown = _unknown_name(db, project_id, low, docs, vendors)
            if unknown is None:
                return None  # nothing in the words points at any document: do not invent a search
            return {"matches": [], "on_file": [row(d) for d in bids], "who": "", "phrase": unknown}
        top = max(s for s, _ in scored)
        matches = [d for s, d in scored if s == top]
        who, phrase = "", " ".join(sorted(want))
    return {"matches": [row(d) for d in matches], "on_file": [row(d) for d in bids], "who": who, "phrase": phrase}


def plan_context(db: Session, project_id: str, text: str) -> dict:
    """What the planner may learn about the project: package names, vendor words and a named document."""
    from app.models import PurchaseOrder

    packages = sorted({p for p in db.scalars(select(Quotation.package).where(Quotation.project_id == project_id))})
    titles = sorted({t for t, dt in db.execute(select(ProjectDocument.title, ProjectDocument.doc_type).where(
        ProjectDocument.project_id == project_id)) if dt in ("specification", "quotation")})
    orders = sorted({d for d in db.scalars(select(PurchaseOrder.description).where(
        PurchaseOrder.project_id == project_id)) if d})
    return {"packages": packages, "documents": titles, "purchase_orders": orders,
            "vendor_words": sorted(vendor_words(db, project_id)),
            "named_document": named_documents(db, project_id, text)}


def locate_question(found: dict) -> str:
    """One question that lists the candidate documents, or the plain statement that there are none."""
    ms = found["matches"]
    who = f" for {found['who']}" if found.get("who") else ""
    if not ms:
        on = "; ".join(d["title"] for d in found["on_file"][:6])
        return (f"No quotation{who} was found among the project documents."
                + (f" Quotations on file: {on}." if on else " There are no quotations on file."))
    options = "; ".join(f"{d['title']} ({d['filename']})" for d in ms[:6])
    return f"{len(ms)} documents{who} could be the one you mean: {options}. Which one should Amber read?"

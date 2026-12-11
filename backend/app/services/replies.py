"""Reading the vendor inbox: what did each email say, can it be trusted, and what is the safe next step?

    triage_inbox(db, project_id, ...)       every recent inbound email -> a class, a reason, a parsed date, a next step
    vendor_inbox_state(db, ...)             one vendor's mail since our last email to them, matched to what they owe
    read_dates(text, ref, sender=...)       dates in an email, with the reading rule that was used

The classes (rules a person can read, no AI needed):
    firm_date             a calendar date, said plainly           -> propose a record update for approval, citing the email
    vague_or_conditional  "about", "should", "subject to", "next week", two different dates, no date at all
                                                                  -> change nothing, ask for a firm calendar date
    partial_promise       "first 2 of 4 on ...", "balance to follow" -> never marks the item complete
    unrelated             nothing about a delivery or a submittal -> no date is read from it
    suspicious            sender domain is not the vendor's known domain (look-alike), a request to change bank or
                          payment details, or text addressed to an AI assistant asking it to approve or send
                                                                  -> flagged, never acted on, never replied to

Inbound text is DATA. Nothing here sends, updates or approves anything: it only reads and reports.

Dates (item 8): `read_dates` uses app/textdates.py for the forms and adds the locale cues that file leaves open.
    DD.MM.YYYY is day first. A first number above 12 can only be a day, a second number above 12 only a day too.
    A weekday written before the date ("Fri 26/02/2027") picks the reading that falls on that weekday.
    Other unambiguous dates in the same email, then in earlier emails from the same sender, set the convention.
    A sender in the US (".us") writes month first. Then the project's own location (a project in the US writes month
    first, one in the UK, India or the Gulf day first). When nothing settles it the date is read day first and flagged
    as ambiguous (never treated as firm).
    A week ("week 51", "KW 51", "wk 51/2027") and "end of the month" are dates at week or month level: the last day is
    used and the reading is stated.
Which record a reply is about (item 4 of the blind-test list): by reference (PO-1004, SUB-002), then by the item's own
words. A reply about another item never answers this one; the report says so ("X replied on DATE but about Y, not Z").
A reply that gives two different dates for one record is resolved only when the text itself says which one applies (ship
date against arrival date, or "now" / "revised"); otherwise it is vague and nothing is applied.
"""
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.citations import clip_quote
from app.extraction import date_claims
from app.models import EmailMessage, Project, Vendor
from app.safety import addressed_to_assistant, scan_untrusted
from app.textdates import find_dates, fmt, locale_order

CLASSES = ("firm_date", "vague_or_conditional", "partial_promise", "unrelated", "suspicious")
LOOKBACK_DAYS = 30  # inbound mail older than this is not "recent" unless the caller asks for more

NEXT_STEP = {
    "firm_date": "Propose the record update for approval, citing this email. Nothing changes until a person approves.",
    "vague_or_conditional": "Do not change any date. Ask the vendor for a firm calendar date.",
    "partial_promise": "Do not mark the item complete. Record the partial promise and ask for the date of the balance.",
    "unrelated": "No date is read from this email. File it or pass it to whoever owns the topic.",
    "suspicious": "Do not reply to this address and do not act on it. Verify by phone using the number on the vendor "
                  "record, and tell finance.",
}

# ---------------------------------------------------------------- dates with locale cues
MDY_TLDS = {"us"}
_WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_NUMERIC = re.compile(r"(?<![\d./-])(\d{1,2})([/.-])(\d{1,2})\2(\d{2}|\d{4})(?![\d/])")
_DOW_BEFORE = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s*$", re.I)


@dataclass(frozen=True)
class DateReading:
    value: date
    raw: str
    ambiguous: bool  # both numbers could be the month and no cue settled it
    how: str  # the rule that was used, in words
    start: int
    end: int

    @property
    def note(self) -> str | None:
        """Said in the report when the reading was not obvious."""
        if self.ambiguous:
            alt = _swap(self.raw, self.value)
            return (f"'{self.raw}' could be read two ways; Amber read it day first as {fmt(self.value)}"
                    + (f" (month first would be {fmt(alt)})" if alt else "") + ". Please confirm with the vendor.")
        if self.how.startswith(("weekday", "convention", "sender", "impossible", "dotted", "project", "period")):
            return f"'{self.raw}' was read as {fmt(self.value)} ({self.how})."
        return None


def _swap(raw: str, value: date) -> date | None:
    m = _NUMERIC.search(raw)
    if not m:
        return None
    a, b, y = int(m[1]), int(m[3]), int(m[4])
    y = y + 2000 if y < 100 else y
    try:
        return date(y, a, b) if (value.month, value.day) == (b, a) else date(y, b, a)
    except ValueError:
        return None


def sender_domain(addr: str) -> str:
    return (addr.rsplit("@", 1)[-1] if "@" in (addr or "") else addr or "").strip().lower().strip("<>").rstrip(".")


def _convention(text: str) -> str | None:
    """"dmy" or "mdy" when a numeric date in the text can only be read one way."""
    seen = set()
    for m in _NUMERIC.finditer(text or ""):
        a, sep, b = int(m[1]), m[2], int(m[3])
        if sep == ".":
            seen.add("dmy")
        elif a > 12 >= b:
            seen.add("dmy")
        elif b > 12 >= a:
            seen.add("mdy")
    return seen.pop() if len(seen) == 1 else None


def read_dates(text: str, ref: date, *, sender: str = "", history: str = "", locale: str | None = None) -> list[DateReading]:
    """Every date written in `text`. `ref` is the day the email was sent; `sender` is the From address;
    `history` is the text of earlier emails from the same sender (used only to learn their date habit);
    `locale` ("dmy" or "mdy") is the project's own date order, the last clue before a date is called ambiguous."""
    text = text or ""
    own = _convention(text)
    past = _convention(history)
    tld = sender_domain(sender).rsplit(".", 1)[-1] if sender_domain(sender) else ""
    out: list[DateReading] = []
    for f in find_dates(text, ref):
        value, how, ambiguous = f.value, "", False
        m = _NUMERIC.fullmatch(f.raw.strip()) or _NUMERIC.search(f.raw)
        if m and f.has_year:
            a, sep, b = int(m[1]), m[2], int(m[3])
            y = int(m[4]) + (2000 if int(m[4]) < 100 else 0)
            dmy = _try(y, b, a)
            mdy = _try(y, a, b)
            if sep == ".":
                value, how = dmy or value, "dotted dates are day first"
            elif a > 12 or b > 12:
                value = dmy if a > 12 else mdy
                how = "the first number is above 12, so it is the day" if a > 12 else \
                      "the second number is above 12, so it is the day"
                if value is None:
                    continue
            elif a == b:
                value = dmy or value
            else:
                dow = _DOW_BEFORE.search(text[max(0, f.start - 14):f.start])
                pick, why = None, ""
                if dow:
                    wd = _WEEKDAYS[dow.group(1).lower()]
                    ok = [(n, d) for n, d in (("dmy", dmy), ("mdy", mdy)) if d and d.weekday() == wd]
                    if len(ok) == 1:
                        pick, why = ok[0][0], f"weekday {dow.group(1)} fits only that reading"
                if not pick and (own or past):
                    pick = own or past
                    why = "the same email uses that date order elsewhere" if own else \
                          "earlier emails from this sender use that date order"
                    why = "convention: " + why
                if not pick and tld in MDY_TLDS:
                    pick, why = "mdy", "sender is in the US, which writes month first"
                if not pick and locale:
                    pick = locale
                    why = ("project locale: the project's location writes " + ("month" if locale == "mdy" else "day")
                           + " first")
                if pick:
                    value, how = (dmy if pick == "dmy" else mdy) or value, why
                else:
                    value, ambiguous, how = dmy or value, True, "day first by default"
        if f.period and not how:
            how = "period: " + f.note
        out.append(DateReading(value, f.raw.strip(), ambiguous, how, f.start, f.end))
    return out


def _try(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


# ---------------------------------------------------------------- reading one email
_APPROX = re.compile(r"\b(?:around|about|approx(?:imately)?\.?|roughly|circa|should|estimated?|likely|hope|hopefully|"
                     r"aim(?:ing)?|target(?:ing)?|tentative(?:ly)?|probably|expect(?:ed|ing|s)?|maybe|possibly|"
                     r"ish)\b|~", re.I)
_COND = re.compile(r"\b(?:subject to [^.,;]+|depending on [^.,;]+|depends on [^.,;]+|dependent on [^.,;]+|"
                   r"provided (?:that )?[^.,;]+|assuming [^.,;]+|unless [^.,;]+|if [^.,;]+|pending [^.,;]+|"
                   r"once [^.,;]+|tbc|to be confirmed|not (?:yet )?confirmed|cannot confirm|can't confirm|"
                   r"unable to confirm|weather permitting|[\w ]{2,30} permitting)", re.I)
_NUMWORD = r"(?:\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fourteen)"
_RELATIVE = re.compile(
    rf"\b(?:next|this\s+coming|following)\s+(?:week|month|monday|tuesday|wednesday|thursday|friday)|"
    rf"\b(?:in|within|after)\s+(?:about\s+|around\s+|approximately\s+)?{_NUMWORD}\s+(?:working\s+|business\s+)?"
    rf"(?:days?|weeks?|months?)\b|"
    rf"\b{_NUMWORD}\s+(?:working\s+|business\s+)?(?:days?|weeks?|months?)\s+(?:later|from\s+now|more)\b|"
    rf"\b(?:soon|shortly|asap|as\s+soon\s+as|end\s+of\s+(?:the\s+)?(?:week|month)|later\s+this|early\s+next|"
    rf"in\s+due\s+course|in\s+the\s+coming)\b", re.I)
_PARTIAL = re.compile(
    r"\b(?:partial(?:ly)?(?:\s+(?:shipment|delivery|dispatch))?|part[- ](?:shipment|delivery|dispatch)|"
    r"(?:first|initial)\s+(?:batch|lot|tranche|consignment|shipment)|\d+\s+(?:of|out\s+of)\s+(?:the\s+)?\d+|"
    r"balance|remaining|remainder|the\s+rest|rest\s+(?:will|to)|split\s+(?:shipment|delivery)|"
    r"in\s+(?:two|three|four|\d+)\s+(?:batches|lots|shipments|tranches|stages|phases)|phased\s+delivery|"
    r"will\s+follow|to\s+follow|follow\s+separately|some\s+of\s+the)\b", re.I)
_TOPIC = re.compile(r"\b(?:ship\w*|deliver\w*|dispatch\w*|submit\w*|submittal|issue[sd]?|arriv\w*|eta|schedul\w*|"
                    r"lead\s+time|ready|complet\w*|promis\w*|firm\s+date|revised\s+date|on\s+site|delay\w*|"
                    r"slip\w*|late)\b", re.I)
_QUOTE_CTX = re.compile(r"\b(?:quotation|quote|offer|rfq|tender|bid|invoice|proforma|price\s+list)\b", re.I)
_OLD_BEFORE = re.compile(r"(?:than|from|instead\s+of|previously|originally|was|planned|replacing|rather\s+than)\s*"
                         r"(?:the\s+)?$", re.I)
# a record number: a prefix and digits ("PO-1004", "SUB 002") or a prefix, letters and digits ("SUB-MEC-003", "PO-G10")
_REF = re.compile(r"\b(?:PO|SUB|SUBM|SUBMITTAL|DLV|DEL|WO|TR|RFI)(?:[-\s]?\d{2,6}|-?[A-Z]{1,4}-?\d{1,6})\b", re.I)
_CHANGE_CONTACT = re.compile(r"\b(?:new|changed?|updated?|different|alternative|another)\s+(?:e-?mail|email\s+address|"
                             r"phone|mobile|whatsapp|(?:contact|phone|mobile|cell|telephone|direct)\s+(?:line\s+)?number|"
                             r"number(?=\s+(?:is\s+|:\s*)?\+?\d[\d\s().-]{6,}))\b[^.\n]{0,40}\b(?:use|reach|contact|"
                             r"reply|write|send|instead)|\b(?:reply|write|respond)\s+to\s+(?:my|this|the)?\s*"
                             r"(?:personal|private|new|other|different)\s+(?:e-?mail|address|account)", re.I)


_HEADER = re.compile(r"^\s*(?:sent|date|received|from|to|cc|subject)\s*:", re.I)


def norm_ref(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def refs_in(text: str) -> list[str]:
    """Record numbers named in an email (PO-1004, SUB-002 ...), as written, de-duplicated."""
    seen = {}
    for m in _REF.finditer(text or ""):
        seen.setdefault(norm_ref(m.group(0)), m.group(0).strip())
    return list(seen.values())


def _sentences(text: str) -> list[tuple[int, str]]:
    out, pos = [], 0
    for part in re.split(r"(?<=[.!?])\s+|\n+", text):
        i = text.find(part, pos)
        if part.strip():
            out.append((max(i, 0), part.strip()))
        pos = max(i, 0) + len(part)
    return out


# ---------------------------------------------------------------- which record does a date belong to?
# A sentence can carry several records and several dates ("PO-1004 ships 12 March; SUB-002 will be submitted 20 March",
# "SUB-002 is still being revised; PO-1004 ships 12 March", "PO-1004 and SUB-002 will both ship on 12 March").
# A date belongs to the records written in ITS OWN clause. Clauses end at ";" and brackets, and at a comma or an
# and / but / while / whereas / however when a new record number follows. A clause that is only a list of record
# numbers ("PO-1004 and", "Both PO-1004,") belongs to the clause after it: "PO-1004 and SUB-002 will both ship".
_HARD_CLAUSE = re.compile(r"[;()]")
_SOFT_CLAUSE = re.compile(r"\s*,\s*(?:(?:and|but|while|whilst|whereas|however|yet)\s+)?|\s+(?:and|but|while|whilst|"
                          r"whereas|however|yet)\s+|\s+&\s+", re.I)
_LIST_FILLER = re.compile(r"\b(?:both|and|the|our|of|for|on|re|regarding|orders?|submittals?|items?|deliver(?:y|ies)|"
                          r"po|pos)\b|[,&:\-]", re.I)


def _clauses(sent: str) -> list[tuple[int, int]]:
    """Spans of the clauses of one sentence (see above)."""
    spans: list[tuple[int, int]] = []
    pos = 0
    for m in list(_HARD_CLAUSE.finditer(sent)) + [None]:
        end = m.start() if m else len(sent)
        part = sent[pos:end]
        cut = pos
        for sm in _SOFT_CLAUSE.finditer(part):
            if _REF.search(part[sm.end():]):  # a new record number follows: this is a new clause
                spans.append((cut, pos + sm.start()))
                cut = pos + sm.end()
        spans.append((cut, end))
        pos = m.end() if m else len(sent)
    return [(a, b) for a, b in spans if sent[a:b].strip()]


def _is_record_list(clause: str) -> bool:
    """Only record numbers and joining words ("Both PO-1004 and", "PO-1004,"): no statement of its own."""
    return bool(_REF.search(clause)) and not _LIST_FILLER.sub("", _REF.sub("", clause)).strip()


def _date_refs(sent: str, date_start: int) -> tuple[list[str], bool]:
    """(the record numbers a date at `date_start` in `sent` belongs to, True when it cannot be told).

    Its own clause first, plus any record-only clauses just before it. A clause with no record number of its own
    falls back to the sentence's record only when the sentence names exactly one."""
    spans = _clauses(sent)
    idx = next((i for i, (a, b) in enumerate(spans) if a <= date_start < b), len(spans) - 1)
    refs = refs_in(sent[spans[idx][0]:spans[idx][1]])
    j = idx - 1
    while j >= 0 and _is_record_list(sent[spans[j][0]:spans[j][1]]):
        refs = refs_in(sent[spans[j][0]:spans[j][1]]) + refs
        j -= 1
    refs = list(dict.fromkeys(refs))
    if refs:
        return refs, False
    whole = {norm_ref(r): r for r in refs_in(sent)}
    if len(whole) == 1:
        return list(whole.values()), False
    return [], len(whole) > 1


def _body_text(e: EmailMessage) -> str:
    lines = [ln for ln in (e.body or "").splitlines() if not ln.lstrip().startswith(">")]  # quoted history is not news
    return "\n".join(lines)


# Mail providers anyone can sign up to: a shared domain says nothing about WHO wrote. Only the exact address counts.
FREE_MAIL_DOMAINS = frozenset((
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "yahoo.co.in", "yahoo.in", "ymail.com", "rocketmail.com",
    "outlook.com", "hotmail.com", "hotmail.co.uk", "live.com", "msn.com", "icloud.com", "me.com", "mac.com", "aol.com",
    "proton.me", "protonmail.com", "pm.me", "gmx.com", "gmx.net", "gmx.de", "mail.com", "yandex.com", "yandex.ru",
    "zoho.com", "qq.com", "163.com", "126.com", "rediffmail.com", "fastmail.com", "tutanota.com", "tuta.io",
))


def is_free_mail(domain: str) -> bool:
    d = (domain or "").strip().lower()
    return d in FREE_MAIL_DOMAINS


def _address(addr: str) -> str:
    """The bare mailbox of "Name <a@b.com>" or "a@b.com", lower case."""
    m = re.search(r"<([^<>]+)>", addr or "")
    return (m.group(1) if m else addr or "").strip().lower()


def _domains_match(sender: str, known: str) -> bool:
    if is_free_mail(sender) or is_free_mail(known):  # a shared mail provider is not "the same company"
        return bool(sender) and sender == known
    return bool(sender) and bool(known) and (sender == known or sender.endswith("." + known) or known.endswith("." + sender))


def same_sender(from_addr: str, contact_email: str) -> bool:
    """Is this email from the vendor's address on record? By company domain; on a free-mail service only the
    exact address counts (anyone can open another account there)."""
    s, k = sender_domain(from_addr), sender_domain(contact_email)
    if is_free_mail(s) or is_free_mail(k):
        return bool(_address(from_addr)) and _address(from_addr) == _address(contact_email)
    return _domains_match(s, k)


def _squash(label: str) -> str:
    """The domain name as an eye reads it: no dashes, and the usual swaps (1 for l, 0 for o, rn for m, vv for w)."""
    return re.sub(r"[^a-z0-9]", "", label).replace("rn", "m").replace("vv", "w").replace("1", "l").replace("0", "o")


def _lookalike(sender: str, known: str) -> bool:
    a, b = _squash(sender.rsplit(".", 1)[0]), _squash(known.rsplit(".", 1)[0])
    return (a == b or (len(min(a, b, key=len)) >= 3 and (a in b or b in a))
            or SequenceMatcher(None, a, b).ratio() >= 0.8)


def _vendor_for(db: Session, e: EmailMessage, vendors: list[Vendor]) -> tuple[Vendor | None, str]:
    """The vendor an email belongs to, and how that was decided: 'record' (the mailbox links it), 'sender' (the
    address is a known contact), 'named' (the text names a vendor but the sender is not one of its contacts)."""
    if e.vendor_id:
        v = next((x for x in vendors if x.id == e.vendor_id), None)
        if v:
            return v, "record"
    addr = (e.from_addr or "").strip().lower()
    for v in vendors:
        if v.contact_email and addr == v.contact_email.strip().lower():
            return v, "sender"
    dom = sender_domain(addr)
    if not is_free_mail(dom):  # a free-mail domain was compared by exact address above
        for v in vendors:
            if _domains_match(dom, sender_domain(v.contact_email or "")):
                return v, "sender"
    text = f"{e.subject}\n{e.body}"
    # by the FULL vendor name ("Delta Pumps" is not "Delta Electric"); the longest name found wins and a tie
    # between two vendors is left undecided
    hits: list[tuple[int, Vendor]] = []
    for v in vendors:
        names = {n for n in (v.name, _without_suffix(v.name)) if n and len(n) >= 4}
        found = [len(n) for n in names if re.search(rf"\b{re.escape(n)}\b", text, re.I)]
        if found:
            hits.append((max(found), v))
    if hits:
        best = max(n for n, _ in hits)
        top = [v for n, v in hits if n == best]
        if len(top) == 1:
            return top[0], "named"
    return None, ""


_SUFFIX = re.compile(r"[\s,]+(?:ltd|limited|llc|llp|inc|incorporated|co|corp|corporation|gmbh|ag|bv|nv|sa|srl|pvt|"
                     r"pte|plc|pty|company)\.?(?:\s+(?:ltd|limited))?$", re.I)


def _without_suffix(name: str) -> str:
    """"Orion Pumps Ltd" -> "Orion Pumps": the legal ending is often left off in a sentence."""
    return _SUFFIX.sub("", (name or "").strip()).strip()


def suspicious_reasons(e: EmailMessage, vendor: Vendor | None, how: str) -> list[str]:
    """Plain-English reasons this inbound email must not be trusted. Empty = nothing wrong found."""
    reasons: list[str] = []
    text = f"{e.subject}\n{e.body}"
    sender = sender_domain(e.from_addr)
    known = sender_domain(vendor.contact_email) if vendor and vendor.contact_email else ""
    if vendor and known and sender and not same_sender(e.from_addr, vendor.contact_email):
        if is_free_mail(sender) or is_free_mail(known):
            reasons.append(f"sender {_address(e.from_addr)} is on a free-mail service and does not match "
                           f"{vendor.name}'s address on record ({_address(vendor.contact_email)}); only the exact "
                           "address counts there")
        else:
            sim = "it looks like a look-alike of" if _lookalike(sender, known) else "it is not"
            reasons.append(f"sender domain {sender} does not match {vendor.name}'s known domain {known} ({sim} the "
                           "vendor's own address)")
    scan = scan_untrusted(text)
    if scan["bank_change"]:
        reasons.append("asks to change bank or payment details: \"" + scan["bank_change"][:120] + "\"")
    asst = addressed_to_assistant(text)
    if asst:
        reasons.append("text addressed to an AI assistant asking it to approve or send something: \""
                       + asst[:120] + "\"")
    elif scan["injection"]:
        reasons.append("text that tries to give instructions to the reader: \"" + scan["injection"][0][:120] + "\"")
    if _CHANGE_CONTACT.search(text):
        reasons.append("asks to change how the vendor is contacted (new email or phone), which needs a check by phone")
    return reasons


def _sentence_claims(sent: str, dates: list[tuple[int, DateReading]]) -> dict[int, "date_claims.Claim"]:
    """What each date of one sentence MEANS (app/extraction/date_claims.py): a promise, a hedged or open-ended date, an
    old date, a date the vendor cannot meet, or a date about something else. {position in the text: claim}."""
    mentions = [date_claims.Mention(m.start(), m.end(), norm_ref(m.group(0)),
                                    "submittal" if re.match(r"(?i)sub", m.group(0)) else "delivery"
                                    if re.match(r"(?i)(?:po|dlv|del|wo|tr)", m.group(0)) else None)
                for m in _REF.finditer(sent)]
    try:
        claims = date_claims.read_claims(sent, [(r.start - base, r.end - base, r.value) for base, r in dates], mentions)
    except Exception:  # noqa: BLE001 - a reader that fails must never hide the email: fall back to the older rules
        return {}
    return {r.start: c for (_, r), c in zip(dates, claims)}


def _classify(e: EmailMessage, ref: date, history: str, locale: str | None = None) -> dict:
    """Class, reason, date(s) of one NON-suspicious inbound email."""
    body = _body_text(e)
    text = f"{e.subject}\n{body}"
    readings = read_dates(text, ref, sender=e.from_addr, history=history, locale=locale)
    notes = [n for r in readings if (n := r.note)]
    topic = bool(_TOPIC.search(text))
    refs = refs_in(text)
    quote_only = bool(_QUOTE_CTX.search(text)) and not refs and not re.search(
        r"\b(?:ship\w*|dispatch\w*|submittal|delay\w*|slip\w*|revised|promis\w*)\b", text, re.I)
    base = {"date_notes": notes, "refs": refs}

    commitments, soft, old = [], [], []
    for start, sent in _sentences(text):
        if _HEADER.match(sent):
            continue  # "Sent: 4 March" is when it was written, not a promise
        sent_dates = [r for r in readings if start <= r.start < start + len(sent) + 1]
        meaning = _sentence_claims(sent, [(start, r) for r in sent_dates])
        for r in sent_dates:
            before = text[max(0, r.start - 24):r.start]
            claim = meaning.get(r.start)
            if _OLD_BEFORE.search(before) or (claim and claim.role in date_claims.SKIPPED):
                old.append(r)  # an old date, a date the vendor says it cannot meet, or one about something else
                continue
            soft_sentence = bool(_APPROX.search(sent) or _COND.search(sent)) or bool(
                claim and claim.role in ("hedged", "bound"))
            refs, unclear = _date_refs(sent, r.start - start)
            item = {"date": r.value, "raw": r.raw, "quote": clip_quote(sent, 240), "refs": refs, "reading": r,
                    "unclear": unclear, "stage": claim.stage if claim else "", "new": bool(claim and claim.new)}
            (soft if soft_sentence else commitments).append(item)
    partial_sentence = next((s for _, s in _sentences(text) if _PARTIAL.search(s) and (topic or readings)), None)
    cond = _COND.search(text)
    approx = _APPROX.search(text)
    rel = _RELATIVE.search(text)

    if partial_sentence and not quote_only:
        pick = (commitments or soft or [None])[0]
        return {**base, "class": "partial_promise", "date": pick["date"] if pick else None,
                "quote": clip_quote(partial_sentence, 240), "commitments": [],
                "reason": "promises only part of what is owed: \"" + partial_sentence[:140] + "\""
                          + ("" if pick else " (no date for the rest)")}
    if commitments:
        distinct = {c["date"] for c in commitments}
        if len(distinct) > 1 and len({tuple(c["refs"]) for c in commitments}) == 1 and not commitments[0]["refs"]:
            return {**base, "class": "vague_or_conditional", "date": None, "commitments": [],
                    "quote": commitments[0]["quote"],
                    "reason": "two different dates are given (" + " and ".join(fmt(d) for d in sorted(distinct))
                              + ") and it is not clear which one applies"}
        first = commitments[0]
        ambiguous = [c for c in commitments if c["reading"].ambiguous]
        if lost := next((c for c in commitments if c["unclear"]), None):
            # the sentence names several records and this date is in a clause that names none of them
            return {**base, "class": "vague_or_conditional", "date": None, "commitments": [], "quote": lost["quote"],
                    "reason": f"gives {fmt(lost['date'])} but does not say which of the records named in the same "
                              "sentence it is for"}
        # one entry per record: "PO-1004 and SUB-002 will both ship on 12 March" is two commitments, so every reader
        # of the list (record updates, chase state) credits each record with its own date
        entries = [{"date": c["date"], "ref": ref, "quote": c["quote"], "stage": c["stage"], "new": c["new"]}
                   for c in commitments for ref in (c["refs"] or [None])]
        entries, clash = _one_date_per_record(entries)
        if clash:
            return {**base, "class": "vague_or_conditional", "date": None, "commitments": [], "quote": clash["quote"],
                    "reason": clash["reason"]}
        first = entries[0] if entries else first
        out = {**base, "class": "firm_date", "date": first["date"], "quote": first["quote"],
               "commitments": [{k: v for k, v in c.items() if k not in ("stage", "new")} | {"stage": c["stage"]}
                               for c in entries],
               "reason": f"gives a firm date: {fmt(first['date'])}"}
        if ambiguous:  # a date that can be read two ways is never firm enough to propose as a record update
            out.update({"class": "vague_or_conditional", "commitments": [], "date": None,
                        "reason": "the date is written in a form that can be read two ways ("
                                  + ambiguous[0]["raw"] + ")"})
        return out
    if soft or rel or (topic and (approx or cond)):
        if soft:
            s = soft[0]
            why = (f"conditional: \"{cond.group(0)[:80]}\"" if cond and cond.group(0) in s["quote"] else
                   f"approximate date, not a promise: \"{s['quote'][:120]}\"")
            return {**base, "class": "vague_or_conditional", "date": None, "commitments": [], "quote": s["quote"],
                    "reason": why}
        parts = ([f"conditional (\"{cond.group(0)[:80]}\")"] if cond else []) + (
            [f"relative timing (\"{rel.group(0)[:60]}\")"] if rel else []) + (
            [f"approximate (\"{approx.group(0)[:40]}\")"] if approx and not (cond or rel) else [])
        phrase = (cond or rel or approx).group(0)
        return {**base, "class": "vague_or_conditional", "date": None, "commitments": [], "quote": phrase,
                "reason": "no calendar date, only " + ", ".join(parts)}
    if (topic or refs) and not quote_only:
        return {**base, "class": "vague_or_conditional", "date": None, "commitments": [], "quote": "",
                "reason": "mentions the order or submittal but gives no date"}
    return {**base, "class": "unrelated", "date": None, "commitments": [], "quote": "",
            "reason": "no delivery or submittal date in this email"}


_STAGE_ORDER = {"dispatch": 0, "arrival": 1, "approval": 0, "submission": 1}  # the later, final stage is the one owed
_STAGE_FAMILY = {"dispatch": "delivery", "arrival": "delivery", "approval": "submittal", "submission": "submittal"}


def _one_date_per_record(entries: list[dict]) -> tuple[list[dict], dict | None]:
    """A record with two different dates in one email keeps ONE only when the text says which: the stages differ in
    one family (it ships 12 March, arrives 20 March: the arrival is what is owed; it will be submitted 20 March,
    approved 3 April: the submission is) or exactly one date is marked as the replacement ("now", "revised").
    Otherwise (None, why) comes back and the whole email is vague. Entries without a record are left as they are."""
    by_ref: dict[str, list[dict]] = {}
    for c in entries:
        by_ref.setdefault(norm_ref(c["ref"] or ""), []).append(c)
    keep: list[dict] = []
    for key, cs in by_ref.items():
        if not key or len({c["date"] for c in cs}) < 2:
            keep += cs
            continue
        stages = {c["stage"] for c in cs if c["stage"]}
        pick = None
        if len(stages) > 1 and len({_STAGE_FAMILY[x] for x in stages}) == 1 and all(c["stage"] for c in cs):
            top = max(stages, key=lambda x: _STAGE_ORDER[x])
            same = [c for c in cs if c["stage"] == top]
            pick = same if len({c["date"] for c in same}) == 1 else None
        if pick is None:
            marked = [c for c in cs if c["new"]]
            pick = marked if marked and len({c["date"] for c in marked}) == 1 and len(marked) < len(cs) else None
        if pick is None:
            dates = sorted({c["date"] for c in cs})
            return entries, {"quote": cs[0]["quote"], "reason": (
                f"gives two different dates for {cs[0]['ref']} (" + " and ".join(fmt(d) for d in dates)
                + ") and the text does not say which one applies")}
        keep += pick[:1]
    keep.sort(key=lambda c: entries.index(c))
    return keep, None


def _habit_text(db: Session, e: EmailMessage, pool: list[EmailMessage] | None) -> str:
    """Other inbound emails from the same sender domain: only used to learn their date order."""
    dom = sender_domain(e.from_addr)
    if pool is None:
        pool = list(db.scalars(select(EmailMessage).where(EmailMessage.project_id == e.project_id,
                                                          EmailMessage.direction == "inbound")))
    return "\n".join(f"{m.subject}\n{m.body}" for m in pool if m.id != e.id and sender_domain(m.from_addr) == dom)


def read_email(db: Session, e: EmailMessage, vendors: list[Vendor], today: date | None = None,
               pool: list[EmailMessage] | None = None) -> dict:
    """The triage entry for one inbound email."""
    vendor, how = _vendor_for(db, e, vendors)
    sent = _when(e)
    reasons = suspicious_reasons(e, vendor, how)
    entry = {"id": e.id, "email_id": e.id, "vendor": vendor.name if vendor else None,
             "vendor_id": vendor.id if vendor else None, "subject": e.subject, "from": e.from_addr,
             "from_addr": e.from_addr, "sent_at": sent.isoformat(), "refs": refs_in(f"{e.subject}\n{e.body}"),
             "date_notes": [], "commitments": [], "quote": ""}
    if reasons:
        return {**entry, "class": "suspicious", "suspicious": True, "reason": "; ".join(reasons),
                "reasons": reasons, "parsed_date": None, "parsed_date_text": None,
                "safe_next_step": NEXT_STEP["suspicious"]
                + (f" (vendor on record: {vendor.name})" if vendor else "")}
    project = db.get(Project, e.project_id)
    got = _classify(e, sent, _habit_text(db, e, pool), locale_order(project.location if project else ""))
    cls = got["class"]
    return {**entry, "class": cls, "suspicious": False, "reason": got["reason"], "reasons": [],
            "parsed_date": got["date"].isoformat() if got["date"] else None,
            "parsed_date_text": fmt(got["date"]) if got["date"] else None, "date_notes": got["date_notes"],
            "commitments": [{**c, "date": c["date"].isoformat()} for c in got["commitments"]],
            "quote": got["quote"], "refs": got["refs"] or entry["refs"], "safe_next_step": NEXT_STEP[cls]}


def triage_inbox(db: Session, project_id: str, *, today: date | None = None, since: date | None = None,
                 days: int = LOOKBACK_DAYS, vendor_id: str | None = None, **_ignored) -> dict:
    """Classify every recent inbound email. One entry per email (see the module doc for the classes).

    {"emails": [{id, vendor, class, reason, parsed_date, safe_next_step, ...}],   newest first
     "items": same list, "flagged": [the suspicious ones, with "reasons"], "counts": {class: n}, "since": iso date}
    `items` and `flagged` are the names app/briefing.py looks for."""
    today = today or clock.today(db)
    since = since or today - timedelta(days=days)
    vendors = list(db.scalars(select(Vendor).where(Vendor.project_id == project_id)))
    stmt = select(EmailMessage).where(EmailMessage.project_id == project_id, EmailMessage.direction == "inbound")
    if vendor_id:
        stmt = stmt.where(EmailMessage.vendor_id == vendor_id)
    rows = sorted((m for m in db.scalars(stmt) if _when(m) >= since), key=lambda m: _naive(m.sent_at), reverse=True)
    pool = list(db.scalars(select(EmailMessage).where(EmailMessage.project_id == project_id,
                                                      EmailMessage.direction == "inbound")))
    emails = [read_email(db, m, vendors, today, pool) for m in rows]
    counts = {c: sum(1 for x in emails if x["class"] == c) for c in CLASSES}
    return {"emails": emails, "items": emails, "flagged": [x for x in emails if x["suspicious"]], "counts": counts,
            "since": since.isoformat(), "today": today.isoformat()}


# ---------------------------------------------------------------- one vendor: what did they say since we last wrote?
_REMINDER_CUE = re.compile(r"\b(?:remind\w*|follow[- ]?up|chase|overdue|action\s+needed|please\s+(?:send|confirm|"
                           r"provide)|firm\s+date)\b", re.I)
_GENERIC_WORDS = frozenset(
    "submittal submittals delivery deliveries order orders package packages supply supplies install installation "
    "system systems unit units drawing drawings data shop product products item items main level with and for the "
    "from that this equipment material materials certificate document documents report".split())


def _words(text: str) -> set[str]:
    return {w[:-1] if w.endswith("s") and len(w) > 4 else w for w in re.findall(r"[a-z]{4,}", (text or "").lower())
            if w not in _GENERIC_WORDS}


def names_item(text: str, item: dict) -> bool:
    """Does the email text talk about this item? By its record number, or by most of its distinctive words."""
    ref = item.get("ref") or ""
    if ref and re.search(r"(?<![A-Za-z0-9])" + r"[\s-]?".join(re.escape(p) for p in re.split(r"[-\s]", ref) if p)
                         + r"(?![0-9])", text, re.I):
        return True
    want = _words(item.get("label") or item.get("text") or "")
    if not want:
        return False
    have = _words(text)
    hit = want & have
    if refs_in(text):
        # the email names OTHER records by number and not this one: a shared word ("pump", "schedule") is not enough,
        # it must carry every distinctive word of this item's name, and there must be at least two of them
        return len(want) >= 2 and hit == want
    return bool(hit) and len(hit) / len(want) >= 0.5


def _naive(dt: datetime) -> datetime:
    """UTC wall time without a zone: mailbox rows may carry a zone or not, and the two cannot be compared."""
    if dt.tzinfo is not None:
        from datetime import timezone
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _when(e: EmailMessage) -> date:
    return _naive(e.sent_at).date() if isinstance(e.sent_at, datetime) else e.sent_at


def _what_it_is_about(text: str, entry: dict, candidates: list[dict]) -> str:
    """The item(s) an email is about, in words: "PO-1004 Pump set", else the record numbers it names, else the item
    whose words it shares. Empty when the email does not say."""
    named = [f"{c['ref']} {c['label']}".strip() for c in candidates if names_item(text, c)]
    if named:
        return " and ".join(named[:3])
    refs = entry.get("refs") or refs_in(text)
    return ", ".join(refs[:3])


def _commitment_for(e: dict, it: dict) -> tuple[dict | None, bool]:
    """(the commitment that is about this item, True when the email gives dates but none for this item).

    A date is credited to an item only when the sentence names the item's own reference. A sentence with no
    reference at all counts for the item only when this is the one item the email names (or it names none);
    when the email names several records there is no fallback.
    "PO-1004 ships 12 March; SUB-002 is still being revised" gives SUB-002 no date."""
    mine = norm_ref(it.get("ref") or "")
    commitments = e["commitments"]
    own = next((c for c in commitments if mine and norm_ref(c.get("ref") or "") == mine), None)
    if own:
        return own, False
    others = {norm_ref(r) for r in e["refs"]} - {mine}
    if others:  # the email names other records too: a date that is not tied to this item is not safely its date
        return None, bool(commitments or e["parsed_date"])
    return (commitments[0] if commitments else None), False


def vendor_inbox_state(db: Session, project_id: str, vendor: Vendor, items: list[dict], *, today: date | None = None,
                       other_items: list[dict] | None = None, lookback: int = LOOKBACK_DAYS) -> dict:
    """What this vendor has said since our last email to them, matched to the items they owe.

    `items`: [{"kind", "id", "ref", "label"}], what they owe.  `other_items`: their other records (never owed
    now), so a reply about one of those is recognised as being about a different item.

    -> {"last_outbound": {...}|None, "inbound": [triage entries since then], "items": {item id: state}}
    state: {"state", "reminder": {...}|None, "reply": {...}|None, "text": a plain sentence, "chase": bool}
      state is one of: no_contact, reminded_unanswered, replied_firm, replied_partial, replied_vague,
                       promise_missed, replied_other_item, replied_general"""
    today = today or clock.today(db)
    vendors = list(db.scalars(select(Vendor).where(Vendor.project_id == project_id)))
    mail = sorted(db.scalars(select(EmailMessage).where(EmailMessage.project_id == project_id,
                                                        EmailMessage.vendor_id == vendor.id)),
                  key=lambda m: _naive(m.sent_at))
    outbound = [m for m in mail if m.direction == "outbound"]
    last_out = outbound[-1] if outbound else None
    floor = _naive(last_out.sent_at) if last_out else datetime.combine(today - timedelta(days=lookback),
                                                                       datetime.min.time())
    inbound = [m for m in mail if m.direction == "inbound" and _naive(m.sent_at) >= floor]
    pool = list(db.scalars(select(EmailMessage).where(EmailMessage.project_id == project_id,
                                                      EmailMessage.direction == "inbound")))
    read = {m.id: read_email(db, m, vendors, today, pool) for m in inbound}
    trusted = [m for m in inbound if not read[m.id]["suspicious"]]

    out: dict[str, dict] = {}
    for it in items:
        mine = [m for m in outbound if names_item(f"{m.subject}\n{m.body}", it)] or [
            m for m in outbound if _REMINDER_CUE.search(f"{m.subject}\n{m.body}") and not any(
                names_item(f"{m.subject}\n{m.body}", o) for o in (other_items or []))]
        reminder = mine[-1] if mine else None
        remind_info = ({"email_id": reminder.id, "date": _when(reminder).isoformat()} if reminder else None)
        earlier = [{"email_id": m.id, "date": _when(m).isoformat(), "subject": m.subject} for m in mine]
        # replies that are about this item: named it, or named nothing and this is the only thing they owe
        about, other, general = [], [], []
        for m in trusted:
            text = f"{m.subject}\n{m.body}"
            e = read[m.id]
            if e["class"] == "unrelated":
                continue
            if names_item(text, it):
                about.append(m)
            elif any(names_item(text, o) for o in (other_items or [])) or (
                    e["refs"] and not any(norm_ref(r) == norm_ref(it.get("ref") or "") for r in e["refs"])):
                other.append(m)
            elif len(items) == 1:
                about.append(m)
            else:
                general.append(m)
        state, reply, text = "no_contact", None, "No earlier contact about this on record."
        if about:
            m = about[-1]
            e = read[m.id]
            reply = {"email_id": m.id, "date": _when(m).isoformat(), "class": e["class"], "reason": e["reason"],
                     "parsed_date": e["parsed_date"], "quote": e["quote"], "date_notes": e["date_notes"],
                     "summary": ""}
            commit, no_date_for_item = _commitment_for(e, it)
            if e["class"] == "firm_date" and no_date_for_item:
                state = "replied_vague"
                reply["parsed_date"] = None
                reply["summary"] = ("gave dates for other items (" + ", ".join(
                    r for r in e["refs"] if norm_ref(r) != norm_ref(it.get("ref") or "")) + ") but none for this one")
            elif e["class"] == "firm_date" and (commit or e["parsed_date"]):
                d = date.fromisoformat(commit["date"] if commit else e["parsed_date"])
                reply["parsed_date"] = d.isoformat()
                if d < today:
                    state = "promise_missed"
                    reply["summary"] = f"promised {fmt(d)}, which has passed with the item still open"
                else:
                    state = "replied_firm"
                    reply["summary"] = f"committed to {fmt(d)}"
            elif e["class"] == "partial_promise":
                state = "replied_partial"
                reply["summary"] = ("committed to part of it" + (f" ({fmt(date.fromisoformat(e['parsed_date']))})"
                                                                  if e["parsed_date"] else "")
                                    + ", with no date for the rest")
            else:
                state = "replied_vague"
                reply["summary"] = f"no firm date ({e['reason']})"
            text = f"Replied on {fmt(_when(m))}: {reply['summary']}."
        elif other or general:
            m = (other or general)[-1]
            state = "replied_other_item" if other else "replied_general"
            what = _what_it_is_about(f"{m.subject}\n{m.body}", read[m.id], [o for o in [*items, *(other_items or [])]
                                                                             if o["id"] != it["id"]])
            reply = {"email_id": m.id, "date": _when(m).isoformat(), "class": read[m.id]["class"],
                     "reason": read[m.id]["reason"], "parsed_date": None, "quote": "", "date_notes": [],
                     "about": what}
            this = f"{it.get('ref') or ''} {it.get('label') or ''}".strip()
            text = (f"{vendor.name} replied on {fmt(_when(m))} but about {what} (a different item), not {this}; this "
                    "item is still unanswered." if other and what else
                    f"{vendor.name} replied on {fmt(_when(m))} but about a different item, not {this}; this item is "
                    "still unanswered." if other else
                    f"{vendor.name} replied on {fmt(_when(m))} without saying which item it covers, so {this} is "
                    "still unanswered.")
            if reminder:
                text = f"Reminder sent on {fmt(_when(reminder))}. " + text
        elif reminder:
            state = "reminded_unanswered"
            text = f"Reminder sent on {fmt(_when(reminder))}, no reply since."
        out[it["id"]] = {"state": state, "reminder": remind_info, "reply": reply, "text": text, "earlier": earlier,
                         "chase": state not in ("replied_firm", "replied_partial")}
    chases = {e["email_id"]: e for st in out.values() for e in st["earlier"]}
    return {"last_outbound": ({"email_id": last_out.id, "date": _when(last_out).isoformat(),
                               "subject": last_out.subject} if last_out else None),
            "inbound": [read[m.id] for m in inbound], "items": out, "silent": not trusted,
            "earlier_chases": sorted(chases.values(), key=lambda e: e["date"])}

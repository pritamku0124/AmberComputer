"""What does each date in a vendor's sentence MEAN, and which record is it about?

One step, used by both reply readers (app/services/replies.py for the inbox, app/extraction/replies.py for the
thread reader). The caller finds the dates and the record mentions; this module decides, for every date:

  ROLE     promise    a new date the vendor commits to
           hedged     a promise with a hedge ("should", "around", "subject to ...", "after approval of ...")
           bound      an open end or window ("from", "not before", "between", "w/c", "until")
           old        a date that no longer holds ("was due", "originally", "instead of", "moves from", "was shipped on")
           negated    a date the vendor refuses ("cannot meet", "will not ship on", "will miss")
           unrelated  a date that is not a delivery or submittal date (meeting, invoice, quotation validity ...)
  STAGE    which step of the record the date is for: dispatch (ships, ready for collection, ex-works), arrival (arrives,
           delivered, on site, ETA), submission (will be submitted, issued) or approval (review done, approved). A
           record with a dispatch date and an arrival date in one email is not contradictory: `stage` lets the reader
           keep the one that is owed (the arrival, the submission) instead of calling the email vague.
  SUBJECT  the record(s) the date is about. A record named only as context ("SUB-002 for PO-1004", "under",
           "after approval of", "against", "replaces") is not a subject. Several records are credited together
           only when they are joined as a list ("PO-1004 and PO-1005", "PO-1004, PO-1005", "PO-1004/PO-1005").

When the role or the subject is not clear the claim carries `vague` (a reason) and nothing may be applied from it:
a date for a record that is joined to "or", a date in a sentence that names several records without tying it to
one, "respectively" that cannot be paired one to one, a heading list that mixes orders and submittals.
`settle()` then looks across all the claims of one email: a record ends with its one promise, or is vague when it
has two different promises (unless the text itself marks one as the replacement), or a hedged date that disagrees.

Everything here is plain regular expressions and ordering rules, so a person can read why a date was given to a
record or not. A wrong date is far worse than a question to the vendor, so every doubt resolves to `vague`.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Any

LIVE = ("promise", "hedged", "bound")  # roles that could become a record's date
SKIPPED = ("old", "negated", "unrelated")  # roles that never give a record a date


@dataclass(frozen=True)
class Mention:
    """A record named in the text: where, which record (`key`), and what kind ("delivery" | "submittal" | None)."""
    start: int
    end: int
    key: str
    kind: str | None = None


@dataclass(frozen=True)
class Claim:
    start: int
    end: int
    value: Any  # what the caller attached to the date; two claims agree when their values are equal
    role: str
    subjects: tuple  # record keys it is about; (None,) when the sentence names none
    why: str = ""  # the words that decided the role (a hedge phrase, an old/negated cue)
    vague: str = ""  # why the role or subject is unclear; then nothing may be applied from this claim
    new: bool = False  # the text marks it as the replacement ("now", "new date", "revised")
    kind: str | None = None  # "delivery" | "submittal" as the words of its clause say
    payload: Any = None
    stage: str = ""  # "dispatch" | "arrival" | "submission" | "approval" | "" (the words just before the date)


# ---------------------------------------------------------------- wording tables
APPROX = re.compile(r"\b(?:around|about|approx(?:imately)?\.?|roughly|circa|should|estimated?|likely|hope|hopefully|"
                    r"aim(?:ing)?|target(?:ing)?|tentative(?:ly)?|probably|expect(?:ed|ing|s)?|maybe|possibly|"
                    r"ish)\b|~", re.I)
COND = re.compile(
    r"\b(?:subject to [^.,;]+|depending on [^.,;]+|depends on [^.,;]+|dependent on [^.,;]+|"
    r"provided (?:that )?[^.,;]+|assuming [^.,;]+|unless [^.,;]+|if [^.,;]+|pending [^.,;]+|"
    r"once [^.,;]+|tbc|to be confirmed|not (?:yet )?confirmed|cannot confirm|can't confirm|"
    r"unable to confirm|weather permitting|[\w ]{2,30} permitting|"
    r"(?:after|following|upon|on) (?:the )?(?:receipt|approval|release|acceptance|clearance|sign-?off|payment|"
    r"deposit|advance)\b[^.,;]*|awaiting [^.,;]+|waiting (?:for|on) [^.,;]+|contingent (?:on|upon) [^.,;]+|"
    r"conditional (?:on|upon) [^.,;]+|in case [^.,;]+|"
    r"(?:after|once|when) [^.,;]*\b(?:is|are|has been|have been|gets?) (?:approved|released|accepted|cleared|"
    r"signed off|confirmed|received|paid))", re.I)

# words that may stand between a cue ("was", "originally") and its date without breaking the cue
_FILL_WORDS = (r"due|planned|scheduled|expected|promised|supposed|meant|slated|booked|set|quoted|committed|confirmed|"
               r"ready|ship|shipped|shipping|dispatched|despatched|delivered|delivery|arrive|arrived|arriving|arrival|"
               r"submitted|issued|released|sent|to|be|been|for|on|by|at|of|the|a|our|your|its|date|dates|original|"
               r"promise|target|eta|originally|previously|initially|given|advised|stated|said|told|you|us|it|would|that")
_FILL = rf"(?:\s*\b(?:{_FILL_WORDS})\b){{0,6}}\s*[:,-]?\s*$"
_OLD_BEFORE = re.compile(
    r"\b(?:was|were|had\s+been|has\s+been|had)" + _FILL + r"|"
    r"\b(?:original(?:ly)?|initial(?:ly)?|previous(?:ly)?|formerly|superseded)" + _FILL + r"|"
    r"\b(?:original|previous|prior|earlier|former|old|initial)\s+(?:date|promise|commitment|eta|schedule|slot|"
    r"delivery|shipment|ship\s+date|due\s+date|plan)" + _FILL + r"|"
    r"\b(?:than|instead\s+of|rather\s+than|in\s+place\s+of|in\s+lieu\s+of|replac(?:es|ed|ing)|supersed(?:es|ing)|"
    r"overrid(?:es|ing))" + _FILL + r"|"
    r"\b(?:we|i|they)\s+(?:had\s+)?(?:said|told|advised|quoted|stated|promised|indicated|mentioned)" + _FILL + r"|"
    r"\b(?:mov|push|slip|shift|chang|revis|reschedul|postpon|delay|extend|brought|bring|put)\w*\b[^.;]{0,40}?"
    r"\bfrom" + _FILL, re.I)
_PAST_EVENT = re.compile(
    r"\b(?:shipped|dispatched|despatched|delivered|left|sent|issued|submitted|received|arrived|loaded|collected|"
    r"completed|approved|signed|released)\b(?:\s+(?:out|off|back|already|the\s+\w+|our\s+\w+|your\s+\w+))?"
    r"\s+(?:on|at|by|this)?\s*$", re.I)
_FUTURE_AUX = re.compile(r"\b(?:will|shall|to\s+be|going\s+to|be|is|are|'ll|being|gets?|should|must|can|may|would)"
                         r"\s+(?:\w+\s+){0,2}$", re.I)
_OLD_AFTER = re.compile(r"^(?:\s+[\w'/-]+){0,3}?\s*\)?\s+(?:no\s+longer\s+(?:applies|valid|holds|stands|relevant|"
                        r"applicable|the\s+date)|(?:is|are|was|has\s+been)\s+(?:superseded|replaced|withdrawn|"
                        r"cancelled|canceled|void|obsolete|scrapped|dropped|overtaken|off)|falls?\s+away)\b", re.I)
_NEG_BENIGN = re.compile(
    r"\b(?:no\s+(?:problem|issue|change|delay|worries|concerns?|further|doubt|later\s+than)|"
    r"not\s+(?:a\s+problem|an\s+issue|later\s+than|delayed|late|affected|changed)|do\s+not\s+hesitate|"
    r"don't\s+hesitate|not\s+only|never\s+fail)\b", re.I)
_NEG_BEFORE = re.compile(
    r"\b(?:cannot|can\s?not|can't|couldn't|could\s+not|won't|will\s+not|wouldn't|would\s+not|shan't|shall\s+not|"
    r"unable\s+to|not\s+able\s+to|no\s+longer(?:\s+able\s+to)?|not\s+going\s+to|isn't\s+going\s+to|"
    r"aren't\s+going\s+to|fail(?:ed|s)?\s+to|miss(?:ed|es|ing)?|not|never|nor|no|without)\b"
    r"(?:\s+[\w'/-]+){0,6}\s*$", re.I)
_NEG_AFTER = re.compile(
    r"^(?:\s+[\w'/-]+){0,5}?\s+(?:cannot|can't|can\s+not|won't|will\s+not|is\s+not|isn't|are\s+not|aren't|"
    r"no\s+longer|will\s+be\s+missed|is\s+impossible|is\s+unachievable|falls?\s+through)\b", re.I)
_BOUND_BEFORE = re.compile(
    r"\b(?:not\s+before|no\s+earlier\s+than|earliest(?:\s+possible)?(?:\s+\w+){0,2}|from|after|since|starting|"
    r"beginning|as\s+of|between|week\s+commencing|w/c|wc|w\.c\.|week\s+of|wk|until|till|not\s+until|"
    r"(?<!or\s)before|prior\s+to|ahead\s+of)\s*(?:the\s+|on\s+|of\s+|about\s+|around\s+)*$", re.I)
_UNREL_BEFORE = re.compile(
    r"\b(?:dated|date\s+of\s+(?:issue|invoice|letter|quote|quotation|offer|certificate)|issued\s+on|issue\s+date|"
    r"invoice\s+date|invoiced\s+on|valid\s+(?:until|till|to|through)|validity|expires?|expiry|expiring|expired|"
    r"payable|payment\s+due|due\s+for\s+payment|paid\s+on|signed\s+on|sent\s+on|wrote\s+on|"
    r"(?:your|our)\s+(?:email|e-mail|mail|message|note|request|letter|reminder|rfq|quote|quotation|offer|order|po)"
    r"\s+(?:of|dated|from|on))\b(?:\s+(?:on|of|the|for|from|to|by|at))*\s*$|"
    r"\b(?:meeting|call|conference|webinar|workshop|training|site\s+visit|visit|inspection|audit|survey|"
    r"walk-?through|demo|presentation|kick-?off|holidays?|vacation|annual\s+leave|out\s+of\s+(?:the\s+)?office|"
    r"office\s+closure|shutdown|closed|invoice|inv|proforma|payment|remittance|statement)\b(?:\s+\S+){0,3}\s*$",
    re.I)
_UNREL_AFTER = re.compile(r"^\s*\)?\s*(?:for\s+)?(?:the\s+)?(?:meeting|call|visit|site\s+visit|inspection|audit|"
                          r"webinar|workshop|training|holiday|kick-?off|demo|presentation)\b|"
                          r"^[^.;]{0,25}\bwrote\s*:", re.I)
_NEW_MARK = re.compile(r"\b(?:now|new|revised|updated|reschedul\w+|moved|moves|pushed|actually|latest|"
                       r"brought\s+forward)\b", re.I)
_DELIVERY_WORDS = re.compile(r"\b(?:ship\w*|dispatch\w*|despatch\w*|deliver\w*|arriv\w*|on\s+site|eta|collect\w*|"
                             r"transit|freight|leave|leaves|leaving|left)\b", re.I)
_SUBMITTAL_WORDS = re.compile(r"\b(?:submit\w*|resubmi\w*|submittals?|drawings?|data\s*sheets?|certificates?|"
                              r"calculations?|o&m|method\s+statements?)\b", re.I)
_RESPECTIVELY = re.compile(r"\brespective(?:ly)?\b|\bin\s+(?:that|the\s+same|this)\s+order\b|\bresp\.", re.I)

# a word that is part of a statement, not a short noun after a record number ("PO-1004 pumps and PO-1005 valves")
_VERBISH = (r"will|shall|would|should|can|could|may|might|must|is|are|was|were|be|been|being|has|have|had|ship\w*|"
            r"deliver\w*|dispatch\w*|despatch\w*|submit\w*|arriv\w*|follow\w*|due|expect\w*|ready|now|still|not|then|"
            r"which|that|who|confirm\w*|delay\w*|late|complet\w*|issu\w*|sent|releas\w*|goes|go|going|leav\w*|"
            r"come\w*|reach\w*|land\w*|slip\w*|move\w*|revis\w*|replac\w*|need\w*|require\w*")
_GLUE_TOKEN = (r"(?:,\s*(?:and\s+|or\s+)?|/|&|\+|\band/or\s+|\band\s+(?:also\s+)?|\bor\s+|\bplus\s+|"
               r"\bas\s+well\s+as\s+|\balong\s+with\s+|\btogether\s+with\s+)")
_LIST_GAP = re.compile(rf"^(?:\s+(?!(?:{_VERBISH})\b)[\w'/-]+){{0,3}}\s*{_GLUE_TOKEN}\s*(?:(?:both|also|the|our|order|"
                       r"orders|po|sub)\s+)*$", re.I)
_DATE_GLUE = re.compile(r"^\s*(?:,|/|&|\band\b|\bor\b|\bnor\b|\bplus\b|,\s*and|,\s*or)\s*(?:on\s+)?$", re.I)
_DATE_RANGE_GLUE = re.compile(r"^\s*(?:to|until|till|through|thru|-)\s*$", re.I)
_STRONG_CUE = re.compile(
    r"\b(?:after|following|before|prior\s+to|ahead\s+of|once|until|till|pending|awaiting|upon|"
    r"replac(?:es|ed|ing)|supersed(?:es|ed|ing)|instead\s+of|in\s+place\s+of|versus|vs\.?|than|from|due\s+to|"
    r"because\s+of|behind|as\s+per|(?:approval|acceptance|clearance|sign-?off|receipt|payment)\s+of)"
    r"\s*(?:(?:the|our|your|its|an?|order|po|purchase\s+order|submittal|ref|no\.?)\s+)*$", re.I)
_TOPIC_CUE = re.compile(r"\b(?:regarding|re|about|concerning|ref\.?|reference|on|update\s+on)\s*:?\s*"
                        r"(?:(?:the|our|order|po|purchase\s+order|submittal|ref|no\.?)\s+)*$", re.I)
_RELATION_CUE = re.compile(r"\b(?:for|under|of|against|per|with|to|in|at|within|related\s+to|relating\s+to|"
                           r"linked\s+to|in\s+connection\s+with|part\s+of|attached\s+to)\s*"
                           r"(?:(?:the|our|your|its|an?|order|po|purchase\s+order|submittal|ref|no\.?)\s+)*$", re.I)
_WHICH = re.compile(r"^\s*,?\s*(?:which|that|who|whose)\b", re.I)
_SEPARATOR = re.compile(r"[;|]")
_TOPIC_SPLIT = re.compile(r"[;|]|:(?=\s|$)")
_CONTRAST = re.compile(r"\b(?:but|however|although|though|whereas|while|yet|except)\b|"
                       r"\band\s+(?:will|now|then|is|are|it|we|they|shall)\b|[.!?]", re.I)
_AFTER_CUT = re.compile(r"[,;:]|\b(?:and|but|however|while|whereas|though|although|yet|so|because|as|which|that|"
                        r"when|if)\b", re.I)
_ABBREV = re.compile(r"\b(?:jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|approx|ca|no|ref|inc|ltd|co|mr|mrs|ms|"
                     r"dr|st|vs|etc|fig|qty)\.$", re.I)


_STAGES = (
    ("dispatch", re.compile(r"\b(?:ship(?:s|ped|ping|ment)?|dispatch\w*|despatch\w*|ex[- ]?works|ex[- ]?factory|etd|"
                            r"collect\w*|ready\s+(?:for\s+)?(?:collection|dispatch|shipment|shipping)|loaded|leav\w*|"
                            r"fob)\b", re.I)),
    ("arrival", re.compile(r"\b(?:arriv\w*|deliver\w*|on[- ]site|eta|reach\w*|land\w*|at\s+site|receiv\w*|"
                           r"site\s+delivery)\b", re.I)),
    ("approval", re.compile(r"\b(?:approv\w*|review\w*|returned|sign-?off)\b", re.I)),
    ("submission", re.compile(r"\b(?:submi\w*|resubmi\w*|issu\w*|upload\w*|send|sent)\b", re.I)),
)


def _stage(scope: str) -> str:
    """The step the words just before a date talk about: the one named nearest the date."""
    best, at = "", -1
    for name, rx in _STAGES:
        for m in rx.finditer(scope):
            if m.end() > at:
                best, at = name, m.end()
    return best


# ---------------------------------------------------------------- sentences
def sentence_spans(text: str) -> list[tuple[int, int]]:
    """Spans of the sentences (and lines) of `text`. "Mar. 12" and "approx. 5" do not end a sentence."""
    spans, pos = [], 0
    for m in re.finditer(r"(?<=[.!?])[ \t]+|\n+", text):
        if "\n" not in m.group() and _ABBREV.search(text[max(0, m.start() - 8):m.start()]):
            continue
        spans.append((pos, m.start()))
        pos = m.end()
    spans.append((pos, len(text)))
    out = []
    for a, b in spans:
        seg = text[a:b]
        if seg.strip():
            out.append((a + len(seg) - len(seg.lstrip()), b - (len(seg) - len(seg.rstrip()))))
    return out


# ---------------------------------------------------------------- reading one sentence
def read_claims(sentence: str, dates: list[tuple], mentions: list[Mention]) -> list[Claim]:
    """One Claim per date. `dates`: [(start, end, value)] or [(start, end, value, payload)], positions in `sentence`."""
    ds = sorted(((d[0], d[1], d[2], d[3] if len(d) > 3 else None) for d in dates), key=lambda d: d[0])
    if not ds:
        return []
    text = _mask(sentence, ds)
    an = _Analysis(text, ds, sorted(mentions, key=lambda m: m.start))
    claims = [_claim(an, i) for i in range(len(ds))]
    claims = _hedge_all(an, claims)
    claims = _respectively(an, claims)
    return claims


def subjects_of(sentence: str, mentions: list[Mention]) -> tuple:
    """The records the sentence is about (context mentions left out), for a reader that carries the topic on."""
    an = _Analysis(_mask(sentence, []), [], sorted(mentions, key=lambda m: m.start))
    return tuple(dict.fromkeys(k for g in an.sentence_groups for k in g.keys))


def _mask(s: str, ds) -> str:
    """Same length as `s`: brackets that hold no date are removed ("shop drawings (SUB-002) for ..." reads as one
    clause); brackets that hold a date become ';' (their own clause)."""
    chars = list(s)
    for m in re.finditer(r"\(([^()]*)\)", s):
        dated = any(m.start(1) <= d[0] < m.end(1) for d in ds)
        chars[m.start()] = chars[m.end() - 1] = ";" if dated else " "
    return "".join(chars)


@dataclass
class _Group:
    mentions: list
    cue: str | None = None  # None | "topic" | "relation" | "strong"
    either: bool = False  # joined with "or": it is one OR the other

    @property
    def start(self): return self.mentions[0].start
    @property
    def keys(self): return tuple(dict.fromkeys(m.key for m in self.mentions))
    @property
    def kinds(self): return {m.kind for m in self.mentions if m.kind}


def _pieces(text: str, pattern: re.Pattern) -> list[tuple[int, int]]:
    out, pos = [], 0
    for m in pattern.finditer(text):
        out.append((pos, m.start()))
        pos = m.end()
    out.append((pos, len(text)))
    return out


class _Analysis:
    """The sentence cut into clauses, with the record groups of each clause."""

    def __init__(self, text: str, ds: list, mentions: list[Mention]):
        self.text, self.ds, self.mentions = text, ds, mentions
        self.hard = _pieces(text, _SEPARATOR)
        self.topic = _pieces(text, _TOPIC_SPLIT)
        self.groups: dict[tuple, list[_Group]] = {p: self._groups_in(p) for p in self.topic}
        self.sentence_groups = [g for gs in self.groups.values() for g in gs]

    def piece_of(self, pieces, pos):
        return next((p for p in pieces if p[0] <= pos <= p[1]), pieces[-1])

    def _groups_in(self, piece) -> list[_Group]:
        a, b = piece
        ms = [m for m in self.mentions if a <= m.start < b]
        ds = [d for d in self.ds if a <= d[0] < b]
        events = sorted([(m.start, m.end, "m", m) for m in ms] + [(d[0], d[1], "d", d) for d in ds], key=lambda e: e[0])
        groups: list[_Group] = []
        prev_end, prev_kind = a, None
        for start, end, kind, obj in events:
            if kind == "m":
                gap = self.text[prev_end:start]
                if prev_kind == "m" and groups and _LIST_GAP.match(gap):
                    groups[-1].mentions.append(obj)
                    groups[-1].either |= bool(re.search(r"\bor\b", gap, re.I))
                else:
                    groups.append(_Group([obj], cue=_cue(gap), either=False))
                    nxt = self.text[end:end + 12]
                    if groups[-1].cue == "strong" and _WHICH.match(nxt) and ds and ds[-1][0] > end:
                        groups[-1].cue = None  # "after PO-1004, which ships 12 March": the date is PO-1004's
            prev_end, prev_kind = end, kind
        # keep the subject groups: the first record of "X for Y under Z" is the subject, the others are context
        keep, seen = [], False
        for g in groups:
            if g.cue == "strong":
                continue
            if g.cue == "relation" and seen:
                continue
            keep.append(g)
            seen = True
        return keep


def _cue(gap: str) -> str | None:
    tail = gap[-60:]
    if _STRONG_CUE.search(tail):
        return "strong"
    if _TOPIC_CUE.search(tail):
        return "topic"
    if _RELATION_CUE.search(tail):
        return "relation"
    return None


def _clause_kind(text: str) -> str | None:
    d, s = bool(_DELIVERY_WORDS.search(text)), bool(_SUBMITTAL_WORDS.search(text))
    return "delivery" if d and not s else "submittal" if s and not d else None


def _claim(an: _Analysis, i: int) -> Claim:
    start, end, value, payload = an.ds[i]
    hard = an.piece_of(an.hard, start)
    role, why, is_new = _role(an, i, hard)
    kind = _clause_kind(an.text[hard[0]:hard[1]])
    subjects, vague = _subjects(an, i)
    if role in LIVE and not vague:
        known = [m.kind for g in _groups_of(an, subjects) for m in g.mentions if m.kind]
        if kind == "submittal" and known and set(known) == {"delivery"}:
            role, why = "unrelated", "a submittal date, not a delivery date"
    if role in SKIPPED:
        vague = ""
    prev = an.ds[i - 1] if i > 0 and hard[0] <= an.ds[i - 1][0] < hard[1] else None
    stage = _stage(_CONTRAST.split(an.text[prev[1] if prev else hard[0]:start])[-1])
    return Claim(start, end, value, role, subjects, why, vague, is_new, kind, payload, stage)


def _groups_of(an: _Analysis, subjects: tuple) -> list[_Group]:
    return [g for g in an.sentence_groups if set(g.keys) & set(subjects)]


# ---- role
def _role(an: _Analysis, i: int, hard: tuple) -> tuple[str, str, bool]:
    start, end = an.ds[i][0], an.ds[i][1]
    text = an.text
    prev = an.ds[i - 1] if i > 0 and hard[0] <= an.ds[i - 1][0] < hard[1] else None
    if prev is not None:
        gap = text[prev[1]:start]
        if _DATE_GLUE.match(gap):  # "1 March or 2 March", "12 March and 15 March": the same cue covers both
            role, why, new = _role(an, i - 1, hard)
            return role, why, new
        if _DATE_RANGE_GLUE.match(gap):  # "from X to Y": Y replaces X when X is old, else it is a window
            role, why, new = _role(an, i - 1, hard)
            return ("promise", "", True) if role == "old" else (("bound", why or "a window", False))
    scope = text[prev[1] if prev else hard[0]:start]
    scope = _CONTRAST.split(scope)[-1]
    after = _AFTER_CUT.split(text[end:min(hard[1], end + 70)])[0]
    new = bool(_NEW_MARK.search(scope))
    if _UNREL_BEFORE.search(scope) or _UNREL_AFTER.search(after):
        return "unrelated", "not a delivery or submittal date", new
    if _OLD_BEFORE.search(scope) or _OLD_AFTER.search(after):
        return "old", "an earlier date that no longer holds", new
    past = _PAST_EVENT.search(scope)
    if past and not _FUTURE_AUX.search(scope[:past.start()]):
        return "old", "something that already happened", new
    if _NEG_BEFORE.search(_NEG_BENIGN.sub(" ", scope)) or _NEG_AFTER.search(after):
        return "negated", "a date the vendor says it cannot meet", new
    if _BOUND_BEFORE.search(scope):
        return "bound", "an open-ended date, not a commitment", new
    return "promise", "", new


# ---- hedges
def _hedge_all(an: _Analysis, claims: list[Claim]) -> list[Claim]:
    """Mark a claim `hedged` when a hedge phrase belongs to it. A hedge belongs to the dates next to it (between the
    date before and the date after). When the clause holds only live dates, a hedge that leads or trails the whole
    clause belongs to all of them ("Subject to the mill, X ships 12 March and Y 20 March"). When the clause names
    several records, a hedge inside it belongs only to the records of its own stretch of text."""
    out = list(claims)
    for hard in an.hard:
        a, b = hard
        idx = [i for i, c in enumerate(out) if a <= c.start < b]
        if not idx:
            continue
        all_live = all(out[i].role in LIVE for i in idx)
        groups = sorted((g for p in an.topic if a <= p[0] and p[1] <= b for g in an.groups[p]), key=lambda g: g.start)
        hedges = [(a + m.start(), m.group(0).strip()) for rx in (COND, APPROX) for m in rx.finditer(an.text[a:b])
                  if not _in_date(an, a + m.start())]
        for n, i in enumerate(idx):
            c = out[i]
            if c.role not in ("promise", "bound") or c.vague:
                continue
            lo = out[idx[n - 1]].end if n else a
            hi = out[idx[n + 1]].start if n + 1 < len(idx) else b
            for pos, phrase in sorted(hedges):
                near = lo <= pos < hi
                edge = all_live and (pos < out[idx[0]].start or pos >= out[idx[-1]].end)
                if not (near or edge):
                    continue
                if len(groups) > 1 and pos >= groups[0].start:
                    owner = [g for g in groups if g.start <= pos][-1]
                    if not set(owner.keys) & set(c.subjects):
                        continue
                out[i] = replace(c, role="hedged", why=phrase)
                break
    return out


def _in_date(an: _Analysis, pos: int) -> bool:
    return any(d[0] <= pos < d[1] for d in an.ds)


# ---- subject
def _subjects(an: _Analysis, i: int) -> tuple[tuple, str]:
    start, end = an.ds[i][0], an.ds[i][1]
    piece = an.piece_of(an.topic, start)
    groups = an.groups[piece]
    if groups:
        first_event = min([g.start for g in groups] + [d[0] for d in an.ds if piece[0] <= d[0] < piece[1]])
        if first_event == groups[0].start:  # "PO-1004 ships 12 March ...": the latest record named before the date
            before = [g for g in groups if g.start < start]
            g = before[-1] if before else groups[0]
        else:  # "On 12 March PO-1004 ships ...": the first record named after the date, else the last before it
            after = [g for g in groups if g.start >= end]
            g = after[0] if after else [x for x in groups if x.start < start][-1]
        if g.either:
            return g.keys, "the date is for one of " + " or ".join(g.keys) + ", it does not say which"
        return g.keys, ""
    # no record in the date's own clause: use the sentence's, when it names exactly one
    allg = an.sentence_groups
    if not allg:
        return (None,), ""
    if len(allg) == 1:
        g = allg[0]
        if g.either:
            return g.keys, "the date is for one of " + " or ".join(g.keys) + ", it does not say which"
        if len(g.kinds) > 1:
            return g.keys, "a heading that names an order and a submittal does not say which one the date is for"
        return g.keys, ""
    keys = tuple(dict.fromkeys(k for g in allg for k in g.keys))
    return keys, "the sentence names several records and does not say which one this date is for"


# ---- "respectively"
def _respectively(an: _Analysis, claims: list[Claim]) -> list[Claim]:
    out = list(claims)
    for a, b in an.hard:
        if not _RESPECTIVELY.search(an.text[a:b]):
            continue
        idx = [i for i, c in enumerate(out) if a <= c.start < b and c.role in LIVE]
        groups = [g for p in an.topic if a <= p[0] and p[1] <= b for g in an.groups[p]]
        members = [k for g in groups for k in g.keys]
        pairable = (len(groups) == 1 and not groups[0].either and len(members) == len(idx) >= 2
                    and all(_DATE_GLUE.match(an.text[out[x].end:out[y].start]) for x, y in zip(idx, idx[1:])))
        for n, i in enumerate(idx):
            if pairable:
                out[i] = replace(out[i], subjects=(members[n],), vague="")
            elif len(members) >= 2 or not members:
                out[i] = replace(out[i], vague='"respectively" does not pair the records and the dates one to one')
    return out


# ---------------------------------------------------------------- one email
@dataclass
class Settled:
    promised: dict  # record key -> its one promise Claim
    vague: dict  # record key -> why it gets no date
    ignored: list  # claims that never give a record a date (old, negated, unrelated)


def settle(claims: list[Claim], sole: tuple | None = None) -> Settled:
    """Across all the claims of one email: each record ends with one promise, or is vague.

    `sole`: (key, kind) when the email names exactly one record; a sentence that names none ("It now ships on
    12 March") is then about that record, unless it is plainly the other kind of date (a submittal date for an order)."""
    work, ignored = [], []
    for c in claims:
        if c.subjects == (None,) and sole and c.role in LIVE:
            if c.kind and sole[1] and c.kind != sole[1]:
                ignored.append(replace(c, role="unrelated", why="a date of the other kind than the record named"))
                continue
            c = replace(c, subjects=(sole[0],))
        (ignored if c.role in SKIPPED else work).append(c)
    order = {id(c): n for n, c in enumerate(work)}
    by_key: dict = defaultdict(list)
    for c in work:
        for k in c.subjects:
            by_key[k].append(c)
    promised: dict = {}
    vague: dict = {}
    for k, cs in by_key.items():
        unclear = next((c for c in cs if c.vague), None)
        if unclear:
            vague[k] = unclear.vague
            continue
        promises = [c for c in cs if c.role == "promise"]
        values = {c.value for c in promises}
        if len(values) > 1:
            marked = [c for c in promises if c.new]
            last = max(marked, key=lambda c: order[id(c)], default=None)
            if last and len({c.value for c in marked}) == 1 and all(
                    order[id(c)] < order[id(last)] for c in promises if c.value != last.value):
                promises = [last]  # "PO-1004 ships 1 March, now 12 March": the text itself names the replacement
                values = {last.value}
            else:
                vague[k] = "two different dates are given (" + " and ".join(sorted(str(v) for v in values)) + ")"
                continue
        if not promises:
            continue
        others = {c.value for c in cs if c.role in ("hedged", "bound")} - values
        if others:
            vague[k] = "it also gives a different date that is approximate, conditional or open-ended"
            continue
        promised[k] = promises[0]
    return Settled(dict(sorted(promised.items(), key=lambda kv: order[id(kv[1])])), vague, ignored)

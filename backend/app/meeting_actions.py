"""Action items in meeting minutes and action logs.

Minutes (DOCX, PDF, XLSX, CSV, TXT) keep their actions in a table or a numbered list:

    No | Action                          | Owner      | Due
    3  | Submit revised layout drawings  | J. Smith   | by Fri 26th February
    4  | Confirm crane booking           | Site team  | 5th March 2027

`read_actions(...)` turns that into rows: number, owner, action, due date, plus the page and the exact line
(so every row can be cited). `classify(...)` then sets each row against today:

    done        the log says closed, or an email / record shows it was done (the evidence is attached)
    due today   the due date is today
    overdue     the due date has passed and nothing shows it was done
    future      the due date is ahead
    no date     no due date could be read (the text is shown, nothing is guessed)

A row is "done" only with evidence. "Not done" is never claimed: an open action past its date is "overdue, no
sign of completion in the records".
"""
import re
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.models import DeliveryRecord, EmailMessage, ProjectDocument, PurchaseOrder, ScheduleActivity, Submittal
from app.schedule_link import code_in, words
from app.textdates import deadline_of, find_dates, fmt

PAGE = re.compile(r"^\[Page (\d+)\]\s*$")
DONE_WORDS = re.compile(r"\b(?:done|closed|complete[d]?|actioned|finished|resolved|achieved|signed off)\b|"
                        "[\u2713\u2714\u2705]", re.I)
OPEN_WORDS = re.compile(r"\b(?:open|ongoing|in progress|pending|not started|outstanding|tbc|wip|incomplete|"
                        r"partly|partially)\b|\b(?:not|never|no)\b[\w\s]{0,12}\b(?:done|closed|complete\w*|"
                        r"actioned|finished|resolved)\b", re.I)
DONE_CUE = re.compile(r"\b(?:submitted|attached|enclosed|please find|sent|completed?|done|issued|confirmed|delivered|"
                      r"approved|uploaded|resubmitted|booked|signed|installed|finished)\b", re.I)
# a sentence that talks about the future, a request or a doubt is not proof that something was done
NOT_PROOF = re.compile(r"\b(?:will|shall|would|should|going to|to be|not yet|have not|has not|haven't|hasn't|yet to|"
                       r"please|pending|awaiting|await|when|once|until|if|unless|cannot|can't|unable|delay\w*|"
                       r"expect\w*|aim|plan\w*|kindly|confirm (?:that|whether|if)|let us know|need\w*)\b", re.I)

_NUM = re.compile(r"^\s*(?:(?:action|item|ref)\s*)?(?:#\s*)?([A-Za-z]{0,3}-?\d{1,3}(?:\.\d{1,2})?)[.):]?\s*$", re.I)
_LINE_ROW = re.compile(r"^\s*(?:(?:action|item)\s+)?([A-Za-z]{0,3}-?\d{1,3}(?:\.\d{1,2})?)[.):]?\s+(\S.*)$", re.I)
_OWNER_LABEL = re.compile(r"\b(?:owner|resp(?:onsible)?|action by|assigned to|by whom|who)\s*[:\-]\s*([^|;,.]{2,40})", re.I)
_OWNER_LEAD = re.compile(r"^((?:[A-Z][\w.&'-]*)(?:\s+(?:and\s+)?[A-Z][\w.&'-]*){0,3})\s+(?:to|will|shall|must|should|"
                         r"are to|is to)\s+", re.U)


# ---------------------------------------------------------------- reading the rows
def _kind_of(header: str) -> str | None:
    raw = header.strip()
    if raw in ("#", "No", "No.", "S/N", "Sl", "Sl.", "SN"):
        return "number"
    h = re.sub(r"[^a-z ]", " ", raw.lower()).strip()
    h = re.sub(r"\s+", " ", h)
    if not h:
        return None
    if re.search(r"\b(?:closed|completed|actual|done|finished)\b", h) and re.search(r"\bdate|\bon\b", h):
        return "closed"
    if re.search(r"\b(?:raised|opened|logged|created|issued|meeting|start|started|minuted)\b", h):
        return None  # a date column, but not the deadline
    if re.search(r"\b(?:due|deadline|target|complete by|completion|when|date|by when)\b", h) and not re.search(
            r"\b(?:owner|responsib\w*)\b", h):
        return "due"
    if re.search(r"\b(?:owner|responsib\w*|assigned|assignee|action by|who|resp|lead|by|allocated|person)\b", h):
        return "owner"
    if re.search(r"\b(?:status|progress|closed|done|state|open closed)\b", h):
        return "status"
    if re.search(r"\b(?:action|actions|description|task|details|item description|matter|activity|decision)\b", h):
        return "action"
    if re.search(r"^(?:no|nr|num|number|ref|id|item|sl no|sr no|sn|s n|item no|action no|ref no|item number|"
                 r"action ref|action number|action id|point)$", h):
        return "number"
    return None


def _header_map(cells: list[str]) -> dict[str, int] | None:
    kinds = [_kind_of(c) for c in cells]
    if "action" not in kinds or not ({"owner", "due"} & set(kinds)):
        return None
    out: dict[str, int] = {}
    for i, k in enumerate(kinds):
        if k and k not in out:
            out[k] = i
    return out


def _guess_map(cells: list[str], ref: date) -> dict[str, int]:
    """No header: read the cells themselves. A cell with a date is the due date, a short first cell holding a number is
    the number, the longest remaining cell is the action, a short one is the owner."""
    m: dict[str, int] = {}
    if cells and _NUM.match(cells[0]):
        m["number"] = 0
    for i, c in enumerate(cells):
        if "due" not in m and find_dates(c, ref) and i != m.get("number"):
            m["due"] = i
    rest = [i for i in range(len(cells)) if i not in m.values()]
    if rest:
        m["action"] = max(rest, key=lambda i: len(cells[i]))
        rest.remove(m["action"])
    if rest:
        m["owner"] = min(rest, key=lambda i: len(cells[i]) if cells[i] else 999)
    return m


def _cells(line: str) -> list[str]:
    """The cells of a table row written 'a | b | c' (an empty last cell is kept), or [] for an ordinary line."""
    if "|" not in line:
        return []
    body = line.strip()
    if body.startswith("|") and body.endswith("|") and len(body) > 1:  # markdown style: | a | b |
        body = body[1:-1]
    return [c.strip() for c in body.split("|")]


_TEAMISH = re.compile(r"\b(?:team|dept|department|contractor|group|office|consultant|engineer|manager|architect|"
                      r"client|ltd|llc|inc|co)\b\.?$", re.I)


def _split_owner(before: str, known: list[str]) -> tuple[str, str]:
    """('action', 'owner') from the words left on a line once the date is taken out: 'Submit drawings, J. Smith'.
    An owner is a short part made of capitalised words, a team-like name, or a name the project uses; if no part
    qualifies the owner is empty (nobody is guessed)."""
    parts = [p.strip() for p in re.split(r"\s*[,;]\s*|\s+-\s+", before) if p.strip()]
    if len(parts) < 2:
        return before, ""
    longest = max(parts, key=len)
    for p in parts:
        if p is longest:
            continue
        ws = p.split()
        named = any(p.lower() == k.lower() for k in known)
        capped = 1 <= len(ws) <= 4 and all(w[0].isupper() or w.lower() in ("and", "&") for w in ws)
        if named or capped or (len(ws) <= 4 and _TEAMISH.search(p)):
            rest = [q for q in parts if q is not p]
            return ", ".join(rest), p
    return before, ""


def _owner_from_text(text: str, known: list[str] | None = None) -> str | None:
    m = _OWNER_LABEL.search(text)
    if m:
        return m[1].strip()
    m = _OWNER_LEAD.match(text.strip())
    if m:
        return m[1].strip()
    low = text.lower().rstrip(" .,;:")
    for name in sorted(known or [], key=len, reverse=True):  # a name the project or the log itself uses
        if len(name) >= 3 and re.search(rf"(?<![A-Za-z0-9]){re.escape(name.lower())}(?![A-Za-z0-9])", low):
            return name
    return None


def _snippet(line: str, limit: int = 240) -> str:
    line = re.sub(r"\s+", " ", line).strip()
    if len(line) <= limit:
        return line
    return line[:limit].rsplit(" ", 1)[0]


def _meeting_date(text: str, fallback: date) -> date:
    """The date the minutes were written: the first date near the top, if a label like 'Date' or 'Meeting' precedes it."""
    head = "\n".join(text.splitlines()[:25])
    for m in re.finditer(r"\b(?:meeting\s+date|date\s+of\s+meeting|date|held\s+on|minutes\s+of)\b[^\n]{0,40}", head,
                         re.I):
        d = find_dates(m[0], fallback)
        if d:
            return d[0].value
    return fallback


def _owners_in_log(text: str) -> list[str]:
    """Short names written in the log's own owner column (they help to find the owner on a line that is not a row)."""
    out: list[str] = []
    header: dict[str, int] | None = None
    for raw in text.splitlines():
        cells = _cells(raw)
        if not cells:
            continue
        hm = _header_map(cells)
        if hm:
            header = hm
            continue
        i = (header or {}).get("owner")
        if i is not None and i < len(cells) and 2 < len(cells[i]) <= 30 and not _kind_of(cells[i]):
            out.append(cells[i])
    return list(dict.fromkeys(out))


def read_actions(text: str, today: date, known_owners: list[str] | None = None) -> dict:
    """Rows from the text of one document. -> {"rows": [...], "meeting_date": iso, "unreadable": [lines]}
    `known_owners` are names the project uses (vendors, contacts); they help to find the owner on a line that is not a
    table row. A name is never made up: with no owner found the row says "not stated"."""
    ref = _meeting_date(text, today)
    rows: list[dict] = []
    unreadable: list[str] = []
    page = 1
    header: dict[str, int] | None = None
    width = 0
    own = list(known_owners or []) + _owners_in_log(text)
    for raw in text.splitlines():
        pm = PAGE.match(raw)
        if pm:
            page, header = int(pm[1]), None
            continue
        line = raw.strip()
        if not line:
            continue
        cells = _cells(line)
        if cells:
            hm = _header_map(cells)
            if hm:
                header, width = hm, len(cells)
                continue
            if len(cells) < 3:
                continue
            if header and 3 <= len(cells) < width:
                cells += [""] * (width - len(cells))  # a row that stops early: the missing cells are empty
            m = header if header and len(cells) == width else _guess_map(cells, ref)
            if "action" not in m:
                continue
            action = cells[m["action"]] if m["action"] < len(cells) else ""
            if not action or _kind_of(action) == "action" and len(action) < 12:
                continue

            def cell(key: str) -> str:
                return cells[m[key]] if key in m and m[key] < len(cells) else ""
            rows.append(_row(cell("number"), cell("owner") or _owner_from_text(action, own) or "", action,
                             cell("due"), cell("status"), ref, page, line, cell("closed")))
            continue
        lm = _LINE_ROW.match(line)  # "3 Submit the drawings, J. Smith, by Fri 26th February"
        if lm and len(lm[2]) > 12:
            body = lm[2]
            fd = deadline_of(body, ref)
            if fd is None:
                unreadable.append(_snippet(line, 120))
                continue
            before = (body[:fd.start] + body[fd.end:]).strip(" ,;:-")
            before = re.sub(r"\b(?:by|due|before|on)\s*$", "", before, flags=re.I).strip(" ,;:-")
            owner = _owner_from_text(body, own) or ""
            action = before or body
            if owner and action.lower().rstrip(" .,;:").endswith(owner.lower()):  # "... survey Contractor Ltd"
                action = action[:len(action.rstrip(" .,;:")) - len(owner)].strip(" ,;:-")
            if not owner:
                action, owner = _split_owner(action, own)
            rows.append(_row(lm[1], owner, action, body[fd.start:fd.end], "", ref, page, line))
    return {"rows": rows, "meeting_date": ref.isoformat(), "unreadable": unreadable}


def _row(number: str, owner: str, action: str, due_text: str, status: str, ref: date, page: int, line: str,
         closed_text: str = "") -> dict:
    fd = deadline_of(due_text, ref) if due_text else None
    if fd is None:  # a due phrase may sit inside the action cell ("... by Fri 26th February")
        fd = deadline_of(action, ref)
    closed = find_dates(closed_text, ref)
    return {"number": number.strip(), "owner": owner.strip() or "not stated",
            "action": re.sub(r"\s+", " ", action).strip(),
            "due_text": due_text.strip(), "due_date": fd.value.isoformat() if fd else None,
            "due_ambiguous": bool(fd and fd.ambiguous), "due_note": fd.note if fd else "",
            "log_status": status.strip(), "closed_text": closed_text.strip(),
            "closed_date": closed[0].value.isoformat() if closed else None, "page": page, "quote": _snippet(line)}


# ---------------------------------------------------------------- evidence that an action was done
def _sentences(text: str) -> list[str]:
    return [x.strip() for x in re.split(r"(?<=[.!?])\s+|\n+", text) if len(x.strip()) >= 12]


def _proof_sentence(text: str, mine: set[str], need: int) -> str | None:
    """A sentence that says something was done (past tense, no request, no promise) and shares `need` distinctive
    words with the action."""
    for s in _sentences(text):
        if DONE_CUE.search(s) and not NOT_PROOF.search(s) and len(mine & words(s)) >= need:
            return _snippet(s, 200)
    return None


def completion_evidence(db: Session, project_id: str, action: dict, since: date | None) -> dict | None:
    """Proof in the project's own records that an action was done, or None. Two kinds are accepted:
    a record the action names (SUB-004 now sent or approved, a PO now delivered), or an email dated after the meeting
    whose own sentence says it was done and repeats the action's distinctive words. A request, a promise or a doubt
    ("please submit", "will be sent", "not yet") never counts."""
    text = action["action"]
    for s in db.scalars(select(Submittal).where(Submittal.project_id == project_id)):
        if not code_in(text, s.number):
            continue
        sent = s.status in ("submitted", "under_review") and s.submitted_on and (not since or s.submitted_on >= since)
        if sent or s.status == "approved":
            return {"type": "submittal", "id": s.id, "label": f"{s.number} is {s.status.replace('_', ' ')} in the "
                    f"submittal tracker" + (f" (sent {fmt(s.submitted_on)})" if s.submitted_on else ""),
                    "source": "Submittal tracker"}
    for po in db.scalars(select(PurchaseOrder).where(PurchaseOrder.project_id == project_id)):
        if code_in(text, po.po_number):
            dl = db.scalar(select(DeliveryRecord).where(DeliveryRecord.purchase_order_id == po.id,
                                                        DeliveryRecord.status == "delivered"))
            if dl and (not since or not dl.actual_date or dl.actual_date >= since):
                return {"type": "delivery", "id": dl.id, "label": f"{po.po_number} is delivered"
                        + (f" ({fmt(dl.actual_date)})" if dl.actual_date else ""), "source": "Delivery records"}
    mine = words(text)
    if len(mine) < 2:
        return None
    for e in db.scalars(select(EmailMessage).where(EmailMessage.project_id == project_id)
                        .order_by(EmailMessage.sent_at.desc())):
        if since and e.sent_at.date() < since:
            continue
        if len(mine & words(f"{e.subject} {e.body}")) < 2:
            continue
        sentence = _proof_sentence(e.body, mine, 2) or (
            _proof_sentence(e.body, mine, 1) if len(mine & words(e.subject)) >= 2 else None)
        if sentence:
            return {"type": "email", "id": e.id, "label": f"{e.direction} email '{e.subject[:60]}' "
                    f"({fmt(e.sent_at.date())})", "source": "Project emails", "quote": sentence}
    return None


# ---------------------------------------------------------------- classify against today
def _log_says_done(row: dict) -> str | None:
    """Why the log itself marks the action closed (a closed date, or a status that says so), else None."""
    if row.get("closed_date"):
        return f"the log gives a closed date, {fmt(row['closed_date'])}"
    st = row.get("log_status") or ""
    if st and DONE_WORDS.search(st) and not OPEN_WORDS.search(st):
        return f"the log marks it '{st}'"
    return None


def classify(row: dict, today: date, evidence: dict | None) -> dict:
    due = date.fromisoformat(row["due_date"]) if row["due_date"] else None
    logged = _log_says_done(row)
    if logged:
        status, why = "done", logged
    elif evidence:
        status, why = "done", f"evidence: {evidence['label']}"
    elif due is None:
        status, why = "no date", "no due date could be read from the line"
    elif due == today:
        status, why = "due today", "due date is today"
    elif due < today:
        status, why = "overdue", "past its due date and nothing in the records shows it was done"
    else:
        status, why = "future", "due date is ahead"
    out = dict(row)
    out.update(status=status, why=why, evidence=evidence,
               days_overdue=(today - due).days if due and due < today and status == "overdue" else 0,
               days_until=(due - today).days if due and due > today else 0)
    return out


ORDER = {"overdue": 0, "due today": 1, "future": 2, "no date": 3, "done": 4}


def find_documents(db: Session, project_id: str, hint: str = "") -> list[ProjectDocument]:
    """Documents that look like minutes or an action log: by name, type, or an Action / Owner / Due header."""
    docs = list(db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == project_id)))
    named = [d for d in docs if hint and d.filename and d.filename.lower() in hint.lower()]
    if named:
        return named
    out = []
    for d in docs:
        name = f"{d.title} {d.filename}".lower()
        body = d.content_text or ""
        if re.search(r"\b(?:minutes|action\s*(?:log|list|items?|tracker|register)|mom)\b", name) or (
                re.search(r"\baction", body[:3000], re.I) and re.search(r"\b(?:owner|responsible|action by)\b",
                                                                        body[:3000], re.I)
                and re.search(r"\b(?:due|deadline|by when)\b", body[:3000], re.I)):
            out.append(d)
    return out


def _known_owners(db: Session, project_id: str) -> list[str]:
    from app.models import Vendor

    names: list[str] = []
    for v in db.scalars(select(Vendor).where(Vendor.project_id == project_id)):
        names += [v.name, v.contact_name]
    return [n for n in dict.fromkeys(names) if n]


def actions_report(db: Session, project_id: str, hint: str = "", today: date | None = None) -> dict:
    today = today or clock.today(db)
    docs = find_documents(db, project_id, hint)
    rows: list[dict] = []
    limits: list[str] = []
    unread: list[str] = []
    owners = _known_owners(db, project_id)
    if not docs:
        limits.append("no_action_document: no meeting minutes or action log was found among the project documents.")
    for d in docs:
        parsed = read_actions(d.content_text or "", today, owners)
        if not parsed["rows"]:
            limits.append(f"no_actions_read: no action rows could be read from '{d.title}'"
                          + (f" ({len(parsed['unreadable'])} numbered line(s) had no date)" if parsed["unreadable"] else "")
                          + ". It may be a scanned image or use a layout Amber does not read. A person should read it.")
        unread += [f"{d.title}: {u}" for u in parsed["unreadable"]]
        since = date.fromisoformat(parsed["meeting_date"]) if parsed["meeting_date"] else None
        for r in parsed["rows"]:
            ev = None if _log_says_done(r) else completion_evidence(db, project_id, r, since)
            c = classify(r, today, ev)
            c.update(document_id=d.id, document_title=d.title, meeting_date=parsed["meeting_date"])
            if r["due_note"]:
                c["why"] += f" (date note: {r['due_note']})"
            rows.append(c)
    rows.sort(key=lambda r: (ORDER[r["status"]], r["due_date"] or "9999"))
    counts = {k: sum(1 for r in rows if r["status"] == k) for k in ORDER}
    if unread:
        limits.append(f"undated_lines: {len(unread)} numbered line(s) had no readable date and are not in the table: "
                      + "; ".join(unread[:3]))
    missing_owner = [r for r in rows if r["owner"] == "not stated"]
    if missing_owner:
        limits.append(f"owner_not_stated: {len(missing_owner)} action(s) have no readable owner; nobody was guessed.")
    return {"rows": rows, "counts": counts, "documents": [{"id": d.id, "title": d.title} for d in docs],
            "limits": limits, "today": today.isoformat()}


def table_of(rows: list[dict]) -> dict:
    """The table people read: No | Action | Owner | Due | Status | Evidence"""
    cols = ["No", "Action", "Owner", "Due", "Status", "Evidence"]
    body = []
    for r in rows:
        due = fmt(r["due_date"]) if r["due_date"] else (r["due_text"] or "no date")
        status = r["status"] + (f" ({r['days_overdue']} days)" if r["status"] == "overdue" else
                                f" (in {r['days_until']} days)" if r["status"] == "future" else "")
        body.append([r["number"] or "-", r["action"], r["owner"], due, status,
                     (r["evidence"] or {}).get("label") or (r["why"] if r["status"] == "done" else "-")])
    return {"columns": cols, "rows": body}

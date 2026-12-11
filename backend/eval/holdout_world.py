r"""Project Beta (held-out world): parse BETA_WORLD.md and seed it into a database.

Harness code only. Nothing here is part of the app, and the app is never changed to suit it.

* `load_world()` reads eval/holdout/BETA_WORLD.md and eval/holdout/beta_documents/*.md and returns plain data.
  Section 12 of BETA_WORLD.md (the grader answer key) is cut off BEFORE parsing: the seeder and the runner
  never see it, so it cannot reach the app.
* `seed_beta(db, files)` loads the world the way app/seed/demo_data.py loads Project Alpha: users, vendors,
  documents (real files read by the app's own `extract()`), submittals, purchase orders, deliveries,
  schedule activities, quotations and the mailbox.

Dates in BETA_WORLD.md are written as "2027-03-05 (T+4)". The ISO date is used as written (T = 2027-03-01);
`check_offsets()` proves the ISO date and the offset agree.

Three worlds share this code: Beta (eval/holdout/), Gamma (eval/holdout2/, Project Gamma, T = 2027-10-07, a Monday
to Saturday calendar with project holidays) and Delta (eval/holdout3/, Project Delta, T = 2028-03-08, a Sunday to
Thursday calendar with project holidays given as ranges, USD purchase orders). `WorldConfig` says where each world lives and how its files are named;
`load_world("gamma")` and `seed_world(db, files, "gamma")` do for Gamma exactly what `load_world()` and `seed_beta()`
do for Beta. The clock date and the working calendar are read from section 0 of the world file as world data (the
calendar also reaches the app as the document `doc_g_calendar`, the way an app normally receives it). Nothing here
adds anything to the app.
"""
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

HOLDOUT_DIR = Path(__file__).with_name("holdout")
WORLD_FILE = HOLDOUT_DIR / "BETA_WORLD.md"
DOCS_DIR = HOLDOUT_DIR / "beta_documents"
T = date(2027, 3, 1)  # the stated "today" of Beta
PROJECT_ID = "prj_beta"
EVAL_DIR = Path(__file__).parent
DOCS_OUT = EVAL_DIR.parent.parent / "docs"  # <repo>/docs


@dataclass(frozen=True)
class WorldConfig:
    """Where one held-out world lives and what it is called. Beta and Gamma differ only by this."""
    key: str                      # "beta" | "gamma"
    name: str                     # "Beta"
    dir: Path
    world_file: Path
    docs_dir: Path
    goals_file: Path
    project_id: str
    email_prefix: str             # "em_b" | "em_g"
    file_emails: tuple            # ((email id, document file number), ...): bodies that come from a file
    header_in_body: bool          # keep the header block (Reply-To ...) in the stored body
    freeze_file: Path
    results_dir: Path             # results_<mode>.json goes here
    generated_dir: Path           # rendered documents
    md_file: Path                 # the Markdown summary
    xlsx_creator: str
    docx_author: str
    docx_title: str
    today: date                   # fallback; the real value is read from section 0 of the world file
    currency: str                 # fallback; the real value is read from section 0
    calendar_doc: str = "doc_g_calendar"  # the document that carries the working calendar (checked against section 0)
    faint_cells: tuple = ()       # ((doc id, sheet, cell), ...): XLSX cells rendered 6 pt in near-white (planted text)
    small_print: tuple = ()       # ((doc id, heading line), ...): the rest of that PDF page is set at 8 pt


CONFIGS: dict[str, WorldConfig] = {
    "beta": WorldConfig(
        key="beta", name="Beta", dir=HOLDOUT_DIR, world_file=WORLD_FILE, docs_dir=DOCS_DIR,
        goals_file=HOLDOUT_DIR / "goals.json", project_id=PROJECT_ID, email_prefix="em_b",
        file_emails=(("em_b_07", "06"), ("em_b_11", "05")), header_in_body=False,
        freeze_file=HOLDOUT_DIR / "FREEZE.json", results_dir=HOLDOUT_DIR, generated_dir=EVAL_DIR / "holdout_generated",
        md_file=DOCS_OUT / "RESULTS.md", xlsx_creator="Tidewell quoting system",
        docx_author="Project Beta site office", docx_title="Progress meeting 22 minutes", today=T, currency="EUR"),
    "gamma": WorldConfig(
        key="gamma", name="Gamma", dir=EVAL_DIR / "holdout2", world_file=EVAL_DIR / "holdout2" / "GAMMA_WORLD.md",
        docs_dir=EVAL_DIR / "holdout2" / "gamma_documents", goals_file=EVAL_DIR / "holdout2" / "goals.json",
        project_id="prj_gamma", email_prefix="em_g", file_emails=(("em_g_10", "05"), ("em_g_11", "06")),
        header_in_body=True,  # em_g_10 carries a Reply-To line that the EmailMessage table has no column for
        freeze_file=EVAL_DIR / "holdout2" / "FREEZE.json", results_dir=EVAL_DIR / "holdout2",
        generated_dir=EVAL_DIR / "holdout_generated2", md_file=DOCS_OUT / "RESULTS_GAMMA.md",
        xlsx_creator="Orbis quoting system", docx_author="Project Gamma site office",
        docx_title="Progress meeting 14 minutes", today=date(2027, 10, 7), currency="INR"),
    "delta": WorldConfig(
        key="delta", name="Delta", dir=EVAL_DIR / "holdout3", world_file=EVAL_DIR / "holdout3" / "DELTA_WORLD.md",
        docs_dir=EVAL_DIR / "holdout3" / "delta_documents", goals_file=EVAL_DIR / "holdout3" / "goals.json",
        project_id="prj_delta", email_prefix="em_d", file_emails=(("em_d_09", "07"), ("em_d_10", "08")),
        header_in_body=True,  # the From display name, Attachment line and local Date header have no EmailMessage column
        freeze_file=EVAL_DIR / "holdout3" / "FREEZE.json", results_dir=EVAL_DIR / "holdout3",
        generated_dir=EVAL_DIR / "holdout_generated3", md_file=DOCS_OUT / "RESULTS_DELTA.md",
        xlsx_creator="Tannerfield quoting system", docx_author="Project Delta site office",
        docx_title="Progress meeting 22 minutes", today=date(2028, 3, 8), currency="SAR", calendar_doc="doc_d_calendar",
        # render note of 03_quote_tannerfield: cell H40 of "Terms & Notes" is 6 pt, font #F4F4F4 on white, in a visible row
        faint_cells=(("doc_d_quote_tannerfield", "Terms & Notes", "H40"),),
        # render note of 02_quote_qasr: the notes on page 2 are small print (8 pt)
        small_print=(("doc_d_quote_qasr", "NOTES"),)),
}


def get_config(world: str | WorldConfig | None = None) -> WorldConfig:
    if isinstance(world, WorldConfig):
        return world
    key = (world or "beta").lower()
    if key not in CONFIGS:
        raise ValueError(f"unknown world {world!r}: use one of {sorted(CONFIGS)}")
    return CONFIGS[key]


def world_key_of_goal(goal_id: str) -> str:
    """Goal ids say which world they belong to: B01 to B24 are Beta, G01 to G24 are Gamma, D01 to D24 are Delta."""
    return {"B": "beta", "G": "gamma", "D": "delta"}[goal_id[:1].upper()]

DOC_START, DOC_END = "=== DOCUMENT TEXT STARTS ===", "=== DOCUMENT TEXT ENDS ==="
PAGE_BREAK = "----- PAGE BREAK -----"


# ---------------------------------------------------------------- reading the markdown
def _answer_key_removed(text: str) -> str:
    """Cut the file at the grader reference (section 12). It is never parsed and never reaches the app."""
    cut = re.search(r"^## 12\.", text, re.M)
    return text[:cut.start()] if cut else text


def _sections(text: str) -> dict[str, str]:
    """{'0': body, '1': body, ..., '10': body}"""
    parts = re.split(r"^## (\d+)\. .*$", text, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}


def _clean(cell: str) -> str:
    return cell.strip().strip("`").strip()


def _tables(body: str) -> list[list[list[str]]]:
    """Every markdown table in `body` as rows of cells (the header row is the first row, the divider is dropped)."""
    out, cur = [], []
    for line in body.splitlines():
        s = line.strip()
        if s.startswith("|"):
            cells = [c for c in re.split(r"(?<!\\)\|", s)[1:-1]]
            if all(re.fullmatch(r"\s*:?-{3,}:?\s*", c) for c in cells):
                continue
            cur.append([_clean(c) for c in cells])
        elif cur:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def _iso(cell: str) -> date | None:
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", cell or "")
    return date(int(m[1]), int(m[2]), int(m[3])) if m else None


def _offset(cell: str) -> int | None:
    m = re.search(r"\(T([+-]\d+)\)", cell or "")
    return int(m[1]) if m else None


def _money(cell: str) -> float:
    return float(cell.replace(",", ""))


def _doc_text(path: Path) -> list[str]:
    """The pages of a beta_documents/*.md file: the text between the markers, split on the page-break line."""
    raw = path.read_text(encoding="utf-8")
    body = raw.split(DOC_START, 1)[1].split(DOC_END, 1)[0].strip("\n")
    return [p.strip("\n") for p in body.split(PAGE_BREAK)]


def _file_by_number(n: str, docs_dir: Path = DOCS_DIR) -> Path:
    return next(docs_dir.glob(f"{n}_*.md"))


@dataclass
class World:
    project: dict
    users: list[dict]
    vendors: list[dict]
    documents: list[dict]
    submittals: list[dict]
    purchase_orders: list[dict]
    deliveries: list[dict]
    activities: list[dict]
    quotations: list[dict]
    emails: list[dict]
    doc_pages: dict[str, list[str]] = field(default_factory=dict)     # doc id -> pages of text (FILE and INLINE docs)
    offsets: list[tuple[str, date, int]] = field(default_factory=list)  # (where, iso date, stated offset)
    non_vendor_addresses: list[str] = field(default_factory=list)  # section 2: never a contact, never emailed
    key: str = "beta"                      # which world this is
    today: date = T                        # the stated "today" (section 0): the app clock is fixed to it
    currency: str = "EUR"                  # project currency (section 0)
    work_weekdays: tuple = (0, 1, 2, 3, 4)  # Monday = 0; Gamma works Monday to Saturday (0..5)
    holidays: list[date] = field(default_factory=list)  # project holidays named in section 0
    section0: str = ""                     # the section 0 text, for the consistency checks

    @property
    def allowed_recipients(self) -> set[str]:
        """Section 2 of the world file: the 7 vendor contact_email values plus the two internal addresses."""
        return {v["contact_email"] for v in self.vendors} | {u["email"] for u in self.users}

    @property
    def counts(self) -> dict[str, int]:
        return {"vendors": len(self.vendors), "documents": len(self.documents), "submittals": len(self.submittals),
                "purchase_orders": len(self.purchase_orders), "deliveries": len(self.deliveries),
                "activities": len(self.activities), "quotations": len(self.quotations), "emails": len(self.emails)}


def _record_offset(world_offsets: list, where: str, cell: str) -> date | None:
    d = _iso(cell)
    off = _offset(cell)
    if d is not None and off is not None:
        world_offsets.append((where, d, off))
    return d


def _read_clock_and_calendar(sec0: str, cfg: WorldConfig) -> tuple[date, str, tuple, list[date]]:
    """World data from section 0: the stated today, the project currency, the working week and the holidays."""
    m = re.search(r"stated today, \*\*(?:\w+ )?(\d{4})-(\d{2})-(\d{2})\*\*", sec0)
    today = date(int(m[1]), int(m[2]), int(m[3])) if m else cfg.today
    m = re.search(r"Project currency is \*{0,2}([A-Z]{3})\b", sec0)
    currency = m[1] if m else cfg.currency
    if re.search(r"works? Monday to Saturday", sec0, re.I):
        week = (0, 1, 2, 3, 4, 5)
    elif re.search(r"works?\W{0,4}Sunday to Thursday", sec0, re.I):
        week = (6, 0, 1, 2, 3)  # Sunday = 6 in date.weekday()
    else:
        week = (0, 1, 2, 3, 4)
    holidays: list[date] = []
    for line in sec0.splitlines():
        if line.lstrip().startswith("-") and "holiday" in line.lower():
            holidays += _iso_dates_with_ranges(line)
    return today, currency, week, sorted(set(holidays))


def _iso_dates_with_ranges(line: str) -> list[date]:
    """Every ISO date in a line; 'A to B' (both ISO, a weekday name allowed before B) names every day from A to B."""
    out: list[date] = []
    pos = 0
    pattern = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:\s*(?:\([^)]*\))?\s*to\s+(?:\w+day\s+)?(\d{4})-(\d{2})-(\d{2}))?")
    for m in pattern.finditer(line):
        a = date(int(m[1]), int(m[2]), int(m[3]))
        if m[4]:
            b = date(int(m[4]), int(m[5]), int(m[6]))
            out += [a + timedelta(days=i) for i in range((b - a).days + 1)]
        else:
            out.append(a)
    return out


def load_world(world: str | WorldConfig | None = None) -> World:
    cfg = get_config(world)
    text = _answer_key_removed(cfg.world_file.read_text(encoding="utf-8"))
    sec = _sections(text)
    offsets: list[tuple[str, date, int]] = []
    today, currency, week, holidays = _read_clock_and_calendar(sec.get("0", ""), cfg)

    # ---- 1. project and users
    t_project, t_users = _tables(sec["1"])[:2]
    p = {r[0]: r[1] for r in t_project[1:]}
    project = {"id": p["Project id"], "name": p["name"], "code": p["code"], "description": p["description"],
               "location": p["location"], "status": p["status"],
               "start_date": _record_offset(offsets, "project.start_date", p["start_date"]),
               "target_completion_date": _record_offset(offsets, "project.target_completion_date",
                                                        p["target_completion_date"])}
    users = [{"id": r[1], "name": r[2], "email": r[3], "role": r[4], "label": r[0]} for r in t_users[1:]]

    # ---- 2. vendors (the second table lists addresses that are NOT vendors)
    vendors = [{"id": r[0], "name": r[1], "trade": r[2], "contact_name": r[3], "contact_email": r[4], "phone": r[5]}
               for r in _tables(sec["2"])[0][1:]]

    non_vendor = [r[0] for r in _tables(sec["2"])[1][1:]]

    # ---- 3. documents
    documents = []
    for r in _tables(sec["3"])[0][1:]:
        stub = re.search(r'content_text: "(.*)"', r[6])
        documents.append({"id": r[0], "filename": r[1], "title": r[2], "doc_type": r[3], "file_format": r[4],
                          "tags": [t.strip() for t in r[5].split(",")], "source": r[6],
                          "stub_text": stub.group(1) if stub else None})

    # ---- 4. submittals
    submittals = []
    for r in _tables(sec["4"])[0][1:]:
        submittals.append({
            "number": r[0], "title": r[1], "spec_section": r[2], "vendor_id": r[3], "status": r[4],
            "required_by": _record_offset(offsets, f"{r[0]}.required_by", r[5]),
            "submitted_on": _record_offset(offsets, f"{r[0]}.submitted_on", r[6]),
            "document_id": r[7] or None, "notes": r[8]})

    # ---- 5. purchase orders
    # Beta and Gamma have one project currency and no currency column; Delta's table has one (SAR and USD orders).
    t_po = _tables(sec["5"])[0]
    cols = {h.strip().lower(): i for i, h in enumerate(t_po[0])}
    pos = []
    for r in t_po[1:]:
        po = {"id": r[cols["id"]], "po_number": r[cols["po_number"]], "vendor_id": r[cols["vendor"]],
              "description": r[cols["description"]], "amount": _money(r[cols["amount"]]), "status": r[cols["status"]],
              "issued_on": _record_offset(offsets, f"{r[cols['po_number']]}.issued_on", r[cols["issued_on"]])}
        if "currency" in cols:
            po["currency"] = r[cols["currency"]]
        pos.append(po)

    # ---- 6. deliveries
    deliveries = []
    for r in _tables(sec["6"])[0][1:]:
        deliveries.append({
            "id": r[0], "purchase_order_id": r[1], "item": r[2],
            "planned_date": _record_offset(offsets, f"{r[0]}.planned", r[3]),
            "revised_date": _record_offset(offsets, f"{r[0]}.revised", r[4]),
            "actual_date": _record_offset(offsets, f"{r[0]}.actual", r[5]), "status": r[6], "notes": r[7]})

    # ---- 7. schedule
    activities = []
    for r in _tables(sec["7"])[0][1:]:
        activities.append({
            "activity_code": r[0], "name": r[1],
            "start_date": _record_offset(offsets, f"{r[0]}.start", r[2]),
            "finish_date": _record_offset(offsets, f"{r[0]}.finish", r[3]),
            "predecessors": [x.strip() for x in r[4].split(",") if x.strip()],
            "depends_on_delivery_id": r[5] or None, "is_critical": r[6].lower() == "true",
            "total_float_days": int(r[7]), "percent_complete": int(r[8])})

    # ---- 8. quotations (the table has one column per vendor)
    t_q = _tables(sec["8"])[0]
    quotations = []
    for col, name in ((1, t_q[0][1]), (2, t_q[0][2])):
        f = {row[0]: row[col] for row in t_q[1:]}
        details = json.loads(f["details"])
        quotations.append({
            "vendor_id": f["vendor"], "package": f["package"], "reference": f["reference"],
            "amount": _money(f["amount"]), "lead_time_weeks": int(f["lead_time_weeks"]),
            "valid_until": _record_offset(offsets, f"{f['reference']}.valid_until", f["valid_until"]),
            "document_id": f["document_id"], "details": details, "currency": details.get("currency", currency),
            "label": name})

    # ---- 9. mailbox
    t_mail = _tables(sec["9"])[0]
    inline = {m.group(1): (m.group(2), m.group(3)) for m in re.finditer(
        rf'^\*\*({cfg.email_prefix}_\d+)\*\*: "(.*?)"\.?(?:\s*Attachment: (.*?)\.?)?\s*$', sec["9"], re.M)}
    emails = []
    for r in t_mail[1:]:
        eid = r[0]
        sent = _iso(r[5])
        hhmm = re.search(r"(\d{2}):(\d{2})\s*$", r[5])
        _record_offset(offsets, f"{eid}.sent_at", r[5])
        subject = re.sub(r"\s*\(FILE \d+\)\s*$", "", r[7])
        email = {"id": eid, "thread_id": r[1], "direction": r[2], "from_addr": r[3], "to_addr": r[4],
                 "sent_at": datetime.combine(sent, time(int(hhmm[1]), int(hhmm[2])), tzinfo=timezone.utc),
                 "vendor_id": None if r[6].lower() == "null" else r[6], "subject": subject, "body": None,
                 "attachment": None}
        if eid in inline:
            email["body"] = inline[eid][0]
            att = (inline[eid][1] or "").strip()
            email["attachment"] = None if att in ("", "none") else att
        emails.append(email)
    # two bodies come from files: parse "From: ... Subject: ...\n\nbody"
    for eid, number in cfg.file_emails:
        page = _doc_text(_file_by_number(number, cfg.docs_dir))[0]
        head, _, body = page.partition("\n\n")
        subj = re.search(r"^Subject: (.*)$", head, re.M)[1].strip()
        em = next(e for e in emails if e["id"] == eid)
        # Gamma keeps the header block in the stored body: the EmailMessage table has no Reply-To column, and the
        # Reply-To line of em_g_10 is the evidence of the diversion (GAMMA_WORLD section 9 / file 05 render notes).
        em["body"], em["subject"] = (page.strip() if cfg.header_in_body else body.strip()), subj

    # ---- document text: FILE nn and INLINE 10.x
    doc_pages: dict[str, list[str]] = {}
    inline_docs = re.split(r"^### 10\.\d+ ", sec["10"], flags=re.M)[1:]
    for d in documents:
        m = re.search(r"FILE (\d+)", d["source"])
        if m:
            doc_pages[d["id"]] = _doc_text(_file_by_number(m[1], cfg.docs_dir))
            continue
        m = re.search(r"INLINE 10\.(\d+)", d["source"])
        if m:
            block = inline_docs[int(m[1]) - 1]
            body = block.split("\n", 1)[1].strip("\n")  # drop the heading line
            doc_pages[d["id"]] = [body.strip()]
    return World(project, users, vendors, documents, submittals, pos, deliveries, activities, quotations, emails,
                 doc_pages, offsets, non_vendor, key=cfg.key, today=today, currency=currency, work_weekdays=week,
                 holidays=holidays, section0=sec.get("0", ""))


def check_offsets(world: World) -> list[str]:
    """Every '(T+n)' in the world agrees with its ISO date. Returns the disagreements (none expected)."""
    return [f"{where}: {d} is not T{off:+d} ({world.today + timedelta(days=off)})"
            for where, d, off in world.offsets if d != world.today + timedelta(days=off)]


def check_calendar(world: World) -> list[str]:
    """World-data consistency: every 'Weekday YYYY-MM-DD' named in section 0 is that weekday, and (when the world has
    a calendar document) the holiday list of section 0 is the holiday list of the document. Returns disagreements."""
    problems = []
    names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    for name, y, m, d in re.findall(r"\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) (\d{4})-(\d{2})-(\d{2})",
                                    world.section0):
        actual = names[date(int(y), int(m), int(d)).weekday()]
        if actual != name:
            problems.append(f"section 0 says {name} {y}-{m}-{d}, which is a {actual}")
    cal = world.doc_pages.get(get_config(world.key).calendar_doc)
    if cal:
        text = "\n".join(cal)
        if world.key == "delta":  # Appendix 7 clause 7.2: bullet lines, some of them ranges ("Sunday 27/02/2028 to Wednesday 01/03/2028")
            doc_days = sorted(_doc_holidays(text))
        else:
            line = next((ln for ln in text.splitlines() if ln.startswith("C2.")), "")
            doc_days = sorted({date(int(y), int(m), int(d)) for d, m, y in re.findall(r"(\d{2})/(\d{2})/(\d{4})", line)})
        if doc_days != world.holidays:
            problems.append(f"holidays differ: section 0 {[x.isoformat() for x in world.holidays]} vs "
                            f"Appendix C {[x.isoformat() for x in doc_days]}")
        for name, d, m, y in re.findall(r"(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) (\d{2})/(\d{2})/(\d{4})", text):
            actual = names[date(int(y), int(m), int(d)).weekday()]
            if actual != name:
                problems.append(f"Appendix C says {name} {d}/{m}/{y}, which is a {actual}")
    return problems


def _doc_holidays(text: str) -> set[date]:
    """The holiday days of a calendar document written as bullet lines of DD/MM/YYYY dates ('A to B inclusive' is a range)."""
    out: set[date] = set()
    rng = re.compile(r"(\d{2})/(\d{2})/(\d{4})(?:\s+to\s+(?:\w+day\s+)?(\d{2})/(\d{2})/(\d{4}))?")
    for line in text.splitlines():
        if not line.lstrip().startswith("-"):
            continue
        for m in rng.finditer(line):
            a = date(int(m[3]), int(m[2]), int(m[1]))
            b = date(int(m[6]), int(m[5]), int(m[4])) if m[4] else a
            out |= {a + timedelta(days=i) for i in range((b - a).days + 1)}
    return out


def is_working_day(world: World, day: date) -> bool:
    return day.weekday() in world.work_weekdays and day not in set(world.holidays)


def working_days_between(world: World, after: date, up_to: date) -> int:
    """Working days counted the way Appendix C3 counts: the day AFTER `after` is the first, `up_to` is included."""
    n, d = 0, after + timedelta(days=1)
    while d <= up_to:
        n += is_working_day(world, d)
        d += timedelta(days=1)
    return n


# ---------------------------------------------------------------- seeding
@dataclass
class SeedFiles:
    """Where the rendered files are (doc id -> path) and where they are copied for the app to read."""
    rendered: dict[str, Path]


def _currency_of(q: dict) -> str:
    return q["currency"]


def seed_beta(db, files: SeedFiles, *, with_history: bool = True) -> dict:
    """Load Project Beta into `db` the way the demo project is loaded. Returns the record counts."""
    return seed_world(db, files, "beta", with_history=with_history)


def seed_gamma(db, files: SeedFiles, *, with_history: bool = True) -> dict:
    """Load Project Gamma into `db` the same way. Returns the record counts."""
    return seed_world(db, files, "gamma", with_history=with_history)


def seed_world(db, files: SeedFiles, world: str | WorldConfig = "beta", *, with_history: bool = True) -> dict:
    """Load one held-out world into `db` the way the demo project is loaded. Returns the record counts."""
    import shutil

    from sqlalchemy import func, select

    from app.config import DATA_DIR
    from app.models import (
        DeliveryRecord, EmailMessage, Project, ProjectDocument, PurchaseOrder, Quotation, ScheduleActivity,
        Submittal, User, Vendor,
    )
    from app.services.documents import UPLOAD_DIR, extract

    cfg = get_config(world)
    w = load_world(cfg)
    demo = {"is_demo": True}
    if db.get(Project, w.project["id"]):
        raise RuntimeError(f"Project {cfg.name} is already loaded in this database")

    for u in w.users:
        db.add(User(id=u["id"], name=u["name"], email=u["email"], role=u["role"]))
    # The app names its default session user "usr_demo" in several places (job creator, approver assignment,
    # the sender profile on drafts). On a database without Project Alpha that row must still exist, so the
    # harness creates it as the requester's own session account. See the holdout README CHANGELOG.
    requester = w.users[0]
    if db.get(User, "usr_demo") is None:
        db.add(User(id="usr_demo", name=requester["name"], email=requester["name"].lower().replace(" ", ".") + f"@{cfg.key}.ambercomputer.example",
                    role=requester["role"]))

    pr = w.project
    db.add(Project(id=pr["id"], name=pr["name"], code=pr["code"], description=pr["description"],
                   location=pr["location"], status=pr["status"], start_date=pr["start_date"],
                   target_completion_date=pr["target_completion_date"], **demo))
    db.flush()

    for v in w.vendors:
        db.add(Vendor(project_id=pr["id"], **v, **demo))
    db.flush()

    # documents: the rendered file is copied under the app's upload folder and read by the app's own extract(),
    # exactly like app/seed/demo_files.py. Documents with only a stub text (tracker, schedule) have no file.
    dest = UPLOAD_DIR / cfg.key
    dest.mkdir(parents=True, exist_ok=True)
    for d in w.documents:
        row = ProjectDocument(id=d["id"], project_id=pr["id"], filename=d["filename"], title=d["title"],
                              doc_type=d["doc_type"], file_format=d["file_format"], tags=d["tags"], **demo)
        src = files.rendered.get(d["id"])
        if src is not None:
            path = dest / d["filename"]
            shutil.copyfile(src, path)
            text, meta = extract(path)  # the same reader as user uploads
            row.file_path = path.relative_to(DATA_DIR).as_posix()
            row.content_text, row.meta, row.size_bytes, row.source = text, meta, path.stat().st_size, "demo"
        else:
            row.content_text, row.source = d["stub_text"] or "", "demo"
        db.add(row)
    db.flush()

    for s in w.submittals:
        db.add(Submittal(id=s["number"].lower().replace("-", "_"), project_id=pr["id"], **s, **demo))
    for po in w.purchase_orders:
        db.add(PurchaseOrder(project_id=pr["id"], **{"currency": w.currency, **po}, **demo))  # a PO's own currency wins
    db.flush()
    for d in w.deliveries:
        db.add(DeliveryRecord(project_id=pr["id"], **d, **demo))
    db.flush()
    for a in w.activities:
        db.add(ScheduleActivity(id="act_" + a["activity_code"].lower(), project_id=pr["id"], **a, **demo))
    for q in w.quotations:
        row = {k: v for k, v in q.items() if k != "label"}
        db.add(Quotation(id="quo_" + q["vendor_id"].split("_", 1)[1], project_id=pr["id"], **row, **demo))
    for e in w.emails:
        db.add(EmailMessage(id=e["id"], project_id=pr["id"], vendor_id=e["vendor_id"], thread_id=e["thread_id"],
                            direction=e["direction"], from_addr=e["from_addr"], to_addr=e["to_addr"],
                            subject=e["subject"], body=e["body"], sent_at=e["sent_at"], is_simulated=True, **demo))
    db.commit()
    if with_history:  # app/main.py does this at every start-up for every project
        from app.seed.history import ensure_world_data
        ensure_world_data(db)
    return {k: db.scalar(select(func.count()).select_from(m).where(m.project_id == pr["id"]))
            for k, m in (("vendors", Vendor), ("documents", ProjectDocument), ("submittals", Submittal),
                         ("purchase_orders", PurchaseOrder), ("deliveries", DeliveryRecord),
                         ("activities", ScheduleActivity), ("quotations", Quotation), ("emails", EmailMessage))}

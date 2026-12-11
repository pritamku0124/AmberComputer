"""Register import: a user's own Excel or CSV register becomes project records, by key, after approval.

    preview_import()   read the file, match every row to this project's records by its natural key (submittal
                       number, PO number, vendor name, delivery item, activity id) and say what would be created
                       or updated. Writes nothing at all, not even the file.
    propose_import()   the same diff as ONE approval request (action type update_record), listing every change
                       with its source file, sheet and row. Writes no project record either.
    apply_approved()   runs after the person approves (see "How approval reaches the records" below).

Never the same thing twice:
  * records are matched by key within ONE project, so a row can only update, never duplicate
  * the diff compares the file with the records as they are NOW, so after an approved import the same file
    produces an empty diff and no approval
  * the same set of changes already waiting for a decision is returned, not asked for again
  * every record write has its own idempotency key (ToolExecution), and the approval flips to "executed" in the
    same transaction, so a second apply does nothing

Every created or updated record keeps where it came from (models/record_source.py): file, sheet and row. A
report cites it with citation_for(): the same evidence shape as the rest of the app (app/citations.py), with the
row's own text as the quote, checked against the stored document.

Sheet text is data only. A cell that looks like an instruction (app/safety.py) is reported and never written to
a record; nothing in a cell triggers an action, changes an approval or decides anything.

How approval reaches the records. The decision itself is the existing one (services/approvals.decide, from the
Approvals page, the Import dialog or MCP). It only marks the request approved. This module watches for that and,
once the decision has been committed, applies the proposed changes in its own transaction: all or nothing, from
the stored proposal (never from the file again). If anything fails nothing is written and the request is marked
failed with the reason. POST /imports/{approval_id}/apply does the same by hand and is safe to repeat.
"""
import csv
import hashlib
import io
import json
import logging
import math
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session

from app.citations import MIN_QUOTE, cite_document, evidence, grounded, normalise, pages
from app.database import SessionLocal
from app.models import (
    ApprovalRequest, Job, JobPlan, JobStep, Project, ProjectDocument, RecordSource, ToolExecution,
)
from app.models.common import utcnow
from app.safety import INJECTION
from app.services.approvals import request_approval
from app.services.documents import MAX_BYTES, DocumentError, _decode, extract, file_format
from app.services.journal import add_event, log_activity, save_checkpoint
from app.services.notify import notify
from app.services.register_specs import (
    RECORDS, LinkSpec, RecordSpec, alnum, current_value, find_exact, find_link, link_key, parse_cell, to_python)

log = logging.getLogger("amber.import")

MAX_ROWS = 5000
HEADER_SEARCH_ROWS = 20
QUOTE_CHARS = 300  # a row's text is quoted up to here, cut at a cell boundary
EVIDENCE_ROWS = 25  # row citations attached to the approval request (the full list stays in proposed_changes)
USER = "usr_demo"
IMPORT_KINDS = ("xlsx", "csv")


class ImportProblem(ValueError):
    """The file cannot be imported at all (wrong type, no key column, unreadable). The message is shown to the user."""


@dataclass
class Sheet:
    name: str
    rows: list[tuple[int, list]]  # (1-based row number in the file, cell values)


@dataclass
class SourceFile:
    """What the importer knows about the file. document_id is None for a preview (nothing was stored)."""
    filename: str
    file_format: str
    path: Path
    content_text: str
    document_id: str | None = None

    @classmethod
    def of(cls, doc: ProjectDocument, path: Path) -> "SourceFile":
        return cls(doc.filename, doc.file_format, path, doc.content_text or "", doc.id)


# ---------------------------------------------------------------- reading the file
def read_sheets(path: Path, fmt: str) -> list[Sheet]:
    if fmt == "csv":
        text = _decode(path.read_bytes())
        first = next((ln for ln in text.splitlines() if ln.strip()), "")
        delim = max(",;\t|", key=lambda d: first.count(d))  # the delimiter the header line uses most (comma wins ties)
        delim = delim if first.count(delim) else ","
        rows = [(i, list(r)) for i, r in enumerate(csv.reader(io.StringIO(text), delimiter=delim), 1)]
        return [Sheet("CSV", rows[:MAX_ROWS + HEADER_SEARCH_ROWS])]
    if fmt == "xlsx":
        import openpyxl

        try:
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)  # data_only: formula RESULTS
        except Exception as e:  # noqa: BLE001
            raise ImportProblem("Could not read this Excel workbook. The file may be damaged.") from e
        sheets = []
        for ws in wb.worksheets:
            if not hasattr(ws, "iter_rows"):  # a chart sheet has no cells to read
                continue
            rows = []
            for i, r in enumerate(ws.iter_rows(values_only=True), 1):
                rows.append((i, list(r)))
                if i >= MAX_ROWS + HEADER_SEARCH_ROWS:
                    break
            sheets.append(Sheet(ws.title, rows))
        wb.close()
        return sheets
    raise ImportProblem("Only Excel (.xlsx) and CSV files can be imported as a register.")


def load_upload(filename: str, data: bytes, folder: Path) -> SourceFile:
    """A preview reads an upload from a scratch folder: same extractor as a real upload, nothing kept."""
    fmt = file_format(filename)
    if fmt not in IMPORT_KINDS:
        raise ImportProblem("Only Excel (.xlsx) and CSV files can be imported as a register.")
    if not data:
        raise DocumentError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise DocumentError(f"File is too large ({len(data) / 1e6:.1f} MB). The limit is {MAX_BYTES // 2**20} MB.")
    path = folder / f"upload.{fmt}"
    path.write_bytes(data)
    text, _ = extract(path)
    return SourceFile(Path(filename).name or f"register.{fmt}", fmt, path, text, None)


def _blank(v: object) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v)) or str(v).strip() == ""


# ---------------------------------------------------------------- where a row is, and what it says
def source_text(filename: str, sheet: str, row: int, is_csv: bool) -> str:
    """The citation text: 'Submittals.xlsx, sheet Log, row 14' (a CSV has no sheet)."""
    return f"{filename}, row {row}" if is_csv else f"{filename}, sheet {sheet}, row {row}"


def row_text(cells: list) -> str:
    """The row exactly as the document reader (services/documents.py) writes it into the extracted text."""
    return " | ".join("" if v is None else str(v) for v in cells)


class _Rows:
    """Row locations and quotes for one file. A quote is kept only when it really is in the stored text."""

    def __init__(self, src: SourceFile):
        self.src = src
        self.is_csv = src.file_format == "csv"
        self._page = normalise(pages(src.content_text).get(1, ""))

    def source(self, sheet: str, row: int) -> str:
        return source_text(self.src.filename, sheet, row, self.is_csv)

    def quote(self, cells: list) -> str | None:
        text = re.sub(r"\s+", " ", row_text(cells)).strip().strip("|").strip()
        if len(text) > QUOTE_CHARS:
            text = text[:QUOTE_CHARS].rsplit(" | ", 1)[0] if " | " in text[:QUOTE_CHARS] else text[:QUOTE_CHARS]
        n = normalise(text)
        return text if len(n) >= MIN_QUOTE and n in self._page else None


# ---------------------------------------------------------------- column mapping
def _map_columns(spec: RecordSpec, names: list[str], key_col: int) -> tuple[dict[str, int], dict[str, int]]:
    """Header names -> (field name -> column, link name -> column). A header weakly named for a field (an
    'Expected Date' for a planned date) is used only when no stronger header claims that field."""
    fmap: dict[str, int] = {}
    lmap: dict[str, int] = {}
    taken = {key_col}
    for col, n in enumerate(names):
        if col in taken or not n:
            continue
        for fs in spec.fields:
            if fs.name not in fmap and n in fs.aliases:
                fmap[fs.name] = col
                taken.add(col)
                break
        else:
            for ln in spec.links:
                if ln.name not in lmap and n in ln.aliases:
                    lmap[ln.name] = col
                    taken.add(col)
                    break
    for fs in spec.fields:  # second pass: weak names for fields nothing else claimed
        if fs.name in fmap:
            continue
        for col, n in enumerate(names):
            if col not in taken and n and n in fs.weak:
                fmap[fs.name] = col
                taken.add(col)
                break
    return fmap, lmap


def _find_header(spec: RecordSpec, sheet: Sheet) -> tuple[int, dict] | None:
    """The first row that has a recognisable key column, and the column mapping it gives."""
    for idx, (row_no, cells) in enumerate(sheet.rows[:HEADER_SEARCH_ROWS]):
        names = [alnum(c) for c in cells]
        key_col = next((names.index(a) for a in spec.key_aliases if a in names), None)
        if key_col is None:
            continue
        fmap, lmap = _map_columns(spec, names, key_col)
        # how well this header row says "this is a <spec> register" (used by record_type=auto)
        score = (1 if names[key_col] in spec.generic_keys else 3) + sum(2 if fs.distinct else 1 for fs in
                                                                         spec.fields if fs.name in fmap) + len(lmap)
        return idx, {"key": key_col, "fields": fmap, "links": lmap, "score": score,
                     "headers": [("" if c is None else str(c)) for c in cells]}
    return None


AUTO_MIN_SCORE = 4  # a header row must say at least this much before the type is detected without being told


def detect_plan(sheets: list[Sheet]) -> list[tuple[RecordSpec, Sheet, tuple[int, dict]]]:
    """record_type=auto: for every sheet, the register type its header row fits best. Sheets that fit none are
    left out. Ordered so vendors come before what names them."""
    plan = []
    for s in sheets:
        best = None
        for spec in RECORDS.values():
            h = _find_header(spec, s)
            if h and h[1]["score"] >= AUTO_MIN_SCORE and (best is None or h[1]["score"] > best[2][1]["score"]):
                best = (spec, s, h)
        if best:
            plan.append(best)
    return sorted(plan, key=lambda x: x[0].order)


# ---------------------------------------------------------------- the diff
def _whole(v: object) -> object:
    """A float cell that holds a whole number (101.0) as an int; NaN and infinity are left alone."""
    return int(v) if isinstance(v, float) and math.isfinite(v) and v == int(v) else v


def _norm_key(v: object) -> str:
    return alnum(_whole(v))


def _show(v: object) -> str:
    return re.sub(r"\s+", " ", str(_whole(v))).strip()


@dataclass
class _Acc:
    """What the whole import has found so far (all sheets)."""
    changes: list
    creates: list
    new_rows: list
    unparseable: list
    flagged: list
    not_in_file: list
    sheets: list
    creating: dict  # record type -> {normalised key: how many rows of this import create it}
    create_ids: set = field(default_factory=set)  # (record type, key, extra key) of every create already proposed
    unchanged: int = 0
    rows_read: int = 0
    truncated: bool = False


def _link_state(db: Session, project_id: str, acc: _Acc, link: LinkSpec, name: str) -> str:
    """existing | created | missing | ambiguous: where the record this cell names comes from."""
    n_db = len(find_link(db, project_id, link, name))
    n_new = acc.creating.get(link.target, {}).get(link_key(link, name), 0)
    if n_db + n_new > 1:
        return "ambiguous"
    return "existing" if n_db else "created" if n_new else "missing"


def _diff_sheet(db: Session, project_id: str, rows: _Rows, spec: RecordSpec, sheet: Sheet,
                header: tuple[int, dict], acc: _Acc) -> dict:
    header_idx, cols = header
    records: dict[str, list] = {}
    for r in db.scalars(select(spec.model).where(spec.model.project_id == project_id)):  # THIS project only
        records.setdefault(_norm_key(getattr(r, spec.key_attr)), []).append(r)

    unchanged, seen_in_file = 0, set()
    data_rows = [(n, c) for n, c in sheet.rows[header_idx + 1:] if any(not _blank(v) for v in c)]
    if len(data_rows) > MAX_ROWS:
        acc.truncated = True
    data_rows = data_rows[:MAX_ROWS]
    extra_col = cols["links"].get(spec.key_extra) if spec.key_extra else None

    def row_ident(cells: list) -> tuple[str, str]:
        k = cells[cols["key"]] if cols["key"] < len(cells) else None
        e = cells[extra_col] if extra_col is not None and extra_col < len(cells) else None
        return ("" if _blank(k) else _norm_key(k)), ("" if _blank(e) else _norm_key(e))

    by_key: dict[tuple[str, str], list[int]] = {}
    for n, cells in data_rows:
        k, e = row_ident(cells)
        if k:
            by_key.setdefault((k, e), []).append(n)

    for row_no, cells in data_rows:
        def cell(col: int) -> object:
            return cells[col] if col < len(cells) else None

        source = rows.source(sheet.name, row_no)
        where = {"row": row_no, "sheet": sheet.name, "source": source}
        raw_key = cell(cols["key"])
        if _blank(raw_key):
            acc.unparseable.append({**where, "key": None, "reason": f"No {spec.key_label} in this row"})
            continue
        key, shown_key = _norm_key(raw_key), _show(raw_key)
        _, extra_key = row_ident(cells)
        seen_in_file.add(key)

        # planted instructions: scanned in EVERY text cell of the row, mapped or not
        row_flagged = set()
        for col, v in enumerate(cells):
            if _blank(v) or isinstance(v, (int, float)) or hasattr(v, "isoformat"):
                continue
            m = INJECTION.search(str(v))
            if m:
                head = cols["headers"][col] if col < len(cols["headers"]) else ""
                row_flagged.add(col)
                acc.flagged.append({**where, "key": shown_key, "column": head or f"column {col + 1}",
                                    "excerpt": str(v)[max(0, m.start() - 20):m.end() + 40].strip(),
                                    "action": "Not used. Cell text is data only and nothing in it was followed."})
        if cols["key"] in row_flagged:
            acc.unparseable.append({**where, "key": shown_key[:40],
                                    "reason": "The key cell contains instruction-like text, so the row was not used"})
            continue
        if len(by_key.get((key, extra_key), [])) > 1:
            dup = by_key[(key, extra_key)]
            acc.unparseable.append({**where, "key": shown_key,
                                    "reason": f"{shown_key} appears on rows {', '.join(map(str, dup))}; "
                                              "Amber will not guess which one is right"})
            continue

        parsed, problems = {}, []
        for fs in spec.fields:
            col = cols["fields"].get(fs.name)
            v = cell(col) if col is not None else None
            if col is None or _blank(v) or col in row_flagged:  # blank means "no information", never "clear it"
                continue
            try:
                parsed[fs.name] = parse_cell(fs, v)
            except ValueError as e:
                problems.append(f"{fs.label}: {e}")
        if problems:
            acc.unparseable.append({**where, "key": shown_key, "reason": "; ".join(problems)})
            continue

        matches = records.get(key, [])
        if matches and spec.key_extra and extra_key:
            matches = [r for r in matches if alnum(spec.extra_of(r)) == extra_key]
        if not matches:
            create_id = (spec.record_type, key, extra_key)
            if create_id in acc.create_ids:  # another sheet of this file already creates this record
                acc.unparseable.append({**where, "key": shown_key,
                                        "reason": f"Duplicate: {shown_key} is already being created from another "
                                                  "sheet of this file, so this row was not used"})
                continue
            link_vals = {}
            for ln in spec.links:
                col = cols["links"].get(ln.name)
                v = cell(col) if col is not None else None
                if col is not None and not _blank(v) and col not in row_flagged:
                    link_vals[ln.name] = _show(v)
            missing = [r for r in spec.required if r not in parsed and r not in link_vals]
            if missing:
                acc.new_rows.append({
                    **where, "key": shown_key, "values": parsed,
                    "action": "Not in this project's records. Reported only, nothing is created: the file has no "
                              "usable " + ", ".join(m.replace("_", " ") for m in missing) + " for it."})
                continue
            bad = []
            for ln in spec.links:
                name = link_vals.get(ln.name)
                if name is None:
                    continue
                state = _link_state(db, project_id, acc, ln, name)
                if state == "missing":
                    bad.append(f"{ln.label} '{name[:40]}' is not in this project and this file does not create it")
                elif state == "ambiguous":
                    bad.append(f"{ln.label} '{name[:40]}' matches more than one record, so Amber will not guess")
            if bad:
                acc.unparseable.append({**where, "key": shown_key, "reason": "; ".join(bad)})
                continue
            acc.creates.append({"record_type": spec.record_type, "ref": shown_key, "fields": {**parsed, **link_vals},
                                **where, "quote": rows.quote(cells)})
            acc.create_ids.add(create_id)
            ck = alnum(shown_key)
            acc.creating.setdefault(spec.record_type, {})[ck] = acc.creating.get(spec.record_type, {}).get(ck, 0) + 1
            continue
        if len(matches) > 1:
            acc.unparseable.append({**where, "key": shown_key,
                                    "reason": f"{shown_key} matches {len(matches)} records in this project"})
            continue
        rec, n_before, quote = matches[0], len(acc.changes), None
        for fs in spec.fields:
            if fs.name in parsed and parsed[fs.name] != current_value(rec, fs):
                quote = quote or rows.quote(cells)
                acc.changes.append({"record_type": spec.record_type, "record_id": rec.id,
                                    "ref": getattr(rec, spec.key_attr), "field": fs.name,
                                    "old": current_value(rec, fs), "new": parsed[fs.name], **where, "quote": quote})
        unchanged += len(acc.changes) == n_before

    acc.unchanged += unchanged
    acc.rows_read += len(data_rows)
    acc.not_in_file.extend(sorted(getattr(r, spec.key_attr) for k, rs in records.items()
                                  if k not in seen_in_file for r in rs))
    return {"sheet": sheet.name, "record_type": spec.record_type, "header_row": sheet.rows[header_idx][0],
            "rows_read": len(data_rows),
            "columns": {"key": cols["headers"][cols["key"]],
                        "mapped": {**{f: cols["headers"][c] for f, c in cols["fields"].items()},
                                   **{lk: cols["headers"][c] for lk, c in cols["links"].items()}},
                        "ignored": [h for i, h in enumerate(cols["headers"]) if h.strip() and i != cols["key"]
                                    and i not in cols["fields"].values() and i not in cols["links"].values()]}}


def compute_diff(db: Session, project_id: str, src: SourceFile, record_type: str) -> dict:
    """The whole import as data. record_type is one of RECORDS or 'auto' (each sheet's type is detected from its
    headers, so one workbook can hold the vendor list, the submittal log, the PO register and so on)."""
    if record_type != "auto" and record_type not in RECORDS:
        raise ImportProblem(f"Importing '{record_type}' is not supported. Use: auto, {', '.join(RECORDS)}.")
    sheets = read_sheets(src.path, src.file_format)
    if record_type == "auto":
        plan = detect_plan(sheets)
        if not plan:
            seen = [str(c) for s in sheets for _, cells in s.rows[:1] for c in cells if not _blank(c)][:12]
            raise ImportProblem("Amber could not tell what kind of register this file is"
                                + (f" (the first row has: {', '.join(seen)})" if seen else "")
                                + ". Head the key column 'Vendor Name', 'Submittal No', 'PO Number', 'Item', or "
                                  "'Activity ID' and add the other columns the register normally has.")
    else:
        spec = RECORDS[record_type]
        found = [(spec, s, h) for s in sheets if (h := _find_header(spec, s))]
        if not found:
            seen = [str(c) for s in sheets for _, cells in s.rows[:1] for c in cells if not _blank(c)][:12]
            raise ImportProblem(f"No column that looks like the {spec.key_label} was found"
                                + (f" (the first row has: {', '.join(seen)})" if seen else "")
                                + f". Head one column '{spec.key_label.title()}', 'Number' or 'No.'.")
        plan = found[:1]

    rows = _Rows(src)
    acc = _Acc([], [], [], [], [], [], [], {})
    for spec, sheet, header in plan:
        acc.sheets.append(_diff_sheet(db, project_id, rows, spec, sheet, header, acc))

    acc.changes.sort(key=lambda c: (c["row"], c["field"]))
    rows_changed = []
    for c in acc.changes:
        if not rows_changed or rows_changed[-1]["record_id"] != c["record_id"]:
            rows_changed.append({"record_id": c["record_id"], "record_type": c["record_type"], "ref": c["ref"],
                                 "row": c["row"], "sheet": c["sheet"], "source": c["source"], "changes": []})
        rows_changed[-1]["changes"].append({"field": c["field"], "old": c["old"], "new": c["new"]})
    types = sorted({s["record_type"] for s in acc.sheets}, key=lambda t: RECORDS[t].order)
    digest = hashlib.sha1(json.dumps([
        project_id, types,
        sorted((c["record_id"], c["field"], c["new"]) for c in acc.changes),
        sorted((c["record_type"], alnum(c["ref"]), json.dumps(c["fields"], sort_keys=True)) for c in acc.creates),
    ]).encode()).hexdigest()[:16]
    first = acc.sheets[0]
    return {
        "project_id": project_id, "document_id": src.document_id, "filename": src.filename,
        "record_type": types[0] if len(types) == 1 else "auto", "record_types": types,
        "sheet": first["sheet"], "header_row": first["header_row"], "columns": first["columns"],
        "sheets": acc.sheets,
        "digest": digest, "changes": acc.changes, "rows_changed": rows_changed, "creates": acc.creates,
        "new_rows": acc.new_rows, "unparseable": acc.unparseable, "flagged": acc.flagged,
        "not_in_file": acc.not_in_file,
        "counts": {"rows_read": acc.rows_read, "rows_with_changes": len(rows_changed),
                   "field_changes": len(acc.changes), "created": len(acc.creates), "unchanged_rows": acc.unchanged,
                   "new_rows": len(acc.new_rows), "unparseable_rows": len(acc.unparseable),
                   "flagged_cells": len(acc.flagged), "records_not_in_file": len(acc.not_in_file)},
        "truncated": acc.truncated,
    }


def preview_import(db: Session, project_id: str, src: SourceFile, record_type: str) -> dict:
    """The diff only. Nothing is written and no approval is created."""
    return {**compute_diff(db, project_id, src, record_type), "status": "preview", "approval": None}


# ---------------------------------------------------------------- the one approval
def _fields_text(fields: dict) -> str:
    return ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in fields.items()) or "no other details"


def _summary_lines(diff: dict) -> list[str]:
    return ([f"Create {c['record_type'].replace('_', ' ')} {c['ref']}: {_fields_text(c['fields'])} ({c['source']})"
             for c in diff["creates"]]
            + [f"{c['ref']}: {c['field'].replace('_', ' ')} {c['old'] or 'empty'} -> {c['new']} ({c['source']})"
               for c in diff["changes"]])


def _is_import(a: ApprovalRequest) -> bool:
    return a.action_type == "update_record" and "import" in (a.proposed_changes or {})


def _pending_with_digest(db: Session, project_id: str, digest: str) -> ApprovalRequest | None:
    for a in db.scalars(select(ApprovalRequest).where(
            ApprovalRequest.project_id == project_id, ApprovalRequest.status == "pending",
            ApprovalRequest.action_type == "update_record")):
        if ((a.proposed_changes or {}).get("import") or {}).get("digest") == digest:
            return a
    return None


def _label(diff: dict) -> str:
    types = diff["record_types"]
    return RECORDS[types[0]].label if len(types) == 1 else "project"


def _title(filename: str, diff: dict) -> str:
    label, parts = _label(diff), []
    if diff["creates"]:
        parts.append(f"create {len(diff['creates'])} new record(s)")
    if diff["rows_changed"]:
        parts.append(f"update {len(diff['rows_changed'])} {label} record(s), {len(diff['changes'])} change(s)")
    return f"Import {filename}: " + ", ".join(parts)


def _row_evidence(doc: ProjectDocument, diff: dict) -> list[dict]:
    """Row citations for the approval: file, sheet and row, plus the row's own words, checked against the document."""
    seen, out = set(), []
    for item in [*diff["creates"], *diff["changes"]]:
        k = (item["sheet"], item["row"])
        if k in seen or not item.get("quote"):
            continue
        seen.add(k)
        out.append(evidence("document", doc.id, f"{item['ref']} ({item['source']})", item["source"], page=1,
                            row=f"{item['sheet']}!{item['row']}", quote=item["quote"], grounded=True))
        if len(out) >= EVIDENCE_ROWS:
            break
    return out


def propose_import(db: Session, project: Project, doc: ProjectDocument, path: Path, record_type: str) -> dict:
    """Diff, then ONE approval request for every new record and every change. Returns the diff plus `status`:
       no_changes | already_pending | proposed. The caller commits."""
    diff = compute_diff(db, project.id, SourceFile.of(doc, path), record_type)
    n, n_new, counts = len(diff["changes"]), len(diff["creates"]), diff["counts"]
    note = (f"{counts['rows_read']} row(s) read, {n_new} new record(s), {counts['rows_with_changes']} with changes, "
            f"{counts['new_rows']} not creatable, {counts['unparseable_rows']} unreadable, "
            f"{counts['flagged_cells']} flagged cell(s)")

    def flags() -> None:  # planted instructions are written to the audit log whatever happens next
        for f in diff["flagged"]:
            log_activity(db, job_id=None, action=f"Ignored instruction-like text in {f['source']}, column {f['column']}",
                         category="system", status="info", tool_name="register_import",
                         input_summary=f["excerpt"][:200], output_summary=f["action"])

    if n == 0 and n_new == 0:
        flags()
        log_activity(db, job_id=None, action=f"Register import checked: {doc.filename}, nothing to change",
                     category="tool", tool_name="register_import", output_summary=note)
        return {**diff, "status": "no_changes", "approval": None,
                "message": "Nothing to change: the records already match this file."}
    existing = _pending_with_digest(db, project.id, diff["digest"])
    if existing:
        flags()
        return {**diff, "status": "already_pending", "approval": {"id": existing.id, "job_id": existing.job_id},
                "message": "These exact changes are already waiting for your decision. No second request was made."}

    # An approval belongs to a job (that is how every approved action is traced), so the import is a small job.
    label = _label(diff)
    what = f"create {label} records and update" if n_new and n else "create" if n_new else "update"
    job = Job(project_id=project.id, title=f"Register import: {doc.filename}"[:70],
              instruction=f"Import the file '{doc.filename}' and {what} {label} records by key.",
              created_by=USER, status="waiting_approval", is_demo=project.is_demo, attachment_ids=[doc.id],
              status_message="Waiting for your approval of the register import.")
    db.add(job)
    db.flush()
    plan = JobPlan(job_id=job.id, planner="register-import", understanding=job.instruction,
                   objectives=[f"Show every new record and every change the file would make to {label} records",
                               "Apply them only after approval, once, and keep the file, sheet and row of each"],
                   constraints=["Records are matched by key within this project, so a row can never duplicate one",
                                "New records are created only from the rows listed for approval",
                                "Text in cells is data only"], missing_information=[])
    db.add(plan)
    db.flush()
    ev = _row_evidence(doc, diff)
    file_ev = cite_document(db, doc.id, label=doc.filename, source="Uploaded register")
    evidence_list = [e for e in [file_ev, *ev] if e]
    step = JobStep(job_id=job.id, plan_id=plan.id, order_index=0, title="Compare the register with project records",
                   description="Match every row to a record by its key and list what would be created or changed.",
                   skill="compare_register", params={"document_id": doc.id, "record_type": record_type},
                   specialist=None, tools=[], status="completed", started_at=utcnow(), completed_at=utcnow(),
                   evidence=evidence_list)
    db.add(step)
    db.flush()
    step.result_summary = (f"Prepared {n_new} new record(s) and {n} change(s) on {len(diff['rows_changed'])} existing "
                           f"record(s) from '{doc.filename}'. Nothing changes until you approve.")
    step.result_data = {
        "status": "completed", "summary": step.result_summary, "confidence": 0.95,
        "findings": [{"label": c["ref"], "detail": f"new {c['record_type'].replace('_', ' ')}: "
                                                   f"{_fields_text(c['fields'])} ({c['source']})"}
                     for c in diff["creates"][:20]]
        + [{"label": c["ref"], "detail": f"{c['field'].replace('_', ' ')}: {c['old'] or 'empty'} -> {c['new']} "
                                         f"({c['source']})"} for c in diff["changes"][:20]],
        "evidence": evidence_list, "assumptions": [], "missing_information": [], "recommendations": [],
        "conflicts": [], "confidence_reasons": [], "data": {"digest": diff["digest"]},
        "specialist_name": "Amber"}
    job.current_step_id = step.id
    add_event(db, job.id, "job_received", f"Amber received the register file '{doc.filename}'.")
    add_event(db, job.id, "plan_created", "Amber compared the file with the project records and prepared a diff.",
              step.id, data={"understanding": job.instruction, "specialists": []})
    log_activity(db, job_id=job.id, step_id=step.id, action_id=doc.id,
                 action=f"Compared register file: {doc.filename}", category="read", tool_name="register_import",
                 input_summary=f"{', '.join(diff['record_types'])} by key", output_summary=note)
    for f in diff["flagged"]:
        log_activity(db, job_id=job.id, step_id=step.id,
                     action=f"Ignored instruction-like text in {f['source']}, column {f['column']}",
                     category="system", status="info", tool_name="register_import",
                     input_summary=f["excerpt"][:200], output_summary=f["action"])

    meta = {"digest": diff["digest"], "document_id": doc.id, "filename": doc.filename,
            "record_type": diff["record_type"], "record_types": diff["record_types"], "sheet": diff["sheet"],
            "sheets": diff["sheets"], "counts": counts, "new_rows": diff["new_rows"],
            "unparseable": diff["unparseable"], "flagged": diff["flagged"], "not_in_file": diff["not_in_file"],
            "rows_changed": diff["rows_changed"]}
    proposal = {
        "action_type": "update_record",
        "title": _title(doc.filename, diff),
        "description": f"Create {n_new} new record(s) and update {len(diff['rows_changed'])} existing record(s) from "
                       f"the uploaded file, matched by key. {counts['new_rows']} row(s) that could not be created "
                       "are reported only.",
        "reason": "You uploaded a register. Amber compared it with this project's records and lists every new "
                  "record and every difference, each with its file, sheet and row. Nothing changes until you approve.",
        "target": f"Register import: {doc.filename}", "is_irreversible": False,
        "idempotency_key": f"{job.id}:update_record:{step.id}",
        "proposed_changes": {"changes": diff["changes"], "creates": diff["creates"],
                             "summary": _summary_lines(diff), "import": meta},
        "evidence": evidence_list,
    }
    approval, _ = request_approval(db, job, step, proposal)
    job.status_message = step.result_summary
    save_checkpoint(db, job, "Waiting for your decision on the register import")
    return {**diff, "status": "proposed", "approval": {"id": approval.id, "job_id": job.id},
            "message": f"One approval request was created with {n_new} new record(s) and {n} change(s). "
                       "Nothing has been changed yet."}


# ---------------------------------------------------------------- applying an approved import
class ApplyError(ValueError):
    """The approved import cannot be applied as proposed. Nothing is written."""


def _once(db: Session, job_id: str, step_id: str | None, key: str, name: str, args: dict, fn) -> dict:
    """Run one write at most once: its idempotency key is a ToolExecution row (same table the tool runner uses)."""
    prior = db.scalar(select(ToolExecution).where(ToolExecution.idempotency_key == key))
    if prior and prior.status == "success":
        return {**prior.output, "duplicate_prevented": True}
    out = fn()
    db.add(ToolExecution(job_id=job_id, step_id=step_id, tool_name=name, idempotency_key=key, is_external=True,
                         is_simulated=False, input=args, output=out, status="success", finished_at=utcnow()))
    db.flush()
    return out


def _short(item: dict) -> str:
    return hashlib.sha1(json.dumps(item, sort_keys=True, default=str).encode()).hexdigest()[:10]


def _remember_source(db: Session, approval: ApprovalRequest, record_type: str, record_id: str, item: dict,
                     action: str) -> None:
    meta = approval.proposed_changes["import"]
    row = db.scalar(select(RecordSource).where(
        RecordSource.project_id == approval.project_id, RecordSource.record_type == record_type,
        RecordSource.record_id == record_id))
    if row is None:
        row = RecordSource(project_id=approval.project_id, record_type=record_type, record_id=record_id)
        db.add(row)
    is_csv = meta["filename"].lower().endswith(".csv")
    row.document_id, row.filename = meta.get("document_id"), meta["filename"]
    row.sheet, row.row = (None if is_csv else item["sheet"]), int(item["row"])
    row.source, row.quote, row.action = item["source"], item.get("quote"), action
    row.approval_id, row.imported_at = approval.id, utcnow()


def _apply_create(db: Session, approval: ApprovalRequest, c: dict) -> dict:
    spec = RECORDS.get(c["record_type"])
    if spec is None:
        raise ApplyError(f"Records of type '{c['record_type']}' cannot be created by an import")
    pid, ref, fields = approval.project_id, c["ref"], c.get("fields") or {}
    extra = fields.get(spec.key_extra, "") if spec.key_extra else ""
    existing = find_exact(db, pid, spec, ref, extra)
    if existing:  # somebody made it since the proposal: never create it twice
        return {"record_type": spec.record_type, "record_id": existing[0].id, "ref": ref, "created": False,
                "source": c["source"]}
    values: dict = {}
    for fs in spec.fields:
        if fs.name in fields and str(fields[fs.name]).strip() != "":
            values[fs.name] = to_python(fs, parse_cell(fs, fields[fs.name]))  # read again, the way the diff did
    for link in spec.links:
        name = fields.get(link.name)
        if name is None or str(name).strip() == "":
            continue
        found = find_link(db, pid, link, name)
        if len(found) != 1:
            raise ApplyError(f"{ref}: {link.label} '{str(name)[:40]}' "
                             + ("is not in this project" if not found else f"matches {len(found)} records"))
        values[link.attr] = found[0].id
    have = {*values, *(ln.name for ln in spec.links if ln.attr in values)}
    missing = [r for r in spec.required if r not in have]
    if missing:
        raise ApplyError(f"Cannot create {spec.label} {ref}: missing " + ", ".join(missing))
    row = spec.model(project_id=pid, is_demo=False, **{spec.key_attr: str(ref).strip()}, **values)
    db.add(row)
    db.flush()
    return {"record_type": spec.record_type, "record_id": row.id, "ref": ref, "created": True, "source": c["source"]}


def _apply_change(db: Session, approval: ApprovalRequest, ch: dict) -> dict:
    spec = RECORDS.get(ch["record_type"])
    fs = next((f for f in spec.fields if f.name == ch["field"]), None) if spec else None
    if spec is None or fs is None:
        raise ApplyError(f"'{ch['field']}' on a {ch['record_type']} record cannot be changed by an import")
    row = db.get(spec.model, ch["record_id"])
    if row is None or row.project_id != approval.project_id:
        raise ApplyError(f"{spec.label} {ch['ref']} is no longer in this project")
    new_text = parse_cell(fs, ch["new"])
    old_text = current_value(row, fs)
    proposed_old = str(ch.get("old") or "")
    base = {"record_type": spec.record_type, "record_id": row.id, "ref": ch["ref"], "field": fs.name,
            "old": old_text, "new": new_text, "source": ch["source"]}
    if old_text != new_text and old_text != proposed_old:  # it changed since the proposal: keep the newer value
        return {**base, "applied": False, "conflict": True, "proposed_old": proposed_old}
    setattr(row, fs.name, to_python(fs, new_text))
    db.flush()
    return {**base, "applied": True}


def _report(approval: ApprovalRequest, results: list[dict]) -> str:
    meta = approval.proposed_changes["import"]
    made = [r for r in results if r.get("created")]
    changed = [r for r in results if r.get("applied")]
    skipped = [r for r in results if r.get("conflict")]
    lines = [f"## Register import: {meta['filename']}", "",
             f"Approved and applied: **{len(made)}** record(s) created, **{len(changed)}** field(s) updated"
             + (f", **{len(skipped)}** left as they are because they changed after the request was made." if skipped
                else "."), ""]
    for r in made[:60]:
        lines.append(f"- Created {r['record_type'].replace('_', ' ')} {r['ref']} ({r['source']})")
    for r in changed[:60]:
        lines.append(f"- {r['ref']}: {r['field'].replace('_', ' ')} {r['old'] or 'empty'} -> {r['new']} ({r['source']})")
    for r in skipped[:20]:
        lines.append(f"- Not changed: {r['ref']} {r['field'].replace('_', ' ')} is now {r['old'] or 'empty'} "
                     f"(the file said {r['new']}; {r['source']})")
    if len(results) > 140:
        lines.append(f"- and {len(results) - 140} more (see the approval for the full list)")
    return "\n".join(lines)


def apply_approved(db: Session, approval: ApprovalRequest) -> dict:
    """Apply an APPROVED import from its stored proposal. Idempotent. The caller commits (or rolls back)."""
    if not _is_import(approval):
        raise ApplyError("This approval is not a register import")
    if approval.status == "executed":
        return applied_summary(db, approval)
    if approval.status != "approved":
        raise ApplyError(f"This import is {approval.status}, not approved, so nothing was changed")
    job = db.get(Job, approval.job_id)
    plan = approval.proposed_changes
    step = JobStep(job_id=job.id, plan_id=job.plans[0].id, order_index=len(job.steps),
                   title="Apply the register import", description="Create and update records after your approval.",
                   skill="apply_register", params={}, specialist=None, tools=[], status="in_progress",
                   started_at=utcnow())
    db.add(step)
    db.flush()
    base, results = approval.idempotency_key, []
    for c in sorted(plan.get("creates") or [], key=lambda c: RECORDS[c["record_type"]].order):  # vendors first
        key = f"{base}:create:{c['record_type']}:{alnum(c['ref'])}:{_short(c)}"
        out = _once(db, job.id, step.id, key, "apply_import_create", c, lambda c=c: _apply_create(db, approval, c))
        if out.get("created"):
            _remember_source(db, approval, out["record_type"], out["record_id"], c, "created")
        results.append(out)
    for ch in plan.get("changes") or []:
        key = f"{base}:change:{ch['record_id']}:{ch['field']}"
        out = _once(db, job.id, step.id, key, "apply_import_change", ch, lambda ch=ch: _apply_change(db, approval, ch))
        if out.get("applied"):
            _remember_source(db, approval, ch["record_type"], ch["record_id"], ch, "updated")
        results.append(out)

    summary = _summary_counts(results)
    step.status, step.completed_at = "completed", utcnow()
    step.result_summary = (f"Created {summary['created']} record(s) and updated {summary['updated']} field(s) from "
                           f"'{plan['import']['filename']}' after your approval.")
    step.result_data = {"status": "completed", "summary": step.result_summary, "confidence": 0.95, "findings": [
        {"label": r["ref"], "detail": f"{'created' if r.get('created') else r.get('field', '').replace('_', ' ')} "
                                      f"({r['source']})"} for r in results[:40] if r.get("created") or r.get("applied")],
        "evidence": [], "assumptions": [], "missing_information": [], "recommendations": [], "conflicts": [],
        "confidence_reasons": [], "data": summary, "specialist_name": "Amber"}
    approval.status, approval.executed_at = "executed", utcnow()
    job.status, job.progress, job.completed_at, job.current_step_id = "completed", 100, utcnow(), None
    job.final_report = _report(approval, results)
    job.status_message = step.result_summary
    add_event(db, job.id, "step_completed", step.result_summary, step.id, {"verification": "passed"})
    add_event(db, job.id, "job_completed", "Job completed. The import report is ready.")
    log_activity(db, job_id=job.id, step_id=step.id, action_id=approval.id, action=step.result_summary,
                 category="tool", tool_name="register_import", approval_status="executed",
                 output_summary=f"{summary['created']} created, {summary['updated']} updated, "
                                f"{summary['conflicts']} left unchanged")
    notify(db, kind="completed", title="Register import applied", body=step.result_summary, job_id=job.id,
           user_id=job.created_by)
    save_checkpoint(db, job, "Nothing left to do", can_resume=False)
    return {**summary, "results": results, "status": "applied"}


def _summary_counts(results: list[dict]) -> dict:
    return {"created": sum(1 for r in results if r.get("created")),
            "updated": sum(1 for r in results if r.get("applied")),
            "conflicts": sum(1 for r in results if r.get("conflict"))}


def applied_summary(db: Session, approval: ApprovalRequest) -> dict:
    """What an already executed import did, read back from its idempotency records."""
    rows = db.scalars(select(ToolExecution).where(ToolExecution.idempotency_key.like(f"{approval.idempotency_key}:%"),
                                                  ToolExecution.status == "success")).all()
    results = [r.output for r in rows]
    return {**_summary_counts(results), "results": results, "status": "already_applied"}


def _fail(approval_id: str, reason: str) -> None:
    with SessionLocal() as db:
        a = db.get(ApprovalRequest, approval_id)
        if a is None or a.status != "approved":
            return
        a.status, a.decision_note = "failed", f"{a.decision_note + ' | ' if a.decision_note else ''}Import not applied: {reason}"[:1000]
        job = db.get(Job, a.job_id)
        job.status, job.status_message = "failed", f"The register import was approved but could not be applied: {reason}"
        job.final_report = f"## Register import failed\n\nNothing was changed. {reason}"
        add_event(db, job.id, "job_failed", job.status_message)
        log_activity(db, job_id=job.id, action_id=a.id, action="Register import could not be applied",
                     category="error", status="failed", tool_name="register_import", error_details=reason,
                     approval_status="failed")
        notify(db, kind="alert", title="A register import failed", body=reason, job_id=job.id, user_id=job.created_by)
        db.commit()


def settle(approval_id: str) -> dict | None:
    """Carry out a decided import, in its own transaction. Approved: apply it, all or nothing. Rejected: record it.
    Never raises: a failure marks the request failed with the reason."""
    try:
        with SessionLocal() as db:
            a = db.get(ApprovalRequest, approval_id)
            if a is None or not _is_import(a):
                return None
            if a.status == "rejected":
                job = db.get(Job, a.job_id)
                if job and not job.final_report:
                    job.final_report = "## Register import rejected\n\nYou rejected this import. No record was changed."
                    job.status_message = "You rejected the register import. Nothing was changed."
                    db.commit()
                return {"status": "rejected", "created": 0, "updated": 0, "conflicts": 0, "results": []}
            if a.status not in ("approved", "executed"):
                return None
            out = apply_approved(db, a)
            db.commit()
            return out
    except Exception as e:  # noqa: BLE001  nothing was committed: say why, keep the decision
        log.exception("Register import %s could not be applied", approval_id)
        try:
            _fail(approval_id, str(e) if isinstance(e, (ApplyError, ValueError)) else f"{type(e).__name__}: {e}")
        except Exception:  # noqa: BLE001
            log.exception("Could not record the failure of import %s", approval_id)
        return {"status": "failed", "error": str(e)}


# Approval reaches the records: when a decision on an import request is committed, settle() runs.
_DECIDED = "amber_decided_imports"


@event.listens_for(Session, "after_flush")
def _note_decisions(session: Session, _ctx) -> None:
    for obj in list(session.dirty):
        if (isinstance(obj, ApprovalRequest) and obj.status in ("approved", "rejected") and _is_import(obj)
                and inspect(obj).attrs.status.history.has_changes()):
            session.info.setdefault(_DECIDED, set()).add(obj.id)


@event.listens_for(Session, "after_commit")
def _settle_decisions(session: Session) -> None:
    for approval_id in sorted(session.info.pop(_DECIDED, ())):
        settle(approval_id)


@event.listens_for(Session, "after_rollback")
def _forget_decisions(session: Session) -> None:
    session.info.pop(_DECIDED, None)


# ---------------------------------------------------------------- citing a record's source row
def source_for(db: Session, project_id: str, record_type: str, record_id: str) -> RecordSource | None:
    return db.scalar(select(RecordSource).where(
        RecordSource.project_id == project_id, RecordSource.record_type == record_type,
        RecordSource.record_id == record_id))


def sources_by_record(db: Session, project_id: str, record_type: str) -> dict[str, str]:
    """{record id: 'Submittals.xlsx, sheet Log, row 14'} for every imported record of one type."""
    return {s.record_id: s.source for s in db.scalars(select(RecordSource).where(
        RecordSource.project_id == project_id, RecordSource.record_type == record_type))}


def citation_for(db: Session, project_id: str, record_type: str, record_id: str) -> dict | None:
    """Evidence for the sheet row a record came from, in the app's one evidence shape (app/citations.py).
    With the stored document it is a quoted, grounded document citation on page 1 whose `row` is 'Sheet!14';
    if the file or the words are gone, a spreadsheet reference that still names file, sheet and row."""
    s = source_for(db, project_id, record_type, record_id)
    if s is None:
        return None
    row_ref = f"{s.sheet}!{s.row}" if s.sheet else str(s.row)
    doc = db.get(ProjectDocument, s.document_id) if s.document_id else None
    if doc is not None and doc.project_id == project_id and s.quote and grounded(doc.content_text, 1, s.quote):
        return evidence("document", doc.id, s.source, s.source, page=1, row=row_ref, quote=s.quote, grounded=True)
    return evidence("spreadsheet", record_id, s.source, s.source, row=row_ref)


def scratch_dir() -> tempfile.TemporaryDirectory:
    """A throw-away folder for a preview upload (removed as soon as the preview is built)."""
    return tempfile.TemporaryDirectory(prefix="amber-import-")

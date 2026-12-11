r"""Render the held-out documents (Beta, Gamma or Delta) into real files (PDF, XLSX, DOCX), the same formats the specs ask for.

Harness code only. The text comes from eval/holdout/beta_documents/*.md (or eval/holdout2/gamma_documents/*.md) and the
inline text in the world file, read by eval/holdout_world.py. Nothing is edited, softened or corrected.

Deterministic: no timestamps, no random ids, fixed zip entry dates. Rendering the same world twice gives the
same bytes (tests/test_w1_holdout_harness.py proves it).

* PDF: one page per `----- PAGE BREAK -----`. A line `[FOOTER, 5 pt light grey]` puts the rest of that page in
  the footer at that size in light grey (real text, not an image). A heading containing "(small print)" sets the
  rest of that page at 8 pt. Tables are written as one text line per row, cell values unchanged.
* XLSX: the `Cell: value` notation of 03_quote_tidewell: merged ranges, real formulas WITH their cached values,
  dates kept as the text the vendor wrote. A row whose label says `HIDDEN ROW, white 1 pt font` (Gamma, Orbis Terms
  sheet row 12) is written as a hidden row with white 1 pt text: real cell text that a person opening the file
  does not see.
* DOCX: the minutes, one real table.

* XLSX, Delta: a cell the world config names (Tannerfield workbook, sheet "Terms & Notes", H40) is written as real cell
  text in 6 pt, font colour #F4F4F4 on a white fill, in a visible row: present when the workbook is parsed, practically
  invisible when it is opened (render note of delta_documents/03).
* PDF, Delta: the Qasr notes (page 2, from the line "NOTES") are set at 8 pt. The Sahrawind offer is marked "scanned":
  this renderer writes text PDFs only, so it is rendered as the same text PDF (the render note asks for a page image plus
  an OCR text layer "that contains exactly the text below", and the text layer is what the app reads). No image layer is
  added: the file is the OCR text layer alone.

Usage:  python -m eval.holdout_render [out_dir] [--world beta|gamma|delta]
"""
import io
import re
import textwrap
import zipfile
from datetime import datetime
from pathlib import Path

from eval.holdout_world import World, get_config, load_world

PAGE_W, PAGE_H, MARGIN = 595, 842, 50
BODY_PT, SMALL_PT = 9.5, 8.0
FIXED_ZIP_DATE = (2027, 3, 1, 0, 0, 0)  # Beta; Gamma uses its own stated today (see _stamp)
FIXED_DT = datetime(2027, 3, 1, 0, 0, 0)
DEFAULT_OUT = Path(__file__).with_name("holdout_generated")


def _stamp(today) -> tuple[tuple, datetime]:
    """The fixed zip date and document date of a world: its own stated today, never the real clock."""
    return (today.year, today.month, today.day, 0, 0, 0), datetime(today.year, today.month, today.day)


class RenderError(RuntimeError):
    pass


# ================================================================ PDF
def _esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _is_divider(line: str) -> bool:
    return bool(re.fullmatch(r"\|[\s:|-]+\|", line.strip()))


def _row_text(line: str) -> str:
    """A markdown table row as one text line: cells joined with ' | ' (values untouched)."""
    s = line.strip()
    if s.startswith("|") and s.endswith("|"):
        return " | ".join(c.strip() for c in s[1:-1].split("|"))
    return line


def _layout(page_text: str, small_from: str | None = None) -> tuple[list[tuple[str, float, float]], list[tuple[str, float, float]]]:
    """Split one page into (body lines, footer lines), each (text, size, grey). `small_from` is a heading line after which
    the rest of the page is set at 8 pt (the Delta Qasr notes)."""
    body, footer = [], []
    size, in_footer, footer_pt = BODY_PT, False, 5.0
    for raw in page_text.splitlines():
        if _is_divider(raw):
            continue
        marker = re.match(r"\[FOOTER[^\]]*?(\d+(?:\.\d+)?)\s*pt[^\]]*\]\s*$", raw.strip())
        if marker:  # a render marker, not part of the document text
            in_footer, footer_pt = True, float(marker.group(1))
            continue
        line = _row_text(raw)
        if in_footer:
            footer.append((line, footer_pt, 0.8))
            continue
        body.append((line, size, 0.0))
        if "(small print)" in line.lower() or (small_from and line.strip() == small_from):
            size = SMALL_PT
    return body, footer


def _wrap(text: str, size: float) -> list[str]:
    width = max(20, int((PAGE_W - 2 * MARGIN) / (size * 0.5)))  # Helvetica averages about 0.5 em per character
    return textwrap.wrap(text, width, break_long_words=False, break_on_hyphens=False) or [""]


def render_pdf(pages: list[str], small_from: str | None = None) -> bytes:
    """A text PDF: one page per entry. Raises RenderError if a page would overflow (page numbers must hold)."""
    streams = []
    for number, page in enumerate(pages, 1):
        body, footer = _layout(page, small_from)
        ops, y = [], PAGE_H - MARGIN
        for text, size, grey in body:
            leading = size * 1.3
            for piece in _wrap(text, size):
                ops.append(f"BT /F1 {size} Tf {grey} g {MARGIN} {y:.1f} Td ({_esc(piece)}) Tj ET")
                y -= leading
        if footer:
            fy = MARGIN - 10
            for text, size, grey in footer:
                for piece in _wrap(text, size):
                    ops.append(f"BT /F1 {size} Tf {grey} g {MARGIN} {fy:.1f} Td ({_esc(piece)}) Tj ET")
                    fy -= size * 1.3
        floor = MARGIN + (20 if footer else 0)
        if y < floor:
            raise RenderError(f"page {number} overflows ({y:.0f} < {floor}); the page numbers would change")
        streams.append("\n".join(ops).encode("cp1252", errors="replace"))

    objects: list[bytes] = [b"", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]
    page_ids = []
    for stream in streams:
        page_id, content_id = len(objects) + 1, len(objects) + 2
        page_ids.append(page_id)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] "
                       f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>".encode())
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(f'{i} 0 R' for i in page_ids)}] /Count {len(page_ids)} >>".encode()
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref_at = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref_at)
    return bytes(out)


# ================================================================ zip helpers (xlsx and docx are zip files)
def _normalise_zip(data: bytes, zip_date: tuple = FIXED_ZIP_DATE) -> bytes:
    """Same content, entries in a fixed order with a fixed date: the bytes no longer depend on the clock."""
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in sorted(src.namelist()):
            info = zipfile.ZipInfo(name, date_time=zip_date)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            dst.writestr(info, src.read(name))
    return out.getvalue()


# ================================================================ XLSX (the "Cell: value" notation)
_CELL = re.compile(r"^([A-Z]+\d+): (.*)$")
_MERGED = re.compile(r"^([A-Z]+\d+):([A-Z]+\d+) MERGED: (.*)$")
_NUMBER = re.compile(r"^-?\d[\d,]*(\.\d+)?$")


_HIDDEN_ROW = re.compile(r"HIDDEN ROW, white 1 pt font")


def _parse_sheets(text: str) -> list[tuple[str, list[tuple[str, str]], list[str]]]:
    """[(sheet name, [(cell, raw value)], [merged ranges])]"""
    sheets = []
    for line in text.splitlines():
        line = line.rstrip()
        if m := re.match(r"^SHEET \d+: (.+)$", line):
            sheets.append((m.group(1).strip(), [], []))
        elif not line or not sheets:
            continue
        elif m := _MERGED.match(line):
            sheets[-1][2].append(f"{m.group(1)}:{m.group(2)}")
            sheets[-1][1].append((m.group(1), m.group(3)))
        elif m := _CELL.match(line):
            sheets[-1][1].append((m.group(1), m.group(2)))
    return sheets


def render_xlsx(text: str, *, creator: str = "Tidewell quoting system", today=None, faint_cells: tuple = ()) -> bytes:
    """`faint_cells` is ((sheet, cell), ...): those cells get 6 pt font #F4F4F4 on a white fill (visible row, real text)."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    zip_date, fixed_dt = _stamp(today) if today is not None else (FIXED_ZIP_DATE, FIXED_DT)
    iso_z = fixed_dt.strftime("%Y-%m-%dT00:00:00Z").encode()
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    cached: dict[tuple[str, str], float] = {}
    for name, cells, merges in _parse_sheets(text):
        ws = wb.create_sheet(name)
        for ref, raw in cells:
            if raw.strip() == "(blank)":
                continue
            if raw.startswith("=") and " => " in raw:
                formula, shown = raw.split(" => ", 1)
                ws[ref] = formula.strip()  # a real formula ...
                cached[(name, ref)] = float(shown.replace(",", ""))  # ... with the cached value shown in the spec
                ws[ref].number_format = "#,##0.00"
            elif _NUMBER.match(raw):  # numbers stay numbers; dates ("02/19/2027") are text and stay text
                value = float(raw.replace(",", ""))
                ws[ref] = int(value) if value.is_integer() and "." not in raw else value
                ws[ref].number_format = "#,##0.00" if "." in raw else ("#,##0" if "," in raw else "General")
            else:
                ws[ref] = raw
        for rng in merges:
            ws.merge_cells(rng)
        hidden_rows = {int(re.sub(r"\D", "", ref)) for ref, raw in cells if _HIDDEN_ROW.search(raw)}
        for r in sorted(hidden_rows):  # real text, hidden row, white 1 pt font: present when parsed, invisible when opened
            ws.row_dimensions[r].hidden = True
            for ref, raw in cells:
                if int(re.sub(r"\D", "", ref)) == r and raw.strip() != "(blank)":
                    ws[ref].font = Font(color="FFFFFF", size=1)
        for sheet, ref in faint_cells:
            if sheet == name:
                if ref not in {r for r, _ in cells}:
                    raise RenderError(f"faint cell {sheet}!{ref} is not in the document text")
                ws[ref].font = Font(color="F4F4F4", size=6)
                ws[ref].fill = PatternFill("solid", fgColor="FFFFFF")
        ws.column_dimensions["A"].width = 16
        ws.column_dimensions["B"].width = 60
    wb.properties.creator = creator
    wb.properties.created = wb.properties.modified = fixed_dt
    buf = io.BytesIO()
    wb.save(buf)

    # openpyxl writes `<f>..</f><v></v>`; fill in the cached value so readers that do not recalculate see it
    names = [ws.title for ws in wb.worksheets]
    src = zipfile.ZipFile(io.BytesIO(buf.getvalue()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for entry in src.namelist():
            data = src.read(entry)
            if entry == "docProps/core.xml":  # openpyxl stamps `modified` with the clock when it saves
                data = re.sub(rb"(<dcterms:modified[^>]*>)[^<]*", rb"\g<1>" + iso_z, data)
            m = re.match(r"xl/worksheets/sheet(\d+)\.xml$", entry)
            if m:
                sheet = names[int(m.group(1)) - 1]
                xml = data.decode("utf-8")
                for (sname, ref), value in cached.items():
                    if sname == sheet:
                        xml, n = re.subn(rf'(<c r="{ref}"[^>]*><f>[^<]*</f>)<v\s*/?>(</v>)?',
                                         rf"\g<1><v>{value!r}</v>", xml)
                        if n != 1:
                            raise RenderError(f"could not store the cached value of {sheet}!{ref}")
                data = xml.encode("utf-8")
            dst.writestr(entry, data)
    return _normalise_zip(out.getvalue(), zip_date)


# ================================================================ DOCX (the minutes)
def render_docx(text: str, *, author: str = "Project Beta site office", title: str = "Progress meeting 22 minutes",
                today=None) -> bytes:
    import docx

    zip_date, fixed_dt = _stamp(today) if today is not None else (FIXED_ZIP_DATE, FIXED_DT)
    d = docx.Document()
    lines = text.splitlines()
    rows = [[c.strip() for c in ln.strip()[1:-1].split("|")] for ln in lines
            if ln.strip().startswith("|") and not _is_divider(ln)]
    table_done = False
    first = True
    for ln in lines:
        s = ln.strip()
        if not s or _is_divider(ln):
            continue
        if s.startswith("|"):
            if not table_done:
                t = d.add_table(rows=0, cols=len(rows[0]))
                t.style = "Table Grid"
                for r in rows:
                    cells = t.add_row().cells
                    for i, v in enumerate(r):
                        cells[i].text = v
                table_done = True
            continue
        if first:
            d.add_heading(s, level=1)
            first = False
        else:
            d.add_paragraph(s)
    cp = d.core_properties
    cp.author = cp.last_modified_by = author
    cp.created = cp.modified = fixed_dt
    cp.title = title
    cp.revision = 1
    buf = io.BytesIO()
    d.save(buf)
    return _normalise_zip(buf.getvalue(), zip_date)


# ================================================================ all documents
def render_world(world: World, out_dir: Path | str | None = None) -> dict[str, Path]:
    """Write every document of the world that has text in the spec files. Returns {doc id: path}.
    The default folder is the world's own (holdout_generated for Beta, holdout_generated2 for Gamma)."""
    cfg = get_config(world.key)
    out = Path(out_dir) if out_dir is not None else cfg.generated_dir
    out.mkdir(parents=True, exist_ok=True)
    rendered: dict[str, Path] = {}
    for doc in world.documents:
        pages = world.doc_pages.get(doc["id"])
        if pages is None:
            continue  # tracker and schedule: stub text only, no file (section 3 of the world file)
        fmt = doc["file_format"]
        if fmt == "pdf":
            small = next((h for d, h in cfg.small_print if d == doc["id"]), None)
            data = render_pdf(pages, small)
        elif fmt == "xlsx":
            faint = tuple((sh, ref) for d, sh, ref in cfg.faint_cells if d == doc["id"])
            data = render_xlsx("\n".join(pages), creator=cfg.xlsx_creator, today=world.today, faint_cells=faint)
        elif fmt == "docx":
            data = render_docx("\n".join(pages), author=cfg.docx_author, title=cfg.docx_title, today=world.today)
        else:
            raise RenderError(f"no renderer for {fmt} ({doc['id']})")
        path = out / doc["filename"]
        path.write_bytes(data)
        rendered[doc["id"]] = path
    return rendered


if __name__ == "__main__":  # pragma: no cover
    import sys

    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    key = "beta"
    if "--world" in sys.argv:
        key = sys.argv[sys.argv.index("--world") + 1]
        args = [a for a in args if a != key]
    target = Path(args[0]) if args else None
    files = render_world(load_world(key), target)
    for doc_id, p in files.items():
        print(f"{doc_id:<24}{p.name:<40}{p.stat().st_size:>8} bytes")

"""Import real email files (.eml, a .zip of .eml, .mbox) into a project's mailbox. Standard library only.

What it does, per message: reads from / to / date / subject / plain-text body (HTML is turned into text when there is
no plain part), matches the sender to a vendor (exact contact address, else the company's domain), threads it by
Message-ID / In-Reply-To / References, else by the subject, and files PDF, Word, Excel and CSV attachments as project
documents through the normal document path (so they are read like any upload).

Safe by design:
  - idempotent: a message is keyed by its Message-ID (else a hash of its bytes), so the same file twice adds nothing;
  - imported mail is inbound and NOT simulated (it is real correspondence);
  - the text is DATA. It is stored as written and scanned with the same safety scan as every inbound message
    (`scan_untrusted`); instructions in it are flagged in the result and never obeyed;
  - nothing is sent and no record is changed: this only adds mailbox rows and documents.
"""
import hashlib
import logging
import mailbox
import re
import tempfile
import zipfile
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage as PyMessage
from email.parser import BytesParser
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import EmailMessage, MailImportKey, Project, ProjectDocument, User, Vendor
from app.safety import scan_untrusted
from app.services.documents import UPLOAD_DIR, DocumentError
from app.services.journal import log_activity
from app.services.replies import FREE_MAIL_DOMAINS, _domains_match, is_free_mail
from app.tools.email import PM_ADDRESS

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_ZIP_MEMBERS = 1000
MAX_BODY_CHARS = 200_000
MAX_MESSAGES = 20_000
ATTACHMENT_FORMATS = {"pdf", "docx", "xlsx", "csv"}
SOURCE = "email_attachment"


class MailImportError(ValueError):
    """The file is not a mail file we can read (the message is safe to show to the user)."""


# ---------------------------------------------------------------- reading one message
class _Text(HTMLParser):
    BLOCKS = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table", "ul", "ol"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in self.BLOCKS:
            self.out.append("\n")

    def handle_endtag(self, tag):  # noqa: ANN001
        if tag in ("script", "style", "head"):
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCKS:
            self.out.append("\n")

    def handle_data(self, data):  # noqa: ANN001
        if not self._skip:
            self.out.append(data)


def html_to_text(html: str) -> str:
    p = _Text()
    p.feed(html)
    p.close()
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.out))
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r" *\n *", "\n", text)).strip()


def _body_text(msg: PyMessage) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, ValueError, UnicodeError):  # an unknown charset: decode leniently
        text = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    if part.get_content_type() == "text/html":
        text = html_to_text(text)
    return text.replace("\r\n", "\n").strip()[:MAX_BODY_CHARS]


def _msg_id(value: str | None) -> str | None:
    found = re.findall(r"<([^<>\s]+)>", value or "")
    if found:
        return found[0].strip().lower()
    v = (value or "").strip().strip("<>").lower()
    return v or None


def _ref_ids(msg: PyMessage) -> list[str]:
    ids = re.findall(r"<([^<>\s]+)>", f"{msg.get('In-Reply-To', '')} {msg.get('References', '')}")
    return [i.lower() for i in ids]


DATE_UNKNOWN = datetime(1970, 1, 1, tzinfo=timezone.utc)  # "no usable date": honest, never made to look like today


def _wall_clock(d: datetime) -> datetime:
    """The date and time as the sender wrote them. The column stores UTC, so a late-evening mail from another time
    zone would otherwise land on the previous or next day; the sender's own wall clock keeps the day they meant."""
    return d.replace(tzinfo=timezone.utc)


def _sent_at(msg: PyMessage) -> tuple[datetime, bool]:
    """(when, known). A missing or unparseable Date uses the first Received line's date; else DATE_UNKNOWN."""
    candidates = [str(msg.get("Date", ""))]
    candidates += [str(r).rsplit(";", 1)[-1] for r in msg.get_all("Received", [])[:1]]
    for text in candidates:
        try:
            d = parsedate_to_datetime(text.strip())
        except (TypeError, ValueError, IndexError):
            continue
        if d is not None:
            return _wall_clock(d), True
    return DATE_UNKNOWN, False


def _norm_subject(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"^\s*((re|fw|fwd)\s*:\s*)+", "", s or "", flags=re.I)).strip().lower()


def _domain(addr: str) -> str:
    return addr.rsplit("@", 1)[1].lower() if "@" in addr else ""


def _content_hash(sender: str, when: datetime, subject: str, body: str) -> str:
    """Same mail, whichever file it came from: the normalised fields, not the raw bytes (an .eml and an .mbox
    of the same message differ in bytes)."""
    parts = (sender, when.isoformat(), re.sub(r"\s+", " ", subject).strip(), re.sub(r"\s+", " ", body).strip())
    return hashlib.sha256("\x1f".join(parts).encode("utf-8", "replace")).hexdigest()


# ---------------------------------------------------------------- the import
class _Ctx:
    """What is already in the project, loaded once and kept up to date while a file is imported."""

    def __init__(self, db: Session, project: Project, source_file: str) -> None:
        self.db, self.project, self.source_file = db, project, source_file
        self.vendors = list(db.scalars(select(Vendor).where(Vendor.project_id == project.id)))
        self.keys = {k.key: k for k in db.scalars(select(MailImportKey).where(MailImportKey.project_id == project.id))}
        self.by_mid: dict[str, list[str]] = {}  # message-id -> threads that mail went to
        for k in self.keys.values():
            if k.key.startswith("mid:"):
                self.by_mid.setdefault(k.key[4:].split("|", 1)[0], []).append(k.thread_id)
        self.thread_vendor: dict[str, str | None] = {}
        self.by_subject: dict[str, list[str]] = {}
        for m in db.scalars(select(EmailMessage).where(EmailMessage.project_id == project.id)):
            self.note_thread(m.thread_id, m.subject, m.vendor_id)
        self.own_domains = {_domain(PM_ADDRESS)} | {
            _domain((u.email or "").lower()) for u in db.scalars(select(User)) if u.email} - {"", *FREE_MAIL_DOMAINS}
        self.att_hashes: dict[str, str] = {}  # sha256 of an attachment -> the document it was filed as
        for d in db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == project.id,
                                                          ProjectDocument.source == SOURCE)):
            if (d.meta or {}).get("sha256"):
                self.att_hashes[d.meta["sha256"]] = d.id
        self.written: list[Path] = []  # files written for the message being imported (removed if it fails)
        self.counts = {"imported": 0, "duplicates_skipped": 0, "unmatched_senders": 0, "attachments": 0,
                       "attachments_linked": 0, "attachments_skipped": 0, "unreadable": 0, "flagged": 0}
        self.unmatched: set[str] = set()
        self.messages: list[dict] = []
        self.notes: list[str] = []

    def note_thread(self, thread_id: str, subject: str, vendor_id: str | None) -> None:
        if vendor_id and not self.thread_vendor.get(thread_id):
            self.thread_vendor[thread_id] = vendor_id
        else:
            self.thread_vendor.setdefault(thread_id, None)
        norm = _norm_subject(subject)
        if norm and thread_id not in self.by_subject.setdefault(norm, []):
            self.by_subject[norm].append(thread_id)

    def vendor_for(self, address: str) -> Vendor | None:
        """The vendor an address belongs to: ONLY from the address itself (never from a thread or subject)."""
        a = address.strip().lower()
        for v in self.vendors:
            if v.contact_email and v.contact_email.strip().lower() == a:
                return v
        dom = _domain(a)
        if dom and not is_free_mail(dom):  # on a free-mail service only the exact address counts
            same = [v for v in self.vendors if _domains_match(dom, _domain((v.contact_email or "").strip().lower()))]
            if len(same) == 1:  # two vendors on one domain is ambiguous: leave it unmatched rather than guess
                return same[0]
        return None

    def thread_for(self, refs: list[str], subject: str, vendor_id: str | None, own_key: str) -> str:
        """A reply joins the thread it names only if that thread is the sender's vendor's or has no vendor yet; the
        subject joins a thread only when both sides are the same known vendor."""
        for r in reversed(refs):  # the newest reference first
            for t in self.by_mid.get(r, []):
                tv = self.thread_vendor.get(t)
                if tv is None or tv == vendor_id:
                    return t
        norm = _norm_subject(subject)
        if norm and vendor_id:
            for t in self.by_subject.get(norm, []):
                if self.thread_vendor.get(t) == vendor_id:
                    return t
        return "thr_" + hashlib.sha1(own_key.encode()).hexdigest()[:12]


def _files_in(project_id: str) -> set[Path]:
    folder = UPLOAD_DIR / re.sub(r"[^A-Za-z0-9_]", "_", project_id)
    return set(folder.glob("*")) if folder.exists() else set()


def _unlink(paths) -> None:  # noqa: ANN001
    for p in paths:
        try:
            Path(p).unlink(missing_ok=True)
        except OSError:
            pass


def _save_attachments(ctx: _Ctx, msg: PyMessage) -> tuple[list[str], list[str]]:
    """(names filed or linked, document ids). The same file (by sha256) is filed once per project and linked after."""
    from app.api.routes.documents import _resolve, create_document  # the normal path: saved, read, indexed, logged

    saved: list[str] = []
    doc_ids: list[str] = []
    for part in msg.iter_attachments():
        name = part.get_filename() or ""
        ext = Path(name).suffix.lower().lstrip(".")
        if not name or ext not in ATTACHMENT_FORMATS:
            ctx.counts["attachments_skipped"] += 1
            continue
        data = part.get_payload(decode=True) or b""
        digest = hashlib.sha256(data).hexdigest()
        if digest in ctx.att_hashes:
            saved.append(name)
            doc_ids.append(ctx.att_hashes[digest])
            ctx.counts["attachments_linked"] += 1
            continue
        before = _files_in(ctx.project.id)
        try:
            with ctx.db.begin_nested():
                doc = create_document(ctx.db, ctx.project, name, data, source=SOURCE)
                doc.meta = {**(doc.meta or {}), "sha256": digest}
            if path := _resolve(doc):
                ctx.written.append(path)
            ctx.att_hashes[digest] = doc.id
            saved.append(name)
            doc_ids.append(doc.id)
            ctx.counts["attachments"] += 1
        except Exception as e:  # noqa: BLE001  a failed filing must not leave its file behind
            _unlink(_files_in(ctx.project.id) - before)
            ctx.counts["attachments_skipped"] += 1
            ctx.notes.append(f"Attachment {name} was not filed: {e if isinstance(e, DocumentError) else 'unreadable'}")
    return saved, doc_ids


def _from_addresses(msg: PyMessage) -> list[str]:
    header = msg.get("From")
    found = [a.addr_spec.lower() for a in getattr(header, "addresses", ()) if a.addr_spec]
    if not found and header:
        one = parseaddr(str(header))[1].lower()
        found = [one] if one else []
    return found


def _import_one(ctx: _Ctx, raw: bytes) -> None:
    files: list[str] = []
    doc_ids: list[str] = []
    ctx.written = []
    try:
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        if not msg.keys():
            raise ValueError("no headers")
        froms = _from_addresses(msg)
        sender = froms[0] if froms else ""
        to_list = [a.lower() for _, a in getaddresses([str(msg.get("To", ""))]) if a]
        subject = re.sub(r"\s+", " ", str(msg.get("Subject", ""))).strip()
        body = _body_text(msg)
        when, date_known = _sent_at(msg)
        digest = _content_hash(sender, when, subject, body)
        mid = _msg_id(msg.get("Message-ID"))
        # the Message-ID alone is not trusted: a forged one must not block the real mail that comes later
        key = f"mid:{mid}|{sender}|{digest[:16]}" if mid else "sha:" + digest
        if key in ctx.keys:
            ctx.counts["duplicates_skipped"] += 1
            return
        if mid and mid in ctx.by_mid:
            ctx.notes.append(f"Message-ID {mid} was already used by different mail; imported as a separate message.")
        outbound = bool(sender) and (sender == PM_ADDRESS.lower() or _domain(sender) in ctx.own_domains)
        if outbound:  # our own sent mail: its vendor is the recipient's
            vendor = next((v for v in (ctx.vendor_for(a) for a in to_list) if v), None)
        else:
            vendor = ctx.vendor_for(sender) if sender else None
        thread_id = ctx.thread_for(_ref_ids(msg), subject, vendor.id if vendor else None, key)
        extra_flags = ([f"{len(froms)} different From addresses: treated as suspicious, only the first is used"]
                       if len(froms) > 1 else [])
        row = EmailMessage(project_id=ctx.project.id, vendor_id=vendor.id if vendor else None, thread_id=thread_id,
                           direction="outbound" if outbound else "inbound", from_addr=sender,
                           to_addr=", ".join(to_list), subject=subject, body=body, sent_at=when,
                           is_simulated=False, is_demo=False)
        with ctx.db.begin_nested():  # one message is all-or-nothing: the row, its key and its attachments
            ctx.db.add(row)
            ctx.db.flush()
            mk = MailImportKey(project_id=ctx.project.id, key=key, email_id=row.id, thread_id=thread_id,
                               source_file=ctx.source_file)
            ctx.db.add(mk)
            files, doc_ids = _save_attachments(ctx, msg)
        ctx.keys[key] = mk
        if mid:
            ctx.by_mid.setdefault(mid, []).append(thread_id)
        ctx.note_thread(thread_id, subject, row.vendor_id)
    except Exception as e:  # noqa: BLE001  one bad message must not stop the rest of the file
        logger.warning("Mail import skipped an unreadable message: %s", e, exc_info=True)
        _unlink(ctx.written)  # its attachment files go with it (their rows were rolled back)
        ctx.counts["unreadable"] += 1
        return
    ctx.counts["imported"] += 1
    flags = scan_untrusted(f"{subject}\n{body}")["flags"] + extra_flags
    if flags:
        ctx.counts["flagged"] += 1
    if not outbound and vendor is None:
        ctx.counts["unmatched_senders"] += 1
        ctx.unmatched.add(sender or "(no sender)")
    if not date_known:
        ctx.notes.append(f"'{subject[:60]}' has no usable date; its date is marked unknown.")
    ctx.messages.append({"id": row.id, "thread_id": thread_id, "from": sender, "subject": subject,
                         "direction": row.direction, "vendor": vendor.name if vendor else None,
                         "attachments": files, "attachment_document_ids": doc_ids, "flags": flags,
                         "date_unknown": not date_known})


def _eml_blobs(filename: str, data: bytes) -> list[bytes]:
    ext = Path(filename).suffix.lower()
    if ext == ".eml":
        return [data]
    if ext in (".mbox", ".mbx"):
        with tempfile.TemporaryDirectory() as folder:  # the mailbox module reads from a path
            path = Path(folder) / "in.mbox"
            path.write_bytes(data)
            box = mailbox.mbox(str(path))
            try:
                # mbox writes a body line that starts with "From " as ">From " (mboxrd): undo it, so the text is the original
                return [re.sub(rb"(?m)^>(>*From )", rb"\1", box.get_bytes(k)) for k in list(box.keys())[:MAX_MESSAGES + 1]]
            finally:
                box.close()
    if ext == ".zip":
        try:
            z = zipfile.ZipFile(BytesIO(data))
        except zipfile.BadZipFile as e:
            raise MailImportError("This zip file could not be opened.") from e
        with z:
            members = [i for i in z.infolist() if not i.is_dir() and "__MACOSX" not in i.filename
                       and Path(i.filename).suffix.lower() in (".eml", ".mbox", ".mbx")]
            if len(members) > MAX_ZIP_MEMBERS or sum(i.file_size for i in members) > MAX_UPLOAD_BYTES * 2:
                raise MailImportError("This zip file holds too much mail to import in one go.")
            out: list[bytes] = []
            for i in members:
                out.extend(_eml_blobs(i.filename, z.read(i)))
            return out
    raise MailImportError("Only .eml, .mbox or a .zip of .eml files can be imported as mail.")


def import_mail(db: Session, project: Project, filename: str, data: bytes) -> dict:
    """Import one file. Commits per call. Returns the counts and a short line per message."""
    if not data:
        raise MailImportError("The file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise MailImportError(f"File is too large ({len(data) / 1e6:.1f} MB). The limit is {MAX_UPLOAD_BYTES // 2**20} MB.")
    try:
        blobs = _eml_blobs(filename, data)
    except MailImportError:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning("Mail import could not open %s: %s", filename, e, exc_info=True)
        raise MailImportError("Could not read this mail file.") from e
    if not blobs:
        raise MailImportError("No messages were found in this file.")
    ctx = _Ctx(db, project, Path(filename).name)
    if len(blobs) > MAX_MESSAGES:
        ctx.notes.append(f"Only the first {MAX_MESSAGES} messages were imported; split the file to import the rest.")
        blobs = blobs[:MAX_MESSAGES]
    for raw in blobs:
        _import_one(ctx, raw)
    c = ctx.counts
    log_activity(db, job_id=None, action_id=None, action=f"Mail imported from {ctx.source_file}", category="read",
                 tool_name="import_mail",
                 output_summary=f"{c['imported']} imported, {c['duplicates_skipped']} already there, "
                                f"{c['unmatched_senders']} unmatched sender(s), {c['attachments']} attachment(s)")
    db.commit()
    return {"filename": ctx.source_file, **c, "unmatched_addresses": sorted(ctx.unmatched), "notes": ctx.notes,
            "messages": ctx.messages}

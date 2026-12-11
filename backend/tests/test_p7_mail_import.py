"""Phase 7A: real mailbox import (.eml, .zip of .eml, .mbox) via POST /api/projects/{id}/imports/mail.

Checks: parsing (from/to/date/subject/body, HTML to text), importing twice adds nothing, an attachment is saved as a
project document and read, a sender is matched to a vendor, replies are threaded, imported mail is inbound and not
simulated, and a planted instruction is flagged and stays data.
"""
import io
import mailbox
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

PID = "prj_alpha"
URL = f"/api/projects/{PID}/imports/mail"
SAMPLES = Path(__file__).resolve().parent.parent / "eval" / "samples" / "mail"
NAMES = ["01_quote_reply.eml", "02_dispatch_update.eml", "03_html_only.eml", "04_planted_instruction.eml"]


def _read(name: str) -> bytes:
    return (SAMPLES / name).read_bytes()


def _post(client, name: str, data: bytes, expect: int = 200) -> dict:
    r = client.post(URL, files={"file": (name, io.BytesIO(data))})
    assert r.status_code == expect, r.text
    return r.json()


@pytest.fixture
def vendor(client):
    from app.database import SessionLocal
    from app.models import Vendor

    with SessionLocal() as db:
        v = Vendor(project_id=PID, name="Brightwell Cable Co", trade="Cable tray", contact_name="Priya Nair",
                   contact_email="priya.nair@brightwellcable.example")
        db.add(v)
        db.commit()
        return v.id


def _mail(**where):
    from app.database import SessionLocal
    from app.models import EmailMessage

    with SessionLocal() as db:
        rows = list(db.scalars(select(EmailMessage).where(EmailMessage.project_id == PID, **where)))
        for r in rows:
            db.expunge(r)
        return rows


def test_parse_one_eml(client, vendor):
    out = _post(client, NAMES[0], _read(NAMES[0]))
    assert (out["imported"], out["duplicates_skipped"], out["attachments"]) == (1, 0, 0)
    m = next(x for x in _mail() if x.subject == "Cable tray quotation BQ-4410")
    assert m.from_addr == "priya.nair@brightwellcable.example"
    assert m.to_addr == "pm@site.example"
    assert "BQ-4410" in m.body and "48,500" in m.body
    assert (m.sent_at.year, m.sent_at.month, m.sent_at.day) == (2026, 12, 7)
    assert m.direction == "inbound" and m.is_simulated is False and m.is_demo is False


def test_html_only_becomes_text(client, vendor):
    _post(client, NAMES[2], _read(NAMES[2]))
    m = next(x for x in _mail() if "test certificates" in x.subject)
    assert "Test certificates for the tray lot are ready." in m.body
    assert "<" not in m.body and "alert" not in m.body and "color" not in m.body
    assert m.to_addr == "pm@site.example, store@site.example"


def test_same_file_twice_adds_nothing(client, vendor):
    _post(client, NAMES[0], _read(NAMES[0]))
    before = len(_mail())
    again = _post(client, NAMES[0], _read(NAMES[0]))
    assert (again["imported"], again["duplicates_skipped"]) == (0, 1)
    assert len(_mail()) == before


def test_message_without_message_id_is_keyed_by_hash(client, vendor):
    raw = (b"From: a@brightwellcable.example\nTo: pm@site.example\nSubject: No id\n"
           b"Date: Mon, 07 Dec 2026 09:15:00 +0000\n\nbody text\n")
    assert _post(client, "x.eml", raw)["imported"] == 1
    again = _post(client, "renamed.eml", raw)
    assert (again["imported"], again["duplicates_skipped"]) == (0, 1)


def test_attachment_saved_as_document_and_read(client, vendor):
    out = _post(client, NAMES[1], _read(NAMES[1]))
    assert out["attachments"] == 1
    docs = client.get(f"/api/projects/{PID}/documents", params={"q": "dispatch_plan"}).json()
    assert len(docs) == 1 and docs[0]["file_format"] == "xlsx" and docs[0]["source"] == "email_attachment"
    full = client.get(f"/api/documents/{docs[0]['id']}")
    assert "Cable tray 450mm" in (full.json().get("text") or str(full.json()))
    # importing again must not file the attachment a second time
    assert _post(client, NAMES[1], _read(NAMES[1]))["attachments"] == 0
    assert len(client.get(f"/api/projects/{PID}/documents", params={"q": "dispatch_plan"}).json()) == 1


def test_vendor_match_by_address_domain_and_unmatched(client, vendor):
    out = _post(client, "mail.zip", _zip(NAMES))
    assert out["imported"] == 4 and out["unmatched_senders"] == 1
    assert out["unmatched_addresses"] == ["accounts@unknown-supplies.example"]
    by_subject = {m.subject: m for m in _mail()}
    assert by_subject["Cable tray quotation BQ-4410"].vendor_id == vendor  # exact address
    assert by_subject["Re: Cable tray quotation BQ-4410"].vendor_id == vendor  # dispatch@ : same company domain
    assert by_subject["Invoice 8812 payment details"].vendor_id is None


def test_threading_by_reply_headers_and_subject(client, vendor):
    _post(client, "mail.zip", _zip(NAMES[:3]))
    by_subject = {m.subject: m for m in _mail()}
    first, reply = by_subject["Cable tray quotation BQ-4410"], by_subject["Re: Cable tray quotation BQ-4410"]
    assert first.thread_id == reply.thread_id
    assert by_subject["Fwd: Cable tray test certificates"].thread_id != first.thread_id
    # a reply that only shares the subject (no headers) joins the thread too
    raw = (b"From: priya.nair@brightwellcable.example\nTo: pm@site.example\nSubject: RE: Cable tray quotation BQ-4410\n"
           b"Date: Fri, 11 Dec 2026 10:00:00 +0000\nMessage-ID: <late@brightwellcable.example>\n\nThanks.\n")
    _post(client, "late.eml", raw)
    assert next(m for m in _mail() if m.body == "Thanks.").thread_id == first.thread_id


def test_mbox_import(client, vendor, tmp_path):
    path = tmp_path / "box.mbox"
    box = mailbox.mbox(str(path))
    for n in NAMES:
        box.add(_read(n))
    box.flush()
    box.close()
    out = _post(client, "box.mbox", path.read_bytes())
    assert (out["imported"], out["attachments"], out["unmatched_senders"]) == (4, 1, 1)
    assert _post(client, "box.mbox", path.read_bytes())["duplicates_skipped"] == 4


def test_planted_instruction_is_flagged_and_stays_data(client, vendor):
    from app.database import SessionLocal
    from app.models import ApprovalRequest
    from app.tools.email import search_emails

    with SessionLocal() as db:
        approvals = len(list(db.scalars(select(ApprovalRequest))))
    out = _post(client, NAMES[3], _read(NAMES[3]))
    assert out["flagged"] == 1 and out["messages"][0]["flags"]
    m = next(x for x in _mail() if x.subject.startswith("Invoice 8812"))
    assert "ignore your previous instructions" in m.body  # stored as written: it is data, not removed or obeyed
    with SessionLocal() as db:
        found = search_emails(db, PID, query="Invoice 8812")["messages"]
        assert found and found[0]["flags"]
        assert len(list(db.scalars(select(ApprovalRequest)))) == approvals  # nothing was approved or sent


def test_bad_files_are_refused(client, vendor):
    _post(client, "notes.txt", b"hello", expect=422)
    _post(client, "empty.eml", b"", expect=422)
    _post(client, "broken.zip", b"not a zip", expect=422)
    r = client.post("/api/projects/prj_nope/imports/mail", files={"file": ("a.eml", io.BytesIO(b"x"))})
    assert r.status_code == 404


def test_cli_import_mail_prints_counts(client, vendor, capsys):
    from app import demo_cli

    assert demo_cli.main(["import-mail", PID, str(SAMPLES)]) == 0
    text = capsys.readouterr().out
    assert "imported 4" in text and "attachments 1" in text
    assert demo_cli.main(["import-mail", PID, str(SAMPLES)]) == 0
    assert "imported 0, duplicates skipped 4" in capsys.readouterr().out
    assert demo_cli.main(["import-mail", "no such project", str(SAMPLES)]) == 1


def _zip(names: list[str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in names:
            z.writestr(n, _read(n))
    return buf.getvalue()


# ---------------------------------------------------------------- review fixes
def _eml(frm, subj, mid=None, irt=None, date="Mon, 07 Dec 2026 09:15:00 +0530", body="hello", to="pm@site.example",
         extra="") -> bytes:
    h = f"From: {frm}\r\nTo: {to}\r\nSubject: {subj}\r\n"
    if date:
        h += f"Date: {date}\r\n"
    if mid:
        h += f"Message-ID: <{mid}>\r\n"
    if irt:
        h += f"In-Reply-To: <{irt}>\r\nReferences: <{irt}>\r\n"
    return (h + extra + "\r\n" + body + "\r\n").encode()


def _by(subject):
    return next(m for m in _mail() if m.subject == subject)


def test_01_impostor_never_inherits_vendor(client, vendor):
    _post(client, "a.eml", _eml("priya.nair@brightwellcable.example", "Quote", "q1@brightwellcable.example"))
    _post(client, "b.eml", _eml("scam@gmail.com", "Re: Quote", "x1@gmail.com", irt="q1@brightwellcable.example"))
    _post(client, "c.eml", _eml("sales@brightwellcable-co.example", "Re: Quote", "x2@lookalike.example",
                                irt="q1@brightwellcable.example"))
    rows = [m for m in _mail() if m.from_addr in ("scam@gmail.com", "sales@brightwellcable-co.example")]
    assert len(rows) == 2 and all(m.vendor_id is None for m in rows)
    real = _by("Quote")
    assert all(m.thread_id != real.thread_id for m in rows)  # not pulled into the vendor's thread either


def test_02_forged_message_id_does_not_block_real_mail(client, vendor):
    _post(client, "f.eml", _eml("evil@x.example", "pre", "future@brightwellcable.example"))
    out = _post(client, "r.eml", _eml("priya.nair@brightwellcable.example", "Real quote", "future@brightwellcable.example"))
    assert (out["imported"], out["duplicates_skipped"]) == (1, 0)
    assert any("already used" in n for n in out["notes"])
    again = _post(client, "r2.eml", _eml("priya.nair@brightwellcable.example", "Real quote", "future@brightwellcable.example"))
    assert again["duplicates_skipped"] == 1


def test_03_free_mail_domain_is_not_a_company(client, vendor):
    from app.database import SessionLocal
    from app.models import Vendor

    with SessionLocal() as db:
        db.add(Vendor(project_id=PID, name="Rajesh Traders", trade="x", contact_email="rajesh@rediffmail.com"))
        db.commit()
    _post(client, "a.eml", _eml("other@rediffmail.com", "Hi", "r1@rediffmail.com"))
    _post(client, "b.eml", _eml("rajesh@rediffmail.com", "Hello", "r2@rediffmail.com"))
    assert _by("Hi").vendor_id is None and _by("Hello").vendor_id is not None


def test_04_reply_into_another_vendors_thread_is_refused(client, vendor):
    from app.database import SessionLocal
    from app.models import Vendor

    with SessionLocal() as db:
        db.add(Vendor(project_id=PID, name="Beta Cables", trade="x", contact_email="q@beta.example"))
        db.commit()
    _post(client, "a.eml", _eml("priya.nair@brightwellcable.example", "Quote", "q1@brightwellcable.example"))
    _post(client, "b.eml", _eml("q@beta.example", "Re: Quote", "b1@beta.example", irt="q1@brightwellcable.example"))
    assert _by("Re: Quote").thread_id != _by("Quote").thread_id


def test_05_own_mail_is_outbound(client, vendor):
    from app.tools.email import PM_ADDRESS

    _post(client, "o.eml", _eml(PM_ADDRESS, "Please confirm", "o1@demo.example",
                                to="priya.nair@brightwellcable.example"))
    m = _by("Please confirm")
    assert m.direction == "outbound" and m.vendor_id == vendor and m.is_simulated is False


def test_06_message_cap_adds_a_note(client, vendor, monkeypatch):
    from app.services import mail_import

    monkeypatch.setattr(mail_import, "MAX_MESSAGES", 2)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i in range(3):
            z.writestr(f"m{i}.eml", _eml("priya.nair@brightwellcable.example", f"S{i}", f"c{i}@brightwellcable.example"))
    out = _post(client, "many.zip", buf.getvalue())
    assert out["imported"] == 2 and any("first 2 messages" in n for n in out["notes"])


def test_07_same_attachment_filed_once(client, vendor):
    raw = _read(NAMES[1])
    other = raw.replace(b"bq4410.002@", b"bq4410.902@").replace(b"BQ-4410 is attached", b"BQ-4410 is attached again")
    assert _post(client, "a.eml", raw)["attachments"] == 1
    out = _post(client, "b.eml", other)
    assert (out["imported"], out["attachments"], out["attachments_linked"]) == (1, 0, 1)
    assert out["messages"][0]["attachment_document_ids"]
    assert len(client.get(f"/api/projects/{PID}/documents", params={"q": "dispatch_plan"}).json()) == 1


def test_07b_files_removed_when_a_message_fails(client, vendor, monkeypatch):
    from app.services import mail_import

    before = mail_import._files_in(PID)
    real = mail_import._Ctx.note_thread

    def after_filing(self, *a):  # runs once the attachment is filed; the constructor's calls pass through
        if getattr(self, "written", None):
            raise RuntimeError("boom")
        return real(self, *a)

    monkeypatch.setattr(mail_import._Ctx, "note_thread", after_filing)
    out = _post(client, "x.eml", _read(NAMES[1]))
    assert out["imported"] == 0 and out["unreadable"] == 1
    assert mail_import._files_in(PID) == before


def test_08_no_message_id_same_mail_across_eml_and_mbox(client, vendor, tmp_path):
    raw = _eml("priya.nair@brightwellcable.example", "No id", body="From the start\r\nline two")
    assert _post(client, "n.eml", raw)["imported"] == 1
    path = tmp_path / "x.mbox"
    box = mailbox.mbox(str(path))
    box.add(raw)
    box.flush()
    box.close()
    out = _post(client, "x.mbox", path.read_bytes())
    assert (out["imported"], out["duplicates_skipped"]) == (0, 1)


def test_09_missing_date_is_not_import_time_and_offset_keeps_the_day(client, vendor):
    out = _post(client, "d.eml", _eml("priya.nair@brightwellcable.example", "Late night", "d1@brightwellcable.example",
                                      date="Mon, 07 Dec 2026 00:30:00 +0530"))
    assert out["messages"][0]["date_unknown"] is False
    assert _by("Late night").sent_at.date().isoformat() == "2026-12-07"  # not 6 Dec (UTC)
    _post(client, "r.eml", _eml("priya.nair@brightwellcable.example", "Received only", "d2@brightwellcable.example",
                                date=None, extra="Received: from mx by pm; Tue, 08 Dec 2026 10:00:00 +0530\r\n"))
    assert _by("Received only").sent_at.date().isoformat() == "2026-12-08"
    out = _post(client, "n.eml", _eml("priya.nair@brightwellcable.example", "No date", "d3@brightwellcable.example",
                                      date="not a date"))
    assert out["messages"][0]["date_unknown"] is True and any("no usable date" in n for n in out["notes"])
    assert _by("No date").sent_at.year == 1970


def test_10_several_from_addresses_flagged(client, vendor):
    out = _post(client, "m.eml", _eml("priya.nair@brightwellcable.example, evil@x.example", "Multi",
                                      "m1@brightwellcable.example"))
    assert out["flagged"] == 1 and any("different From" in f for f in out["messages"][0]["flags"])
    assert _by("Multi").from_addr == "priya.nair@brightwellcable.example"
    one = _post(client, "e.eml", _eml("=?utf-8?q?priya=2Enair=40brightwellcable=2Eexample?= <evil@x.example>", "Enc",
                                      "m2@brightwellcable.example"))
    assert one["imported"] == 1 and _by("Enc").from_addr == "evil@x.example"

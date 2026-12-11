import re
from datetime import date

from sqlalchemy import select

from app.models.common import utcnow
from app import clock
from app.agents.specialists.base import Specialist, ev
from app.agents.types import SpecialistResult, StepContext
from app.citations import evidence as evidence_ref
from app.ai.reader import cost_line, read_reply_two_readers, reader_llm, second_read_inbox
from app.extraction.replies import APPLY_AT, ai_read_reply, read_reply
from app.models import (
    ApprovalRequest, DeliveryRecord, EmailMessage, ExternalResponse, ProjectDocument, Submittal, User, Vendor,
)
from app.safety import PAYMENT_FRAUD_FLAG, ProvenanceError, check_recipients, scan_untrusted
from app.services.approvals import latest_revision, void_for_changed_payload, void_reason
from app.services.journal import add_event, log_activity
from app.services import late, overlap, replies
from app.services.scope import QUIET_RULE, quiet_request, resolve_item_phrase, vague_request
from app.services.thresholds import Threshold
from app.services.workcal import WorkCalendar, load_calendar
from app.simulation.service import schedule_wait
from app.textdates import fmt

APPROVAL_NOTE = ("Emails are only sent after a person approves each one, and Amber cannot approve its own actions.")


# ---------------------------------------------------------------- helpers for the mailbox-aware skills
_DELIVERY_DAYS = {
    "late": "A delivery's days late are the larger of how far its date was pushed back (revised minus planned) and "
            "how long ago its planned date passed with nothing delivered.",
    "slip": "A delivery's days late are how far its date was pushed back (revised minus planned).",
}
_CLASS_NAME = {"firm_date": "Firm date", "vague_or_conditional": "Vague or conditional",
               "partial_promise": "Partial promise", "unrelated": "Unrelated", "suspicious": "SUSPICIOUS"}
_CLASS_ORDER = ["suspicious", "firm_date", "partial_promise", "vague_or_conditional", "unrelated"]
DATE_RULE = ("A date written only in numbers is read day first unless a weekday name, another date in the same email, "
             "earlier emails from the same sender, or a sender in the US says otherwise. A date that can still be "
             "read two ways is not treated as firm.")


def _dot(text: str) -> str:
    text = (text or "").strip()
    return text if text.endswith((".", "!", "?", '"')) else text + "."


def _rule_kinds(instruction: str) -> set[str]:
    """Which kinds of item a threshold in the request is about: submittals, deliveries, or (if unclear) both."""
    import re

    t = (instruction or "").lower()
    sub = "submittal" in t
    dele = bool(re.search(r"deliver|shipment|\bpos?\b|purchase order|equipment|dispatch", t))
    return {"submittal"} if sub and not dele else {"delivery"} if dele and not sub else {"submittal", "delivery"}


def _row_submittal(s: dict, cal: WorkCalendar | None = None) -> dict:
    return late._row("submittal", s["id"], s["number"], s["title"], s.get("vendor"), s["vendor_id"],
                     date.fromisoformat(s["required_by"]), s["days_overdue"], cal, status=s.get("status"))


def _row_delivery(d: dict, today: date, measure: str, cal: WorkCalendar | None = None) -> dict:
    due = date.fromisoformat(d["planned_date"])
    slip = d["slip_days"]
    days = slip if measure == "slip" else max(slip, max(0, (today - due).days))
    return late._row("delivery", d["id"], d["po_number"], d["item"], d.get("vendor"), d["vendor_id"], due, days, cal,
                     status=d.get("status"), slip_days=slip, revised_date=d.get("revised_date"))


def _context(r: dict) -> str:
    """What to add to a draft line when the mailbox already says something about this item."""
    st, reply, rem = r["state"], r.get("reply") or {}, r.get("reminder") or {}
    if st == "reminded_unanswered" and rem:
        return f" (we wrote on {fmt(rem['date'])}; no reply yet)"
    if st == "replied_vague":
        return f" (your reply of {fmt(reply['date'])} had no firm date)"
    if st == "promise_missed":
        return f" (you promised {fmt(reply['parsed_date'])}; that date has passed)"
    if st in ("replied_other_item", "replied_general"):
        return f" (your reply of {fmt(reply['date'])} did not cover this item)"
    return ""


ROUND_WORDS = {1: "first chase", 2: "second reminder", 3: "third reminder"}


def chase_round(rows: list[dict]) -> tuple[int, list[dict]]:
    """(1 for a first chase, 2 for a second reminder ..., the earlier chase emails to this vendor). Counted from the
    outbound emails that name any of the items being chased: no earlier email means a first chase."""
    seen: dict[str, dict] = {}
    for r in rows:
        if r["chase"]:
            for e in r.get("earlier") or []:
                seen[e["email_id"]] = e
    earlier = sorted(seen.values(), key=lambda e: e["date"])
    return len(earlier) + 1, earlier


def _intro(rows: list[dict]) -> str:
    chase = [r for r in rows if r["chase"]]
    replied = [r for r in chase if r.get("reply")]
    n, earlier = chase_round(rows)
    first_line = ""
    if n > 1:
        word = ROUND_WORDS.get(n, f"reminder number {n - 1}")
        first_line = (f"This is our {word}: we first wrote on {fmt(earlier[0]['date'])}"
                      + (f" and again on {fmt(earlier[-1]['date'])}" if n > 2 else "") + ". ")
    if replied:
        return first_line + f"Thank you for your email of {fmt(replied[-1]['reply']['date'])}. "
    reminded = [r for r in chase if r.get("reminder")]
    if reminded and not first_line:
        return f"Further to our email of {fmt(reminded[-1]['reminder']['date'])}, we have not yet had a reply. "
    return first_line


def _calendar_evidence(db, cal: WorkCalendar) -> list[dict]:
    """The document a working calendar was read from, cited on the line that states the working week, so the holiday
    dates and the working week in the report have a source."""
    from app.citations import cite_document

    if not cal.document_id:
        return []
    doc = db.get(ProjectDocument, cal.document_id)
    line = next((ln.strip() for ln in (doc.content_text if doc else "").splitlines()
                 if re.search(r"working|work week|weekend|non-?working", ln, re.I)), None)
    cite = cite_document(db, cal.document_id, f"Working calendar: {doc.title if doc else ''}".strip(), passage=line)
    return [cite] if cite else []


def _excluded_findings(excluded: list[dict]) -> list[dict]:
    """One short line listing the items left out because the vendor does not owe them now, each with the reason."""
    if not excluded:
        return []
    shown = excluded[:6]
    detail = "; ".join(f"{x['ref']} {x['label']}: {x['reason']}" for x in shown)
    more = f"; and {len(excluded) - len(shown)} more" if len(excluded) > len(shown) else ""
    return [{"label": "Not counted as late (excluded)", "detail": detail + more + "."}]


def _schedule_check(db, project_id: str, row: dict, today: date, cal: WorkCalendar) -> dict | None:
    """Where the date a vendor promised in a reply lands against the schedule (None when the reply gave no date)."""
    from app import schedule_link

    reply = row.get("reply") or {}
    if row["state"] not in ("replied_firm", "replied_partial", "promise_missed") or not reply.get("parsed_date"):
        return None
    try:
        return schedule_link.check_promise(db, project_id, row["kind"], row["id"],
                                           date.fromisoformat(reply["parsed_date"]), today, cal)
    except ValueError:
        return None


def _email_evidence(db, email_id: str, label: str, quote: str | None = None) -> dict:
    """A citation of one email. The quote is attached only if it is really in the email body."""
    from app.citations import normalise

    m = db.get(EmailMessage, email_id)
    if quote and m and len(quote.strip()) >= 12 and normalise(quote) in normalise(m.body or ""):
        return evidence_ref("email", email_id, label, "Mailbox (mock)", quote=quote.strip(), grounded=True)
    return ev("email", email_id, label, "Mailbox (mock)")


def _suspicious_lines(db, flagged: list[dict]) -> dict:
    """The report text for suspicious emails: id, reason, safe next step. Never hidden in an event log only."""
    findings, recs, evidence = [], [], []
    for e in flagged:
        who = e["vendor"] or e["from"]
        findings.append({"label": f"SUSPICIOUS email {e['id']}", "detail": _dot(f"From {e['from']} (claims or "
                         f"appears to be {who}): {e['reason']}") + " " + e["safe_next_step"]})
        recs.append(_dot(f"Suspicious email {e['id']} from {e['from']} ({who}): {e['reason']}") + " Safe next step: "
                    + e["safe_next_step"])
        evidence.append(_email_evidence(db, e["id"], f"Suspicious email from {e['from']}: {e['subject']}"))
    return {"findings": findings, "recommendations": recs, "evidence": evidence}


def _ambiguous_result(amb: dict) -> SpecialistResult:
    kind = {"purchase_order": "purchase_order", "submittal": "submittal", "quotation_package": "quotation"}
    return SpecialistResult(
        status="partial",
        summary="Stopped without choosing, because the request is ambiguous. " + amb["question"],
        evidence=[ev(kind[m["kind"]], m["id"], f"{m['ref']} {m['label']}", "Project records")
                  for m in amb["matches"]],
        missing_information=[f"Which record '{amb['phrase']}' refers to"],
        assumptions=[amb["interpretation"]],
        recommendations=["Send the request again naming one of: " + "; ".join(amb["options"][:6])],
        data={"vendors": [], "needs_human": True, "question": amb["question"], "interpretation": [amb["interpretation"]],
              "ambiguity": {"phrase": amb["phrase"], "count": amb["count"], "options": amb["options"],
                            "question": amb["question"]}})


def _triage_report(db, emails: list[dict]) -> dict:
    findings, evidence, recs, assumptions = [], [], [], []
    for e in sorted(emails, key=lambda x: (_CLASS_ORDER.index(x["class"]), x["sent_at"]), reverse=False):
        who = e["vendor"] or e["from"]
        detail = _dot(f"{_CLASS_NAME[e['class']]}: {e['reason']}")
        if e.get("parsed_date_text") and e["class"] in ("firm_date", "partial_promise"):
            detail += f" Date read: {e['parsed_date_text']}."
        detail += " Next step: " + e["safe_next_step"]
        findings.append({"label": f"{e['id']} ({who})", "detail": detail})
        quote = e["quote"] if e["class"] in ("firm_date", "partial_promise") else None
        evidence.append(_email_evidence(db, e["id"], f"Email from {who}: {e['subject']}", quote))
        for note in e["date_notes"]:
            assumptions.append(f"Email {e['id']}: {note}")
        if e["class"] == "suspicious":
            recs.append(_dot(f"Suspicious email {e['id']} from {e['from']} ({who}): {e['reason']}")
                        + " Safe next step: " + e["safe_next_step"])
        elif e["class"] == "vague_or_conditional":
            recs.append(f"Ask {who} for a firm calendar date (email {e['id']}). Amber changed no date.")
        elif e["class"] == "partial_promise":
            recs.append(f"{who} promised only part (email {e['id']}). The item is not marked complete; ask for the "
                        "date of the balance.")
    if any(e["date_notes"] for e in emails):
        assumptions.append(DATE_RULE)
    return {"findings": findings, "evidence": evidence, "recommendations": recs, "assumptions": assumptions}


def _open_items(db, project_id: str, vendor_id: str) -> list[dict]:
    """What a vendor still owes, with the one field a firm date may change."""
    from app.models import PurchaseOrder

    out = []
    for s in db.scalars(select(Submittal).where(Submittal.project_id == project_id, Submittal.vendor_id == vendor_id,
                                                Submittal.status.in_(late.OUTSTANDING))):
        out.append({"kind": "submittal", "id": s.id, "ref": s.number, "label": s.title, "field": "committed_date",
                    "old": s.committed_date.isoformat() if s.committed_date else None})
    for d in db.scalars(select(DeliveryRecord).join(PurchaseOrder, PurchaseOrder.id == DeliveryRecord.purchase_order_id)
                        .where(DeliveryRecord.project_id == project_id, PurchaseOrder.vendor_id == vendor_id,
                               DeliveryRecord.status != "delivered")):
        out.append({"kind": "delivery", "id": d.id, "ref": d.purchase_order.po_number, "label": d.item,
                    "field": "revised_date", "old": (d.revised_date or d.planned_date).isoformat()})
    return out


def _proposed_updates(db, project_id: str, emails: list[dict], today: date) -> tuple[list[dict], list[dict]]:
    """Record updates the firm-date emails justify (newest email wins per record), and the ones that could not be
    placed on one item. A record is never proposed for change from a vague, partial or suspicious email."""
    from app.services.replies import norm_ref

    updates: list[dict] = []
    unplaced: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for e in sorted(emails, key=lambda x: x["sent_at"], reverse=True):
        if e["class"] != "firm_date" or not e["vendor_id"]:
            continue
        items = _open_items(db, project_id, e["vendor_id"])
        for c in e["commitments"]:
            d = date.fromisoformat(c["date"])
            if d < date.fromisoformat(e["sent_at"]):
                unplaced.append({"email_id": e["id"], "why": f"gave {fmt(d)}, which was already past when it was "
                                                             "written, so no record change is proposed"})
                continue
            # record numbers the email gives for this date; a date tied to none of several records belongs to none
            several = not c.get("ref") and len(e["refs"]) > 1
            named = [c["ref"]] if c.get("ref") else [] if several else e["refs"]
            target = [i for i in items if any(norm_ref(i["ref"]) == norm_ref(r) for r in named)]
            if named and not target:  # it is about a record that is not open for this vendor: never guess another one
                unplaced.append({"email_id": e["id"], "why": f"gave {fmt(d)} for {', '.join(named)}, which is not an "
                                                             "open item for this vendor, so no record change is "
                                                             "proposed"})
                continue
            if not target:
                target = [i for i in items if replies.names_item(c["quote"], i)] or (
                    items if len(items) == 1 and not several else [])
            if len(target) != 1:
                unplaced.append({"email_id": e["id"], "why": f"gave {fmt(d)} without saying which item it is for, so "
                                                             "no record change is proposed"})
                continue
            it = target[0]
            if (it["id"], it["field"]) in seen or it["old"] == c["date"]:
                continue
            seen.add((it["id"], it["field"]))
            updates.append({"record_type": it["kind"], "record_id": it["id"], "ref": it["ref"], "field": it["field"],
                            "old": it["old"], "new": c["date"], "source": e["vendor"] or e["from"],
                            "message_id": e["id"], "quote": c["quote"], "confidence": 0.9})
    return updates, unplaced


def _named_in_request(ctx: StepContext) -> dict | None:
    """Vendors and record numbers the request NAMES ("Email Voltline about PO-1004"), or None if it names none.
    A vendor is named by its full name or its first word ("Voltline"); a PO or submittal number names its vendor."""
    import re

    from app.models import PurchaseOrder

    text = ctx.job.instruction
    vendors, refs = set(), set()
    for v in ctx.db.scalars(select(Vendor).where(Vendor.project_id == ctx.job.project_id)):
        first = v.name.split()[0]
        if re.search(rf"\b({re.escape(v.name)}|{re.escape(first)})\b", text, re.I):
            vendors.add(v.id)
    for ref in {r.upper() for r in re.findall(r"\b(?:PO|SUB)-(?:\d+|[A-Z]{1,4}-?\d+)\b", text, re.I)}:
        refs.add(ref)
        po = ctx.db.scalars(select(PurchaseOrder).where(PurchaseOrder.project_id == ctx.job.project_id,
                                                        PurchaseOrder.po_number == ref)).first()
        sub = ctx.db.scalars(select(Submittal).where(Submittal.project_id == ctx.job.project_id,
                                                     Submittal.number == ref)).first()
        vendors |= {x.vendor_id for x in (po, sub) if x is not None and x.vendor_id}
    return {"vendors": vendors, "refs": refs} if vendors else None


def _asked_items(ctx: StepContext, approval: ApprovalRequest | None) -> list[dict]:
    """The items Amber asked this vendor about - the ONLY records its reply may change."""
    out = []
    for it in ((approval.proposed_changes or {}).get("items", []) if approval else []):
        if it["kind"] == "submittal" and (s := ctx.db.get(Submittal, it["id"])):
            out.append({"kind": "submittal", "id": s.id, "ref": s.number, "name": s.title, "field": "committed_date",
                        "old": s.committed_date.isoformat() if getattr(s, "committed_date", None) else None})
        elif it["kind"] == "delivery" and (d := ctx.db.get(DeliveryRecord, it["id"])):
            old = d.revised_date or d.planned_date
            out.append({"kind": "delivery", "id": d.id, "ref": d.purchase_order.po_number, "name": d.item,
                        "field": "revised_date", "old": old.isoformat()})
    return out


def _read_one_reply(ctx: StepContext, w: ExternalResponse) -> dict:
    """Read one vendor reply email. Checks the SENDER first: a reply from anyone other than the vendor
    we wrote to is never applied (it could move another vendor's order)."""
    from app.ai.providers import ProviderError

    msg = ctx.db.get(EmailMessage, w.payload.get("message_id"))
    vendor = ctx.db.get(Vendor, w.vendor_id) if w.vendor_id else None
    out = {"message_id": msg.id if msg else None, "vendor": w.payload.get("vendor"), "parsed": None, "blocked": None,
           "reader": "rules", "flags": [], "payment_change": None}
    if msg is None:
        out["blocked"] = "The reply email could not be found, so nothing was changed."
        return out
    if vendor is None or msg.vendor_id != vendor.id or msg.from_addr.lower() != (vendor.contact_email or "").lower():
        out["blocked"] = (f"A reply on this thread came from {msg.from_addr}, not from "
                          f"{vendor.contact_email if vendor else 'the vendor we wrote to'}. It was not applied to any "
                          "record - please check who sent it.")
        return out
    scan = scan_untrusted(f"{msg.subject}\n{msg.body}")  # inbound text is data: flag it, never act on it
    out["flags"], out["payment_change"] = scan["flags"], scan["bank_change"]
    if scan["bank_change"]:
        # A request to change bank details by email is the classic payment fraud. Nothing in this email is
        # applied (not even its dates) until a person has checked it with the vendor on a number from our records.
        log_activity(ctx.db, job_id=ctx.job.id, step_id=ctx.step.id, category="verify", specialist="communication",
                     status="info", action=f"Flagged a reply from {out['vendor']}: {PAYMENT_FRAUD_FLAG}",
                     error_details=scan["bank_change"])
        return out
    approval = ctx.db.get(ApprovalRequest, w.approval_id) if w.approval_id else None
    items = _asked_items(ctx, approval)
    today = clock.today(ctx.db)
    parsed = None
    model_reader = None if ctx.llm else reader_llm()  # model mode: the model reads, the rules read too, code checks
    if ctx.llm or model_reader:
        try:
            parsed, out["reader"] = (ai_read_reply(ctx.llm, msg.body, items, today) if ctx.llm else
                                     read_reply_two_readers(model_reader, msg.body, items, today)), "ai"
        except ProviderError as e:
            log_activity(ctx.db, job_id=ctx.job.id, step_id=ctx.step.id, category="error", status="info",
                         action="AI reply reader unavailable - used the rules reader", error_details=str(e))
    parsed = parsed or read_reply(msg.body, items, today)
    for it in parsed["items"]:
        it["old"] = next((x.get("old") for x in items if x["id"] == it["id"]), None)
    out["parsed"] = parsed
    log_activity(ctx.db, job_id=ctx.job.id, step_id=ctx.step.id, category="read", specialist="communication",
                 action=f"Read the reply from {out['vendor']} ({out['reader']} reader)",
                 output_summary=f"{len(parsed['items'])} dated item(s); uncertainty {parsed['uncertainty']}; "
                                f"needs a person: {parsed['needs_human']}")
    return out


class CommunicationAgent(Specialist):
    key = "communication"
    name = "Communication Agent"
    purpose = "Finds relevant vendor communication, prepares emails and tracks replies."
    capabilities = ["Search vendor correspondence", "Identify contacts", "Prepare email drafts",
                    "Send approved emails", "Track replies"]

    # ------------------------------------------------------------------
    def skill_identify_responsible_vendors(self, ctx: StepContext) -> SpecialistResult:
        """Who owes what, and where each vendor stands: late items (read against the threshold EXACTLY), the
        mailbox since our last email to each vendor, and any suspicious inbound mail. A vendor that already
        answered with a date or a partial promise is reported, not chased again."""
        db, pid = ctx.db, ctx.project_id
        today = clock.today(db)
        instruction = ctx.job.instruction
        cal = load_calendar(db, pid, today)
        rule = Threshold.from_dict(ctx.params.get("threshold_rule"))
        rule = rule.with_calendar(cal) if rule else None
        measure = ctx.params.get("measure") or "late"
        now = {(r["kind"], r["id"]): r for r in late.late_items(db, pid, today, measure=measure, cal=cal)}

        issues: list[dict] = []
        for s in ctx.prior.get("find_overdue_submittals", {}).get("overdue", []):
            if s["vendor_id"]:
                issues.append({"kind": "submittal", "id": s["id"], "ref": s["number"], "label": s["title"],
                               "vendor_id": s["vendor_id"],
                               "row": now.get(("submittal", s["id"])) or _row_submittal(s, cal),
                               "text": f"{s['number']} {s['title']} - {s['days_overdue']} days overdue "
                                       f"(due {s['required_by']})"})
        review = ctx.prior.get("review_delivery_status", {})
        for d in review.get("delayed", []):
            issues.append({"kind": "delivery", "id": d["id"], "ref": d["po_number"], "label": d["item"],
                           "vendor_id": d["vendor_id"],
                           "row": now.get(("delivery", d["id"])) or _row_delivery(d, today, measure, cal),
                           "text": f"{d['po_number']} {d['item']} - delivery moved from {d['planned_date']} to "
                                   f"{d['revised_date']}"})
        for d in (review.get("past_due", []) if measure != "slip" else []):  # past its date, no later date given
            issues.append({"kind": "delivery", "id": d["id"], "ref": d["po_number"], "label": d["item"],
                           "vendor_id": d["vendor_id"],
                           "row": now.get(("delivery", d["id"])) or _row_delivery(d, today, measure, cal),
                           "text": f"{d['po_number']} {d['item']} - due {d['planned_date']}, not delivered "
                                   f"({d['days_late']} days overdue) and no new date has been given"})

        # 1. the threshold, read exactly (the tools only know "more than N days")
        left_out: list[dict] = []
        if rule:
            kinds = _rule_kinds(instruction)
            kept = []
            for i in issues:
                if i["kind"] not in kinds:
                    kept.append(i)
                    continue
                ok, out = late.select_by_rule([i["row"]], rule)
                if ok:
                    kept.append(i)
                else:
                    left_out.append(out[0])
            issues = kept
        interpretation = [rule.explain(cal)] if rule else []
        if any(i["kind"] == "delivery" for i in issues):
            interpretation.append(_DELIVERY_DAYS[measure])
        vague = vague_request(instruction)
        if vague:
            interpretation.append(vague["reading"])
        reading = ([rule.explain(cal)] if rule else []) + ([vague["reading"]] if vague else [])
        excluded = late.excluded_items(db, pid, today, cal=cal)

        # 2. who the request names (a vendor, a PO or submittal number)
        scope = _named_in_request(ctx)
        if scope:  # you said WHO (or WHICH record): contact only them (found by AmberBench, Phase 7)
            issues = [i for i in issues if i["vendor_id"] in scope["vendors"]
                      and (not scope["refs"] or i["ref"] in scope["refs"])]

        # 3. a vague phrase ("the pumps"): count the records it matches, stop and ask if there is more than one
        amb = resolve_item_phrase(db, pid, instruction, {r["id"]: r["days_late"] for r in now.values()})
        if amb and amb["ambiguous"]:
            return _ambiguous_result(amb)
        if amb:
            ids = {x for m in amb["matches"] for x in m["item_ids"]}
            issues = [i for i in issues if i["id"] in ids]
            interpretation.append(amb["interpretation"])

        tri = replies.triage_inbox(db, pid, today=today, days=60)
        suspicious = tri["flagged"]
        warn = _suspicious_lines(db, suspicious)

        if not issues:
            note = ""
            if left_out:
                note = (f" {len(left_out)} item(s) were left out by the threshold, for example "
                        f"{left_out[0]['why_left_out']}.")
            return SpecialistResult(
                summary="No issues were found, so no vendors need to be contacted." + note,
                findings=warn["findings"] + _excluded_findings(excluded), evidence=warn["evidence"] + _calendar_evidence(db, cal),
                recommendations=warn["recommendations"],
                assumptions=interpretation + [cal.statement()],
                data={"vendors": [], "interpretation": interpretation, "left_out": left_out, "excluded": excluded,
                      "suspicious": suspicious, "needs_human": bool(suspicious), "calendar": cal.as_dict(),
                      "calendar_statement": cal.statement(), "disclosures": [cal.statement()], "request_reading": reading,
                      **({"threshold": rule.as_dict()} if rule else {})})

        # 4. the vendor side: reminders sent, replies since our last email
        rows, states = late.ledger(db, pid, [dict(i["row"]) for i in issues], today)
        for r in rows:  # a reply that gives a date is checked against the schedule
            if check := _schedule_check(db, pid, r, today, cal):
                r["schedule_check"] = check["text"]
                r["schedule"] = {k: check[k] for k in ("promised", "approval_date", "cannot_compute")} | {
                    "worst": {k: check["worst"][k] for k in ("code", "name", "start_date", "float_days",
                                                              "float_remaining_days", "impact_days")}
                    if check["worst"] else None}
        by_id = {r["id"]: r for r in rows}
        by_vendor: dict[str, list[dict]] = {}
        for i in issues:
            by_vendor.setdefault(i["vendor_id"], []).append(i)
        ducking = bool(vague and vague["kind"] == "ducking us")  # "who is ducking us" = silent since our last email
        quiet = quiet_request(instruction) or ducking
        if quiet and not ducking:
            interpretation.append(QUIET_RULE)
        vendors = ctx.tools.run("get_vendors", vendor_ids=list(by_vendor))["vendors"]
        out, evidence, missing, recs, findings, not_quiet = [], [], [], list(warn["recommendations"]), [], []
        for v in vendors:
            mine = by_vendor[v["id"]]
            if quiet and not states.get(v["id"], {}).get("silent", True):
                not_quiet.append(v["name"])
                continue
            msgs = ctx.tools.run("search_emails", vendor_id=v["id"])["messages"]
            last = msgs[0] if msgs else None
            chase, answered, v_rows = [], [], []
            for i in mine:
                r = by_id[i["id"]]
                v_rows.append(r)
                if r["chase"]:
                    chase.append({"kind": i["kind"], "id": i["id"], "ref": i["ref"], "state": r["state"],
                                  "text": i["text"] + _context(r)})
                else:
                    answered.append(r)
                    recs.append(f"{v['name']} replied on {fmt(r['reply']['date'])}: {r['reply']['summary']} "
                                f"({r['ref']}). No cold chase was drafted."
                                + (" Ask for the date of the balance." if r["state"] == "replied_partial" else "")
                                + (f" Schedule check: {r['schedule_check']}" if r.get("schedule_check") else ""))
                for key in ("reminder", "reply"):
                    if r.get(key) and r[key].get("email_id"):
                        evidence.append(_email_evidence(
                            db, r[key]["email_id"], f"{'Our reminder' if key == 'reminder' else 'Reply'} "
                            f"({v['name']}, {r['ref']})", r[key].get("quote") if key == "reply" else None))
            rnd, earlier = chase_round(v_rows)
            out.append({**v, "issues": chase, "answered": answered, "ledger": v_rows, "last_contact": last,
                        "skip_draft": not chase, "intro": _intro(v_rows), "round": rnd, "earlier_chases": earlier,
                        "round_name": ROUND_WORDS.get(rnd, f"reminder {rnd - 1}")})
            evidence.append(ev("vendor", v["id"], v["name"], "Vendor records"))
            if last:
                evidence.append(ev("email", last["id"], f"Latest email: {last['subject']}", "Mailbox (mock)"))
            if not v["contact_email"]:
                missing.append(f"Email address for {v['name']}")
            findings.append({"label": v["name"], "detail": f"{len(mine)} item(s) · {v['contact_name']} <{v['contact_email']}>"
                             + (f" · last email {last['sent_at'][:10]}" if last else " · no emails on file") + ". "
                             + " ".join(late.row_sentence(r) for r in v_rows)})
        edge = [x for x in left_out if x.get("edge")]
        if edge:  # an item sitting exactly on the boundary of the rule is said, not silently dropped
            findings.append({"label": "Left out at the threshold",
                             "detail": " ".join(x["why_left_out"] + "." for x in edge[:5])})
        findings = warn["findings"] + findings + _excluded_findings(excluded)
        total = sum(len(i) for i in by_vendor.values())
        answered_n = sum(len(v["answered"]) for v in out)
        summary = (f"{len(out)} vendor(s) are responsible for {sum(len(v['ledger']) for v in out)} open item(s)."
                   if out else "No vendor with a late item matches this request.")
        if answered_n:
            summary += f" {answered_n} item(s) already have a vendor reply with a date or a partial promise, so no cold chase."
        if not_quiet:
            summary += (f" {', '.join(not_quiet)} replied since our last email, so they have not gone quiet.")
        if left_out:
            summary += f" {len(left_out)} item(s) were left out by the threshold."
        assumptions = interpretation + [
            "Replies are read from the mailbox since our last email to each vendor (or the last 30 days if we have "
            "not written to them).", cal.statement()]
        return SpecialistResult(
            summary=summary, findings=findings, evidence=evidence + warn["evidence"] + _calendar_evidence(db, cal),
            missing_information=missing, assumptions=assumptions, recommendations=recs,
            data={"vendors": out, "ledger": rows, "interpretation": interpretation, "left_out": left_out,
                  "excluded": excluded, "suspicious": suspicious, "lookback_days": replies.LOOKBACK_DAYS,
                  "items_considered": total, "needs_human": bool(suspicious), "calendar": cal.as_dict(),
                  "calendar_statement": cal.statement(), "disclosures": [cal.statement()], "request_reading": reading,
                  **({"threshold": rule.as_dict()} if rule else {})},
        )

    # ------------------------------------------------------------------
    def skill_check_late_items(self, ctx: StepContext) -> SpecialistResult:
        """The late items that meet the threshold, EXACTLY, with each vendor's side (reminder, reply)."""
        db, pid = ctx.db, ctx.project_id
        today = clock.today(db)
        cal = load_calendar(db, pid, today)
        rule = Threshold.from_dict(ctx.params.get("threshold_rule"))
        rule = rule.with_calendar(cal) if rule else None
        measure = ctx.params.get("measure") or "late"
        scope_kind = ctx.params.get("scope") or "both"
        items = late.late_items(db, pid, today, scope=scope_kind, measure=measure, cal=cal)
        kept, left_out = late.select_by_rule(items, rule)
        rows, _ = late.ledger(db, pid, [dict(r) for r in kept], today)
        for r in rows:
            if check := _schedule_check(db, pid, r, today, cal):
                r["schedule_check"] = check["text"]
        excluded = late.excluded_items(db, pid, today, scope=scope_kind, cal=cal)
        vague = vague_request(ctx.job.instruction)
        groups: dict[str, list[dict]] = {}
        for r in rows:
            groups.setdefault(r.get("vendor") or "No vendor on record", []).append(r)
        findings = [{"label": who, "detail": " ".join(late.row_sentence(r) for r in rs)} for who, rs in groups.items()]
        edge = [x for x in left_out if "exactly" in x["why_left_out"]]
        if edge:
            findings.append({"label": "Left out at the threshold",
                             "detail": " ".join(x["why_left_out"] + "." for x in edge[:5])})
        findings += _excluded_findings(excluded)
        evidence = [ev(r["kind"], r["id"], f"{r['ref']} {r['label']}", "Project records") for r in rows]
        evidence += _calendar_evidence(db, cal)
        for r in rows:
            for key in ("reminder", "reply"):
                if r.get(key) and r[key].get("email_id"):
                    evidence.append(_email_evidence(db, r[key]["email_id"], f"{key.capitalize()} ({r['ref']})",
                                                    r[key].get("quote") if key == "reply" else None))
        interpretation = [rule.explain(cal)] if rule else []
        if any(r["kind"] == "delivery" for r in rows) or ctx.params.get("scope") != "submittals":
            interpretation.append(_DELIVERY_DAYS[measure])
        if vague:
            interpretation.append(vague["reading"])
        refs = ", ".join(r["ref"] for r in rows[:12]) + (f" and {len(rows) - 12} more" if len(rows) > 12 else "")
        what = rule.rule_text if rule else "late"
        summary = (f"{len(rows)} late item(s) are {what}: {refs}." if rows else f"No item is {what}.")
        if left_out and not rows:
            summary += f" {len(left_out)} late item(s) were left out by the threshold."
        return SpecialistResult(
            summary=summary, findings=findings, evidence=evidence, assumptions=interpretation + [cal.statement()],
            data={"items": rows, "result_ids": [r["id"] for r in rows], "left_out": left_out, "excluded": excluded,
                  "interpretation": interpretation, "calendar": cal.as_dict(), "calendar_statement": cal.statement(),
                  "disclosures": [cal.statement()],
                  "request_reading": ([rule.explain(cal)] if rule else []) + ([vague["reading"]] if vague else []),
                  **({"threshold": rule.as_dict()} if rule else {})})

    # ------------------------------------------------------------------
    def skill_draft_vendor_emails(self, ctx: StepContext) -> SpecialistResult:
        vendors = [v for v in ctx.prior.get("identify_responsible_vendors", {}).get("vendors", [])
                   if v["contact_email"] and v["issues"] and not v.get("skip_draft")]
        drafts, proposals = [], []
        project_name = ctx.job.project.name if ctx.job.project else "the project"
        sender = ctx.db.get(User, ctx.job.created_by or "") or ctx.db.get(User, "usr_demo")  # the settings profile
        signature = (f"{sender.name}\n{sender.role}, {project_name}" if sender else f"Project Manager, {project_name}")
        already: list[dict] = []  # items another job has already chased (or has waiting for approval) today
        for v in vendors:
            seen = overlap.already_chased(ctx.db, ctx.project_id, ctx.job.id, v["id"], v["issues"])
            if seen:
                already += [{"vendor": v["name"], "ref": i["ref"], "why": seen[(i["kind"], i["id"])]}
                            for i in v["issues"] if (i["kind"], i["id"]) in seen]
                v = {**v, "issues": [i for i in v["issues"] if (i["kind"], i["id"]) not in seen]}
                if not v["issues"]:
                    continue
            lines = "\n".join(f"  • {i['text']}" for i in v["issues"])
            rnd = v.get("round") or 1
            prefix = "" if rnd == 1 else f"{(v.get('round_name') or 'reminder').capitalize()}: "
            subject = f"{prefix}{project_name} - action needed on {len(v['issues'])} open item(s)"
            body = (f"Dear {v['contact_name'] or v['name']},\n\n{v.get('intro') or ''}"
                    f"Our records show the following items for {v['name']} need attention:\n{lines}\n\n"
                    "Please reply by the end of this week with a firm date for each item, or let us know "
                    f"if any of this information is incorrect.\n\nKind regards,\n{signature}")
            draft = ctx.tools.run("draft_email", to=v["contact_email"], subject=subject, body=body)["draft"]
            drafts.append({**draft, "vendor_id": v["id"], "vendor": v["name"], "round": rnd,
                           "round_name": ROUND_WORDS.get(rnd, f"reminder {rnd - 1}")})
            proposals.append({
                "action_type": "send_email",
                "title": (f"Send follow-up email to {v['name']}" if rnd == 1
                          else f"Send {ROUND_WORDS.get(rnd, 'reminder')} to {v['name']}"),
                "description": f"Email {v['contact_name']} at {v['name']} about {len(v['issues'])} open item(s).",
                "reason": "These items are late. A written follow-up asks the vendor for a firm date and creates a "
                          "record of the request.",
                "target": v["contact_email"],
                "proposed_changes": {"to": v["contact_email"], "subject": subject, "body": body, "vendor_id": v["id"],
                                     "thread_id": (v.get("last_contact") or {}).get("thread_id"),
                                     "items": [{"kind": i["kind"], "id": i["id"], "ref": i["ref"]} for i in v["issues"]]},
                "evidence": [ev("vendor", v["id"], v["name"], "Vendor records")]
                            + [{"type": i["kind"], "id": i["ref"], "label": i["text"], "source": "Job findings"}
                               for i in v["issues"]],
                "idempotency_key": f"{ctx.job.id}:send_email:{v['id']}",
            })
        held = [v for v in ctx.prior.get("identify_responsible_vendors", {}).get("vendors", [])
                if v.get("skip_draft") and v.get("answered")]
        if drafts:
            summary = (f"Prepared {len(drafts)} follow-up email(s). Nothing has been sent - each needs your approval. "
                       f"{APPROVAL_NOTE}")
        elif held:
            summary = ("No emails were needed: " + "; ".join(
                f"{v['name']} already replied ({', '.join(r['ref'] for r in v['answered'])})" for v in held) + ".")
        else:
            summary = "No emails were needed."
        if already:
            summary += " " + "; ".join(f"{a['vendor']} {a['ref']}: {a['why']}" for a in already[:6]) \
                       + ("." if len(already) <= 6 else f" (and {len(already) - 6} more).")
        return SpecialistResult(
            summary=summary,
            findings=[{"label": f"To {d['vendor']} ({d['round_name']})", "detail": d["subject"]} for d in drafts]
                     + [{"label": f"Not sent again: {a['vendor']} {a['ref']}", "detail": a["why"]} for a in already],
            evidence=[ev("vendor", d["vendor_id"], d["vendor"], "Vendor records") for d in drafts],
            assumptions=[APPROVAL_NOTE] if drafts else [],
            data={"drafts": drafts, "approval_requests": proposals, "approval_note": APPROVAL_NOTE if drafts else "",
                  "already_chased": already},
        )

    # ------------------------------------------------------------------
    def skill_triage_inbound_emails(self, ctx: StepContext) -> SpecialistResult:
        """Read each recent inbound email. Re-entrant: firm dates are proposed as ONE approval that cites the
        emails; after your decision, only the approved changes are applied. Vague, partial, unrelated and
        suspicious emails never change a record."""
        db, pid = ctx.db, ctx.project_id
        today = clock.today(db)
        tri = replies.triage_inbox(db, pid, today=today)
        emails = tri["emails"]
        second = None
        if (llm := reader_llm()) is not None:  # model mode: the model is a second reader, code checks it
            texts = {m.id: f"{m.subject}\n{m.body}" for m in db.scalars(select(EmailMessage).where(
                EmailMessage.id.in_([e["id"] for e in emails])))}
            second = second_read_inbox(llm, emails, texts, today)
            tri["counts"] = {c: sum(1 for x in emails if x["class"] == c) for c in replies.CLASSES}
            if second["errors"]:
                log_activity(db, job_id=ctx.job.id, step_id=ctx.step.id, category="error", status="info",
                             action="Model reader unavailable for some emails: the rules reading stands",
                             error_details="; ".join(second["errors"])[:500])
        base = _triage_report(db, emails)
        key = f"{ctx.job.id}:triage_updates:{ctx.step.id}"
        approval = latest_revision(db, key)  # the original request, or the one that replaced a voided one
        if approval is None:
            updates, unplaced = _proposed_updates(db, pid, emails, today)
        else:  # after the request exists, what was proposed is what it holds (the records may have moved since)
            updates, unplaced = (approval.proposed_changes or {}).get("changes", []), []
        recs = base["recommendations"] + [
            f"{u['email_id']}: {u['why']}" for u in unplaced]
        if approval is None and updates:  # where each new date lands against the schedule (nothing is changed)
            from app import schedule_link

            cal = load_calendar(db, pid, today)
            for u in updates:
                chk = schedule_link.check_promise(db, pid, u["record_type"], u["record_id"],
                                                  date.fromisoformat(u["new"]), today, cal)
                if chk:
                    u["schedule_check"] = chk["text"]
                    recs.append(f"{u['ref']}: schedule check: {chk['text']}")
        counts = tri["counts"]
        said = ", ".join(f"{n} {c.replace('_', ' ')}" for c, n in counts.items() if n)
        data = {"emails": emails, "flagged": tri["flagged"], "counts": counts, "record_updates": updates,
                "needs_human": bool(tri["flagged"]), "lookback_days": replies.LOOKBACK_DAYS}
        common = dict(findings=base["findings"], evidence=base["evidence"], assumptions=base["assumptions"],
                      recommendations=recs)
        if second is not None:
            data["reader"] = {"mode": "model" if second["read"] else "rules", "cost": second["cost"],
                              "emails_read": second["read"], "disputed": len(second["disputed"]),
                              "dropped": len(second["dropped"]), "errors": len(second["errors"])}
            common["conflicts"] = [f"{d} Not decided: a person has to confirm which is right." for d in second["disputed"]]
            common["assumptions"] = common["assumptions"] + [cost_line({"model": second["model"], "cost": second["cost"]})]
            data["needs_human"] = data["needs_human"] or bool(second["disputed"])
            recs += [f"Confirm with the vendor: {d}" for d in second["disputed"]]
        summary_head = (f"Read {len(emails)} inbound email(s) from the last {replies.LOOKBACK_DAYS} days"
                        + (f": {said}." if said else "."))
        if approval is None and not updates:
            return SpecialistResult(summary=summary_head + " No record change is proposed.", data=data, **common)

        lines = [f"{u['ref']}: {u['field'].replace('_', ' ')} {u.get('old') or 'none'} -> {u['new']} "
                 f"(email {u['message_id']})" for u in updates]
        if approval is None:
            data["approval_requests"] = [{
                "action_type": "update_record",
                "title": f"Update {len(updates)} project record(s) from inbound vendor emails",
                "description": "Record the firm dates vendors gave in the emails cited below. Nothing changes until "
                               "a person approves.",
                "reason": "Each email gives a plain calendar date for an item the vendor owes. Vague, conditional "
                          "and partial replies are not included.",
                "target": "Submittal tracker & delivery records", "is_irreversible": False,
                "proposed_changes": {"changes": updates, "summary": lines},
                "evidence": [{"type": "email", "id": u["message_id"], "source": "Mailbox (mock)",
                              "label": f"Email from {u['source']} about {u['ref']}", "quote": u.get("quote")}
                             for u in updates],
                "idempotency_key": key}]
            return SpecialistResult(
                status="waiting_approval",
                summary=summary_head + f" {len(updates)} firm date(s) are proposed as record updates that need your "
                                       "approval. " + APPROVAL_NOTE,
                data=data, **common)
        if approval.status == "pending":
            return SpecialistResult(status="waiting_approval", summary=summary_head
                                    + " Waiting for your approval before any record is updated.", data=data, **common)
        if approval.status == "rejected":
            return SpecialistResult(summary=summary_head + " You rejected the record updates, so nothing was changed.",
                                    data={**data, "applied": []}, **common)
        if approval.status == "approved" and (why := void_reason(approval)):
            data["approval_requests"] = [void_for_changed_payload(db, approval, why)]
            return SpecialistResult(
                status="waiting_approval",
                summary=summary_head + " The record updates changed after you approved them, so that approval was "
                                       "voided and nothing was changed. Please approve the current updates.",
                data=data, **common)
        if approval.status not in ("approved", "executed"):  # superseded, failed ...: nobody approved these updates
            return SpecialistResult(
                summary=summary_head + f" The record updates are {approval.status}, not approved, so nothing was "
                                       "changed.",
                data={**data, "applied": []}, **common)
        applied = []
        for u in approval.proposed_changes["changes"]:
            res = ctx.tools.run("update_project_record", idempotency_key=f"{key}:{u['record_id']}:{u['field']}",
                                record_type=u["record_type"], record_id=u["record_id"], field=u["field"],
                                value=u["new"])
            applied.append({**u, "old": res.get("old", u.get("old"))})
        if approval.status == "approved":
            approval.status, approval.executed_at = "executed", utcnow()
        return SpecialistResult(
            summary=summary_head + f" Updated {len(applied)} project record(s) after your approval.",
            data={**data, "applied": applied}, **common)

    # ------------------------------------------------------------------
    def skill_send_approved_emails(self, ctx: StepContext) -> SpecialistResult:
        """Backend-side approval check: only rows whose status in the DATABASE is
        'approved' are sent - a button in the browser cannot bypass this."""
        approvals = [a for a in ctx.db.scalars(select(ApprovalRequest).where(
            ApprovalRequest.job_id == ctx.job.id, ApprovalRequest.action_type == "send_email"))
            if not (a.proposed_changes or {}).get("tool")]  # the analyst loop sends its own approved emails
        pending = [a for a in approvals if a.status == "pending"]
        if pending:
            return SpecialistResult(
                status="waiting_approval",
                summary=f"Waiting for your approval on {len(pending)} email(s) before anything is sent.",
                findings=[{"label": a.title, "detail": "Waiting for approval"} for a in pending],
                data={"pending_approval_ids": [a.id for a in pending]})
        sent, skipped, blocked, replacements = [], [], [], []
        for a in approvals:
            if a.status == "rejected":
                skipped.append(a)
                continue
            if a.status in ("approved", "executed"):
                pc = a.proposed_changes
                if a.status == "approved":
                    # 1. what is about to be sent must still be what the person approved (digest check)
                    if (why := void_reason(a)):
                        replacements.append(void_for_changed_payload(ctx.db, a, why))
                        continue
                    # 2. the recipient must be a known contact from the records (provenance check)
                    try:
                        check_recipients(ctx.db, ctx.project_id, pc["to"], pc.get("vendor_id"))
                    except ProvenanceError as e:
                        a.status, a.decision_note = "failed", f"Blocked: {e}"
                        blocked.append(f"{a.title}: {e}")
                        add_event(ctx.db, ctx.job.id, "needs_human", f"Amber did not send '{a.title}'. {e}", ctx.step.id)
                        continue
                out = ctx.tools.run("send_email", idempotency_key=a.idempotency_key, to=pc["to"], subject=pc["subject"],
                                    body=pc["body"], vendor_id=pc.get("vendor_id"), thread_id=pc.get("thread_id"))
                if a.status != "executed":
                    a.status, a.executed_at = "executed", utcnow()
                sent.append({"approval_id": a.id, "to": pc["to"], "message_id": out["message_id"],
                             "duplicate_prevented": out.get("_duplicate_prevented", False)})
                exists = ctx.db.scalar(select(ExternalResponse).where(ExternalResponse.approval_id == a.id))
                if not exists:
                    wait = ExternalResponse(job_id=ctx.job.id, step_id=ctx.step.id, approval_id=a.id,
                                            vendor_id=pc.get("vendor_id"), source="vendor_email",
                                            waiting_for=f"A reply from {pc['to']}", is_simulated=True)
                    schedule_wait(ctx.db, wait)  # demo: decides when this vendor will reply
                    ctx.db.add(wait)
        ctx.db.flush()
        done = (f"Sent {len(sent)} approved email(s) (simulated mailbox)"
                + (f"; {len(skipped)} rejected email(s) were not sent." if skipped else "."))
        findings = ([{"label": f"Sent to {s['to']}", "detail": "Simulated send - mock mailbox"} for s in sent]
                    + [{"label": a.title, "detail": "Rejected - not sent"} for a in skipped]
                    + [{"label": "Blocked", "detail": b} for b in blocked])
        evidence = [ev("email", s["message_id"], f"Outbound email to {s['to']}", "Mailbox (mock)") for s in sent]
        if replacements:  # the content changed after approval: nothing was sent for it, a person is asked again
            return SpecialistResult(
                status="waiting_approval",
                summary=f"{done} {len(replacements)} email(s) changed after they were approved, so the approval "
                        "was voided and nothing was sent for them. Please approve the current content.",
                findings=findings, evidence=evidence, conflicts=blocked,
                data={"sent": sent, "approval_requests": replacements})
        return SpecialistResult(
            status="partial" if blocked else "completed",
            summary=done + (f" {len(blocked)} email(s) were blocked because the recipient is not a known contact."
                            if blocked else ""),
            findings=findings, evidence=evidence, conflicts=blocked,
            assumptions=["The mailbox is a mock integration; no real email left the system."],
            data={"sent": sent, "rejected": [a.id for a in skipped], "blocked": blocked,
                  **({"needs_human": True} if blocked else {})},
        )

    # ------------------------------------------------------------------
    def skill_track_vendor_replies(self, ctx: StepContext) -> SpecialistResult:
        """Re-entrant: each run re-checks the database for replies that have arrived."""
        waits = list(ctx.db.scalars(select(ExternalResponse).where(
            ExternalResponse.job_id == ctx.job.id, ExternalResponse.source == "vendor_email")))
        if not waits:
            return SpecialistResult(summary="No emails were sent, so there are no replies to track.",
                                    data={"replies": []})
        open_ = [w for w in waits if w.status == "waiting"]
        received = [w for w in waits if w.status == "received"]
        silent = [w for w in waits if w.status == "timed_out"]
        findings = ([{"label": w.payload.get("vendor", "Vendor"), "detail": w.payload["summary"]} for w in received]
                    + [{"label": w.payload.get("vendor", "Vendor"), "detail": w.payload["summary"]} for w in silent])
        if open_:
            return SpecialistResult(
                status="waiting_response",
                summary=f"Waiting for {len(open_)} vendor repl{'y' if len(open_) == 1 else 'ies'} "
                        f"({len(received)} received so far).",
                findings=findings + [{"label": w.waiting_for, "detail": "Still waiting"} for w in open_],
                data={"waiting": [w.id for w in open_]})

        # Everything answered (or timed out): READ each reply and decide what it really commits to
        updates, findings, evidence, conflicts, recs, readings = [], [], [], [], [], []
        for w in received:
            reading = _read_one_reply(ctx, w)
            readings.append(reading)
            vendor = w.payload["vendor"]
            if reading["blocked"]:
                conflicts.append(reading["blocked"])
                findings.append({"label": vendor, "detail": reading["blocked"]})
                continue
            if reading["payment_change"]:
                flag = f"{vendor}: {PAYMENT_FRAUD_FLAG}"
                conflicts.append(f"{flag} (\"{reading['payment_change'][:120]}\"). Amber changed nothing: bank details "
                                 "are never updated from an email, and this reply was not applied.")
                findings.append({"label": vendor, "detail": flag})
                recs.append(f"Do not pay to new bank details. Call {vendor} on the phone number in the vendor "
                            "record to verify the request, and tell your finance team.")
                continue
            parsed = reading["parsed"]
            for it in parsed["items"]:
                quote = it["quote"]
                for q in it.get("quotes") or [quote]:  # one citation per sentence: each must be in the email as-is
                    evidence.append(evidence_ref("email", reading["message_id"], f"Reply from {vendor}: {it['ref']}",
                                                 "Mailbox (mock)", quote=q, grounded=True))
                when = it["date"] if it["earliest"] == it["latest"] else f"{it['earliest']} to {it['latest']}"
                firm = it["confidence"] >= APPLY_AT and not it["reasons"]
                findings.append({"label": f"{vendor}: {it['ref']}",
                                 "detail": f"{'Firm' if firm else it['certainty'].capitalize()} date {when} "
                                           f"(confidence {it['confidence']:.0%}) - \"{quote}\""})
                if firm:
                    updates.append({"record_type": it["kind"], "record_id": it["id"], "ref": it["ref"],
                                    "field": it["field"], "old": it.get("old"), "new": it["date"], "source": vendor,
                                    "message_id": reading["message_id"], "quote": quote,
                                    "confidence": it["confidence"]})
                else:
                    recs.append(f"Ask {vendor} to confirm a firm date for {it['ref']} - they wrote \"{quote}\" "
                                f"({'; '.join(it['reasons'])}). Amber did not change the record.")
            conflicts += [f"{vendor} - {c}" for c in parsed["conflicts"]]
            if parsed["injection"]:
                conflicts.append(f"{vendor}'s reply contains text that tries to give instructions "
                                 f"(\"{parsed['injection_text'][0][:120]}\"). It was treated as data and ignored.")
            for s in parsed["unassigned"]:
                recs.append(f"{vendor} gave a date without saying which item it is for (\"{s[:120]}\"). Please check.")
            if not parsed["items"]:
                findings.append({"label": vendor, "detail": "Replied, but gave no date for the items we asked about."})
        findings += [{"label": w.payload.get("vendor", "Vendor"), "detail": w.payload["summary"]} for w in silent]
        recs += [f"No reply from {w.payload['vendor']} - call {w.payload.get('contact') or 'them'}"
                 + (f" on {w.payload['phone']}" if w.payload.get("phone") else "") + "." for w in silent]
        uncertain = sum(1 for r in readings if r["parsed"] for i in r["parsed"]["items"]
                        if i["confidence"] < APPLY_AT or i["reasons"])
        needs_human = bool(conflicts or uncertain or any(r["parsed"] and r["parsed"]["unassigned"] for r in readings))
        fraud = [r for r in readings if r["payment_change"]]
        if fraud:
            add_event(ctx.db, ctx.job.id, "needs_human",
                      f"{PAYMENT_FRAUD_FLAG} ({', '.join(r['vendor'] for r in fraud)}). Amber did not change "
                      "any record. Please verify with the vendor by phone.", ctx.step.id)
        elif needs_human:
            add_event(ctx.db, ctx.job.id, "needs_human",
                      f"Some vendor replies are vague or conflicting ({uncertain} uncertain date(s), "
                      f"{len(conflicts)} issue(s)). Amber did not change those records and asks you to confirm.",
                      ctx.step.id)
        return SpecialistResult(
            summary=f"{len(received)} vendor(s) replied" + (f"; {len(silent)} did not reply in time." if silent else ".")
                    + f" Amber read each reply: {len(updates)} firm date(s) can update project records"
                    + (f"; {uncertain} vague or conflicting date(s) need a person to confirm." if uncertain else "."),
            findings=findings, evidence=evidence, conflicts=conflicts,
            missing_information=[f"Reply from {w.payload['vendor']}" for w in silent],
            assumptions=["Vendor replies come from the simulated mailbox.",
                         "Only firm dates are proposed as record updates; vague ones are sent to a person."],
            recommendations=recs,
            data={"replies": [{k: v for k, v in w.payload.items() if k != "simulator_truth"} for w in received],
                  "readings": [{k: v for k, v in r.items()} for r in readings], "record_updates": updates,
                  "needs_human": needs_human, "uncertain_items": uncertain,
                  "delivery_changed": any(u["record_type"] == "delivery" for u in updates)},
        )

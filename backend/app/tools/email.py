"""Email tools - a MOCK mailbox (no real email server is connected).

`send_email` is an EXTERNAL action: it requires an idempotency key and is only
ever called by the engine after a human approved it. Sent messages are stored
with is_simulated=True and every log entry is labelled "Simulated".
"""
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import EmailMessage
from app.models.common import utcnow
from app.services.replies import refs_in
from app.safety import check_recipients, scan_untrusted
from app.tools.runner import tool

PM_ADDRESS = "pm@demo.ambercomputer.local"


@tool("search_emails", "Search vendor correspondence in the mailbox", "email", is_simulated=True)
def search_emails(db: Session, project_id: str, vendor_id: str | None = None, query: str | None = None,
                  direction: str | None = None) -> dict:
    """`direction` ("inbound" | "outbound") narrows to what the vendor sent us or what we sent them. Every row lists the
    record numbers its text names (`refs`), so a reply can be matched to the item it is about."""
    if direction not in (None, "inbound", "outbound"):
        raise ValueError("bad_direction: direction must be 'inbound' or 'outbound'")
    stmt = select(EmailMessage).where(EmailMessage.project_id == project_id)
    if vendor_id:
        stmt = stmt.where(EmailMessage.vendor_id == vendor_id)
    if direction:
        stmt = stmt.where(EmailMessage.direction == direction)
    if query:
        stmt = stmt.where(or_(EmailMessage.subject.ilike(f"%{query}%"), EmailMessage.body.ilike(f"%{query}%")))
    msgs = []
    for m in db.scalars(stmt.order_by(EmailMessage.sent_at.desc())):
        row = {"id": m.id, "thread_id": m.thread_id, "direction": m.direction, "from": m.from_addr, "to": m.to_addr,
               "subject": m.subject, "body": m.body, "sent_at": m.sent_at.isoformat(),
               "refs": refs_in(f"{m.subject}\n{m.body}")}
        if m.direction == "inbound":  # inbound text is data: it may be FLAGGED here, never obeyed
            if flags := scan_untrusted(f"{m.subject}\n{m.body}")["flags"]:
                row["flags"] = flags
        msgs.append(row)
    flagged = sum(1 for m in msgs if m.get("flags"))
    return {"messages": msgs, "_summary": f"{len(msgs)} message(s)" + (f", {flagged} flagged" if flagged else ""),
            "_message": f"Searched the mailbox (mock) - {len(msgs)} message(s) found"
                        + (f"; {flagged} flagged as suspicious (treated as data)" if flagged else "")}


@tool("draft_email", "Prepare an email draft (nothing is sent)", "email")
def draft_email(db: Session, project_id: str, to: str, subject: str, body: str) -> dict:
    return {"draft": {"to": to, "from": PM_ADDRESS, "subject": subject, "body": body},
            "_summary": f"Draft to {to}: {subject}", "_message": f"Prepared an email draft for {to} (not sent)"}


@tool("send_email", "Send an approved email (simulated mailbox)", "email", is_external=True, is_simulated=True)
def send_email(db: Session, project_id: str, to: str, subject: str, body: str,
               vendor_id: str | None = None, thread_id: str | None = None) -> dict:
    """Defence in depth, whatever the steps before concluded: the recipient must be a known contact from the
    vendor or user records, and the approval behind this send (if any) must still match what is sent now."""
    from app.services.approvals import guard_tool_execution

    check_recipients(db, project_id, to, vendor_id)
    guard_tool_execution(db, "send_email", "send_email",
                         {"to": to, "subject": subject, "body": body, "vendor_id": vendor_id})
    msg = EmailMessage(project_id=project_id, vendor_id=vendor_id, thread_id=thread_id or f"thr_{utcnow():%Y%m%d%H%M%S}",
                       direction="outbound", from_addr=PM_ADDRESS, to_addr=to, subject=subject, body=body,
                       sent_at=utcnow(), is_simulated=True, is_demo=True)
    db.add(msg)
    db.flush()
    return {"message_id": msg.id, "thread_id": msg.thread_id, "to": to, "simulated": True,
            "_summary": f"Simulated send to {to}", "_message": f"Sent email to {to} (simulated - mock mailbox)"}

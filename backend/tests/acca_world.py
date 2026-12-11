"""A made-up project for the accuracy-A tests (no connection to Project Alpha or to any held-out world).

Everything is dated relative to the app's own "today", so the tests never go stale. Vendors use a `.test` domain.
"""
from datetime import datetime, timedelta

from sqlalchemy import delete

PID = "prj_acca"
PM = "pm@acca.test"


def _dt(today, days_ago: int, hour: int = 9) -> datetime:
    return datetime.combine(today - timedelta(days=days_ago), datetime.min.time()) + timedelta(hours=hour)


def build(db, *, extra=None) -> dict:
    """Create the project and return its ids. Safe to call again: it first removes the old copy."""
    from app import clock
    from app.models import (
        DeliveryRecord, EmailMessage, Project, PurchaseOrder, ScheduleActivity, Submittal, Vendor,
    )

    for model in (EmailMessage, ScheduleActivity, DeliveryRecord, Submittal, PurchaseOrder, Vendor):
        db.execute(delete(model).where(model.project_id == PID))
    db.execute(delete(Project).where(Project.id == PID))
    today = clock.today(db)
    db.add(Project(id=PID, name="Harbour Annex", code="ACCA", status="active"))
    db.flush()

    def vendor(key, name, trade, person, domain="{k}.test"):
        v = Vendor(id=f"ven_{key}", project_id=PID, name=name, trade=trade, contact_name=person,
                   contact_email=f"{person.lower().split()[0]}@{domain.format(k=key)}", phone=f"+44 20 7946 0{len(key)}00")
        db.add(v)
        return v

    ven = {k: vendor(k, n, t, p) for k, n, t, p in [
        ("orion", "Orion Pumps Ltd", "Pumps", "Ines Kovac"), ("kestrel", "Kestrel Steel", "Steel", "Tomas Brandt"),
        ("delta", "Delta Controls", "Controls", "Priya Nair"), ("marlow", "Marlow Cable Co", "Cable", "Omar Haddad"),
        ("quill", "Quill Doors", "Doors", "Lena Fischer"), ("nimbus", "Nimbus Glazing", "Glazing", "Sam Okoro"),
        ("tern", "Tern Lifts", "Lifts", "Aiko Mori")]}
    db.flush()

    def sub(key, vendor_key, title, late_days, status="not_submitted"):
        s = Submittal(id=f"sub_{key}", project_id=PID, vendor_id=ven[vendor_key].id, number=f"SUB-{key.upper()}",
                      title=title, status=status, required_by=today - timedelta(days=late_days))
        db.add(s)
        return s

    sub("801", "kestrel", "Roof truss calculations", 7)       # exactly 7 days late
    sub("802", "kestrel", "Stair stringer shop drawings", 8)  # 8 days late
    sub("811", "delta", "Controls schematic", 12)
    sub("821", "marlow", "Cable tray layout", 15)
    sub("831", "quill", "Fire door schedule", 20)
    sub("841", "nimbus", "Curtain wall mock-up report", 18)
    sub("851", "tern", "Lift pit drawings", 3)               # only 3 days late
    sub("861", "tern", "Lift controller datasheet", 40)
    db.flush()

    def po(key, vendor_key, desc, amount=10_000.0):
        p = PurchaseOrder(id=f"po_{key}", project_id=PID, vendor_id=ven[vendor_key].id, po_number=f"PO-{key}",
                          description=desc, amount=amount, issued_on=today - timedelta(days=90))
        db.add(p)
        return p

    po("7101", "orion", "Chilled water pumps")
    po("7102", "orion", "Fire pumps")
    po("7103", "kestrel", "Edge protection")
    po("7104", "nimbus", "Anchor channels")   # no delivery record on purpose
    db.flush()

    def dlv(key, po_key, item, planned_ago, slip, status="delayed"):
        d = DeliveryRecord(id=f"dlv_{key}", project_id=PID, purchase_order_id=f"po_{po_key}", item=item,
                           planned_date=today - timedelta(days=planned_ago),
                           revised_date=today - timedelta(days=planned_ago) + timedelta(days=slip) if slip else None,
                           status=status)
        db.add(d)
        return d

    dlv("a", "7101", "Chilled water pump set", planned_ago=2, slip=10)  # slipped exactly 10
    dlv("b", "7102", "Fire pump skid", planned_ago=1, slip=18)
    dlv("c", "7103", "Edge protection panels", planned_ago=0, slip=0, status="on_track")
    db.flush()

    def mail(key, vendor_key, direction, subject, body, days_ago, frm=None, to=None, hour=9):
        v = ven[vendor_key]
        db.add(EmailMessage(id=f"eml_{key}", project_id=PID, vendor_id=v.id, thread_id=f"thr_{key}",
                            direction=direction, from_addr=frm or (v.contact_email if direction == "inbound" else PM),
                            to_addr=to or (PM if direction == "inbound" else v.contact_email), subject=subject,
                            body=body, sent_at=_dt(today, days_ago, hour), is_simulated=True))

    # Delta: replied with a FIRM date after we wrote
    mail("d_out", "delta", "outbound", "SUB-811 reminder", "Please send SUB-811 the controls schematic.", 6)
    mail("d_in", "delta", "inbound", "RE: SUB-811 reminder",
         f"Hello, SUB-811 will be submitted on {(today + timedelta(days=9)).strftime('%d %B %Y')}. Regards, Priya", 3)
    # Marlow: replied but VAGUE
    mail("m_out", "marlow", "outbound", "SUB-821 reminder", "Please send SUB-821 cable tray layout.", 6)
    mail("m_in", "marlow", "inbound", "RE: SUB-821 reminder",
         "We should be able to send SUB-821 sometime next week, subject to the engineer.", 2)
    # Quill: PARTIAL promise
    mail("q_out", "quill", "outbound", "SUB-831 reminder", "Please send SUB-831 fire door schedule.", 8)
    mail("q_in", "quill", "inbound", "RE: SUB-831 reminder",
         f"The first 2 of 4 door sets in SUB-831 go out on {(today + timedelta(days=5)).strftime('%d %B %Y')}, "
         "the balance to follow.", 4)
    # Nimbus: wrote about a DIFFERENT item (PO-7104), never about SUB-841
    mail("n_out", "nimbus", "outbound", "SUB-841 reminder", "Please send SUB-841 the curtain wall mock-up report.", 7)
    mail("n_in", "nimbus", "inbound", "PO-7104 anchor channels",
         f"PO-7104 anchor channels will ship on {(today + timedelta(days=12)).strftime('%d %B %Y')}.", 3)
    # Kestrel: reminder sent, nobody answered
    mail("k_out", "kestrel", "outbound", "SUB-802 reminder", "Please send SUB-802 the stair stringer shop drawings.", 5)
    # Tern: no contact at all
    db.flush()
    if extra:
        extra(db, ven, today)
    db.commit()
    return {"today": today, "vendors": ven}

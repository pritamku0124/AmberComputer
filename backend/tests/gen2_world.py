"""An invented Gulf project for the working-calendar and chase tests ("Dune Crescent Clinic", Doha).

The site works Sunday to Thursday and the project calendar lists two holidays. Today is fixed (TODAY, a Thursday), so
every working-day count in the assertions can be checked by hand:

    SUB-G1  Chiller control schematics   Falcon Controls   required Tue 2 Mar 2027    10 working days late (exactly)
    SUB-G2  Pump curves and data         Oryx Pumps         required Mon 1 Mar 2027    11 working days late
    SUB-G5  Valve schedule               Falcon Controls    required Wed 24 Feb 2027   many working days late
    SUB-G3  Piping spec compliance       Oryx Pumps         under review (past its date): not owed by the vendor
    SUB-G4  Insulation data              Falcon Controls    due Thu 25 Mar 2027: not yet due
    PO-G10  Pump skids                   Oryx Pumps         planned Thu 4 Mar 2027, nothing delivered: 8 working days late

Working days (Sunday to Thursday, minus Sun 14 and Mon 15 Mar) after 2 Mar up to 18 Mar: 3, 4, 7, 8, 9, 10, 11, 16, 17,
18 Mar = 10. Monday to Friday with no holidays would give 12, which is why the calendar matters.
"""
from datetime import date, datetime

TODAY = date(2027, 3, 18)  # a Thursday
PID = "prj_gen2"

CALENDAR_TEXT = """Dune Crescent Clinic: site working calendar
Working week: Sunday to Thursday (Friday and Saturday are the weekend).
Project holidays:
14/03/2027 Site shutdown
15/03/2027 Site shutdown
Issued 1 Jan 2027
"""

REVIEW_NOTE = "Needed before G310 can start. Review period: 5 working days."


def build(db, *, calendar: bool = True, mail: bool = True) -> None:
    from app.models import (
        DeliveryRecord, EmailMessage, Project, ProjectDocument, PurchaseOrder, ScheduleActivity, Submittal, Vendor,
    )

    db.add(Project(id=PID, name="Dune Crescent Clinic", code="DUNE", location="Doha, Qatar"))
    db.add_all([
        Vendor(id="ven_falcon", project_id=PID, name="Falcon Controls", trade="controls", contact_name="Reem Saleh",
               contact_email="reem@falcon-controls.test"),
        Vendor(id="ven_oryx", project_id=PID, name="Oryx Pumps", trade="pumps", contact_name="Karim Nasser",
               contact_email="karim@oryxpumps.test"),
    ])
    db.flush()
    if calendar:
        db.add(ProjectDocument(project_id=PID, filename="site_calendar.txt", title="Site working calendar",
                               doc_type="other", file_format="txt", content_text=CALENDAR_TEXT))
    subs = [
        ("SUB-G1", "Chiller control schematics", "falcon", "not_submitted", date(2027, 3, 2), None, REVIEW_NOTE),
        ("SUB-G2", "Pump curves and data", "oryx", "not_submitted", date(2027, 3, 1), None, ""),
        ("SUB-G5", "Valve schedule", "falcon", "not_submitted", date(2027, 2, 24), None, ""),
        ("SUB-G3", "Piping spec compliance", "oryx", "under_review", date(2027, 2, 20), None, ""),
        ("SUB-G4", "Insulation data", "falcon", "not_submitted", date(2027, 3, 25), None, ""),
    ]
    for num, title, ven, status, req, promise, notes in subs:
        db.add(Submittal(id=f"sub_{num.lower()}", project_id=PID, vendor_id=f"ven_{ven}", number=num, title=title,
                         status=status, required_by=req, committed_date=promise, notes=notes,
                         submitted_on=date(2027, 2, 18) if status == "under_review" else None))
    db.add(PurchaseOrder(id="po_g10", project_id=PID, vendor_id="ven_oryx", po_number="PO-G10",
                         description="Chilled water pump skids", amount=50_000, currency="USD", status="issued",
                         issued_on=date(2027, 1, 10)))
    db.flush()
    db.add(DeliveryRecord(id="dlv_g10", project_id=PID, purchase_order_id="po_g10", item="Pump skids",
                          planned_date=date(2027, 3, 4), status="in_transit"))
    db.flush()
    db.add_all([
        ScheduleActivity(project_id=PID, activity_code="G200", name="Install chilled water pumps",
                         start_date=date(2027, 3, 30), finish_date=date(2027, 4, 15), predecessors=[],
                         depends_on_delivery_id="dlv_g10", is_critical=False, total_float_days=4, percent_complete=0),
        ScheduleActivity(project_id=PID, activity_code="G310", name="Commission chiller controls",
                         start_date=date(2027, 4, 4), finish_date=date(2027, 4, 20), predecessors=[],
                         is_critical=True, total_float_days=1, percent_complete=0),
    ])
    if mail:
        def email(key, vendor, direction, subject, body, when):
            v = "falcon-controls.test" if vendor == "falcon" else "oryxpumps.test"
            person = "reem" if vendor == "falcon" else "karim"
            db.add(EmailMessage(id=f"eml_{key}", project_id=PID, vendor_id=f"ven_{vendor}", thread_id=f"thr_{key}",
                                direction=direction, from_addr=f"{person}@{v}" if direction == "inbound" else
                                "pm@dune.test", to_addr="pm@dune.test" if direction == "inbound" else f"{person}@{v}",
                                subject=subject, body=body, sent_at=when, is_simulated=True))

        # Falcon was chased once about SUB-G5, then replied about a DIFFERENT submittal (SUB-G1)
        email("f_out", "falcon", "outbound", "SUB-G5 valve schedule", "Please send SUB-G5, the valve schedule.",
              datetime(2027, 3, 8, 9, 0))
        email("f_in", "falcon", "inbound", "RE: schedule",
              "Hello, SUB-G1 will be submitted on 21 March 2027. Regards, Reem", datetime(2027, 3, 12, 9, 0))
        # Oryx replied about its delivery PO-G10 (a date), never about SUB-G2
        email("o_out", "oryx", "outbound", "PO-G10 pump skids", "Please confirm the delivery date for PO-G10.",
              datetime(2027, 3, 9, 9, 0))
        email("o_in", "oryx", "inbound", "RE: PO-G10 pump skids",
              "PO-G10 pump skids will arrive on site on 4 April 2027.", datetime(2027, 3, 14, 9, 0))
    db.commit()

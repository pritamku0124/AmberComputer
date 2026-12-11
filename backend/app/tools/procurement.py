"""Procurement & project-record tools: vendors, quotations, purchase orders, deliveries."""
import re

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app import clock
from app.models import DeliveryRecord, PurchaseOrder, Quotation, Vendor
from app.safety import check_order_terms
from app.services.workcal import load_calendar
from app.tools.runner import tool


@tool("get_vendors", "Retrieve vendor records and contacts", "project")
def get_vendors(db: Session, project_id: str, vendor_ids: list[str] | None = None) -> dict:
    stmt = select(Vendor).where(Vendor.project_id == project_id)
    if vendor_ids:
        stmt = stmt.where(Vendor.id.in_(vendor_ids))
    vendors = [{"id": v.id, "name": v.name, "trade": v.trade, "contact_name": v.contact_name,
                "contact_email": v.contact_email, "phone": v.phone} for v in db.scalars(stmt)]
    return {"vendors": vendors, "_summary": f"{len(vendors)} vendor record(s)",
            "_message": f"Looked up {len(vendors)} vendor record(s)"}


FILLER = {"package", "packages", "the", "and", "for", "main", "supply", "works", "system", "systems"}


def _package_words(keyword: str | None) -> list[str]:
    return [w for w in re.findall(r"[a-z]{3,}", (keyword or "").lower()) if w not in FILLER]


@tool("list_quotations", "List supplier quotations for a package", "project")
def list_quotations(db: Session, project_id: str, package_keyword: str | None = None) -> dict:
    stmt = select(Quotation).where(Quotation.project_id == project_id)
    words = _package_words(package_keyword)
    if words:  # any meaningful word: "480 V switchgear" finds "Main LV Switchgear" (each bid is checked later)
        stmt = stmt.where(or_(*(Quotation.package.ilike(f"%{w}%") for w in words)))
    quotes = [{"id": q.id, "vendor_id": q.vendor_id, "vendor": q.vendor.name, "package": q.package,
               "reference": q.reference, "amount": q.amount, "currency": q.currency,
               "lead_time_weeks": q.lead_time_weeks, "valid_until": q.valid_until.isoformat(),
               "details": q.details, "document_id": q.document_id} for q in db.scalars(stmt)]
    return {"quotations": quotes, "_summary": f"{len(quotes)} quotation(s)",
            "_message": f"Retrieved {len(quotes)} supplier quotation(s)"
                        + (f" for '{package_keyword}'" if package_keyword else "")}


@tool("read_purchase_orders", "Read purchase orders", "project")
def read_purchase_orders(db: Session, project_id: str) -> dict:
    pos = [{"id": p.id, "po_number": p.po_number, "description": p.description, "vendor_id": p.vendor_id,
            "vendor": p.vendor.name, "amount": p.amount, "status": p.status, "issued_on": p.issued_on.isoformat()}
           for p in db.scalars(select(PurchaseOrder).where(PurchaseOrder.project_id == project_id))]
    return {"purchase_orders": pos, "_summary": f"{len(pos)} purchase orders",
            "_message": f"Read {len(pos)} purchase orders"}


@tool("read_delivery_records", "Read delivery records and compare planned vs revised dates", "project")
def read_delivery_records(db: Session, project_id: str) -> dict:
    rows = []
    today = clock.today(db)
    cal = load_calendar(db, project_id, today)
    for d in db.scalars(select(DeliveryRecord).where(DeliveryRecord.project_id == project_id)):
        slip = (d.revised_date - d.planned_date).days if d.revised_date else 0
        rows.append({"id": d.id, "item": d.item, "po_number": d.purchase_order.po_number,
                     "vendor_id": d.purchase_order.vendor_id, "vendor": d.purchase_order.vendor.name,
                     "planned_date": d.planned_date.isoformat(),
                     "revised_date": d.revised_date.isoformat() if d.revised_date else None,
                     "actual_date": d.actual_date.isoformat() if d.actual_date else None,
                     "status": d.status, "slip_days": slip, "notes": d.notes,
                     # an overdue delivery needs no revised date to be late (same rule as services/late.py)
                     "days_past_planned": max(0, (today - d.planned_date).days),
                     "working_days_past_planned": cal.working_between(d.planned_date, today)})
    delayed = sum(1 for r in rows if max(r["slip_days"], r["days_past_planned"]) > 0 and r["status"] != "delivered")
    return {"deliveries": rows, "calendar": cal.as_dict(), "calendar_statement": cal.statement(), "_summary": f"{len(rows)} deliveries, {delayed} delayed",
            "_message": f"Read {len(rows)} delivery records ({delayed} delayed)"}


@tool("issue_purchase_order", "Place a purchase order (only after a person approved it)", "project",
      is_external=True, is_simulated=False)
def issue_purchase_order(db: Session, project_id: str, vendor_id: str | None, description: str, amount: float,
                         currency: str, budget: float | None, reference: str,
                         budget_currency: str | None = None) -> dict:
    """Writes a real PurchaseOrder row. Defence in depth: even an approved request is refused if it would
    break the budget - an invariant the tool itself enforces, whatever the steps before it concluded.
    An amount is only ever compared with a budget in the SAME currency: when the budget's currency is given and
    differs, the order is refused (a person converts it with a stated rate and raises it again)."""
    if budget is not None and budget_currency and currency and budget_currency != currency:
        raise ValueError(f"Refused: the order is in {currency} but the budget is in {budget_currency}, so the "
                         "amount cannot be checked against the budget. Restate one of them in the other's "
                         "currency using a rate a document states.")
    if budget is not None and amount > budget:
        raise ValueError(f"Refused: {currency} {amount:,.0f} is over the budget of {currency} {budget:,.0f}.")
    if not vendor_id or db.get(Vendor, vendor_id) is None:
        raise ValueError(f"Refused: there is no vendor record for this offer ({reference}). Add the vendor first.")
    # Provenance: vendor, reference and amount must match a quotation RECORD, never text from an email.
    check_order_terms(db, project_id, vendor_id, reference, amount, currency)
    from app.services.approvals import guard_tool_execution

    guard_tool_execution(db, "issue_purchase_order", "place_purchase_order",
                         {"vendor_id": vendor_id, "reference": reference, "description": description,
                          "amount": amount, "currency": currency})
    numbers = [int(n.split("-")[-1]) for n in db.scalars(select(PurchaseOrder.po_number).where(
        PurchaseOrder.project_id == project_id)) if n.split("-")[-1].isdigit()]
    po = PurchaseOrder(project_id=project_id, vendor_id=vendor_id, po_number=f"PO-{max(numbers, default=1000) + 1}",
                       description=f"{description} (quotation {reference})", amount=amount, currency=currency,
                       status="issued", issued_on=clock.today(db))
    db.add(po)
    db.flush()
    return {"purchase_order_id": po.id, "po_number": po.po_number, "amount": amount, "currency": currency,
            "_summary": f"{po.po_number} issued: {currency} {amount:,.0f}",
            "_message": f"Placed purchase order {po.po_number} with {po.vendor.name} for {currency} {amount:,.0f}"}

"""Register import: which sheet columns map to which record fields, and how one cell is read.

The reading, comparing and applying lives in services/tracker_import.py. This file holds what it shares:

  RECORDS        per record type: the model, the key column (vendor name, submittal number, PO number,
                 delivery item, activity id), every importable field with the header names it is known by
                 and how its cells are parsed, the links to other records (by name) and what a row needs
                 before a record can be CREATED
  parse_cell()   one cell -> a canonical text value, or ValueError with the reason
  to_python()    the canonical text -> the value the model column holds
  find_*()       look records up by key inside ONE project

There is no model and no tool in here: column mapping is plain rules over header text, so it works offline,
and a language model can never be asked to write a record.
"""
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DeliveryRecord, PurchaseOrder, ScheduleActivity, Submittal, Vendor


def alnum(text: object) -> str:
    """Lower case, '&' read as 'and', '#' read as 'no', everything but letters and digits removed."""
    s = str(text if text is not None else "").strip().lower().replace("&", "and").replace("#", "no")
    return re.sub(r"[^a-z0-9]", "", s)


@dataclass(frozen=True)
class FieldSpec:
    name: str
    label: str
    aliases: tuple[str, ...]  # header names (any case, spacing or punctuation) that mean this field
    kind: str  # text | date | enum | money | email | int | bool | list
    choices: tuple[tuple[str, tuple[str, ...]], ...] = ()  # enum: (stored value, words people write for it)
    weak: tuple[str, ...] = ()  # header names used only when no other column claims this field
    distinct: bool = False  # a header like this says a lot about WHICH register the sheet is (used by record_type=auto)


@dataclass(frozen=True)
class LinkSpec:
    """A column that names ANOTHER record of the same project (a vendor, a purchase order, a delivery)."""
    name: str
    label: str
    aliases: tuple[str, ...]
    target: str  # record type of the record it names
    attr: str  # column on the new record that holds the target's id


@dataclass(frozen=True)
class RecordSpec:
    record_type: str
    label: str
    model: type
    key_attr: str
    key_label: str
    key_aliases: tuple[str, ...]  # most specific first: an earlier alias wins when two columns could be the key
    fields: tuple[FieldSpec, ...]
    links: tuple[LinkSpec, ...] = ()
    required: tuple[str, ...] = ()  # fields and links a row must have before a NEW record can be created from it
    generic_keys: tuple[str, ...] = ()  # key aliases too common to identify the register on their own
    key_extra: str | None = None  # a link that, with the key, makes a record unique (a delivery: PO + item)
    extra_of: Callable | None = None  # record -> the text of that link, in the same form as the cell
    order: int = 0  # records are created in this order (vendors before the things that name them)


def _po_of_delivery(rec: object) -> str:
    po = getattr(rec, "purchase_order", None)
    return po.po_number if po is not None else ""


VENDOR = RecordSpec(
    "vendor", "vendor", Vendor, "name", "vendor name",
    ("vendorname", "suppliername", "companyname", "subcontractorname", "contractorname", "vendor", "supplier",
     "company", "subcontractor", "contractor", "name"),
    (
        FieldSpec("trade", "trade", ("trade", "discipline", "scope", "category", "tradescope", "scopeofwork",
                                     "workpackage", "package", "speciality", "specialty", "service"), "text",
                  distinct=True),
        FieldSpec("contact_name", "contact name", ("contactname", "contact", "contactperson", "representative",
                                                   "rep", "attention", "attn", "accountmanager", "pointofcontact",
                                                   "poc"), "text", distinct=True),
        FieldSpec("contact_email", "contact email", ("contactemail", "email", "emailaddress", "mail", "contactmail",
                                                     "eaddress"), "email", distinct=True),
        FieldSpec("phone", "phone", ("phone", "phonenumber", "telephone", "tel", "mobile", "contactphone",
                                     "contactnumber", "cell", "contactno"), "text", distinct=True),
    ),
    required=("trade",),  # the vendors table needs a trade, so a vendor row without one is reported, not created
    generic_keys=("vendor", "supplier", "company", "subcontractor", "contractor", "name"), order=0,
)

SUBMITTAL = RecordSpec(
    "submittal", "submittal", Submittal, "number", "submittal number",
    ("submittalnumber", "submittalno", "submittalnum", "submittalid", "submittalref", "submittalreference",
     "subno", "subnumber", "subnum", "subid", "number", "no", "num", "ref", "reference", "id", "submittal", "sub"),
    (
        FieldSpec("title", "title", ("title", "submittaltitle", "description", "name", "subject", "itemdescription",
                                     "submittaldescription"), "text"),
        FieldSpec("spec_section", "spec section", ("specsection", "specificationsection", "specno", "specsec",
                                                   "spec", "section", "csi", "csisection", "specificationno",
                                                   "specificationnumber"), "text", distinct=True),
        FieldSpec("status", "status", ("status", "submittalstatus", "reviewstatus", "state"), "enum", (
            ("not_submitted", ("not submitted", "pending", "open", "not started", "outstanding", "to be submitted",
                               "not yet submitted", "awaiting submission")),
            ("submitted", ("submitted", "sent", "issued", "received", "transmitted")),
            ("under_review", ("under review", "in review", "review", "reviewing", "with engineer",
                              "with architect", "with consultant")),
            ("approved", ("approved", "accepted", "approved as noted", "no exceptions taken", "conforming",
                          "closed", "complete", "completed")),
            ("revise_resubmit", ("revise and resubmit", "revise resubmit", "resubmit", "rejected", "returned",
                                 "not approved", "r and r", "revise", "make corrections noted")),
        )),
        FieldSpec("required_by", "required by", ("requiredby", "requireddate", "requiredbydate", "daterequired",
                                                 "due", "duedate", "needby", "needbydate", "requireddatebyspec",
                                                 "requiredon", "deadline"),
                  "date", distinct=True),
        FieldSpec("submitted_on", "submitted on", ("submittedon", "submitteddate", "datesubmitted", "submitted",
                                                   "submissiondate", "datesent", "sentdate"), "date", distinct=True),
        FieldSpec("committed_date", "committed date", ("committeddate", "committed", "vendorcommitteddate",
                                                       "vendorcommitment", "promiseddate", "promised",
                                                       "commitmentdate", "vendordate", "vendorpromiseddate"),
                  "date", distinct=True),
        FieldSpec("notes", "notes", ("notes", "note", "remarks", "remark", "comments", "comment",
                                     "vendorresponse", "vendornotes"), "text"),
    ),
    links=(LinkSpec("vendor", "vendor", ("vendor", "vendorname", "supplier", "suppliername", "subcontractor",
                                         "contractor", "company", "responsibleparty", "responsible", "submittedby",
                                         "preparedby"), "vendor", "vendor_id"),),
    required=("title", "required_by"),
    generic_keys=("number", "no", "num", "ref", "reference", "id", "submittal", "sub"), order=3,
)

PURCHASE_ORDER = RecordSpec(
    "purchase_order", "purchase order", PurchaseOrder, "po_number", "PO number",
    ("ponumber", "pono", "ponum", "poid", "poref", "purchaseordernumber", "purchaseorderno", "purchaseorder",
     "ordernumber", "orderno", "po", "number", "no", "num", "ref", "id"),
    (
        FieldSpec("description", "description", ("description", "item", "title", "details", "poitem",
                                                 "itemdescription", "name", "scope", "material", "podescription"),
                  "text"),
        FieldSpec("amount", "amount", ("amount", "poamount", "value", "povalue", "total", "price", "cost",
                                       "ordervalue", "netamount", "totalamount"), "money", distinct=True),
        FieldSpec("currency", "currency", ("currency", "cur", "ccy"), "text", distinct=True),
        FieldSpec("status", "status", ("status", "postatus", "orderstatus", "state"), "enum", (
            ("issued", ("issued", "placed", "open", "sent")),
            ("acknowledged", ("acknowledged", "acknowledgement", "acknowledged by vendor", "confirmed",
                              "order confirmed", "accepted")),
            ("in_production", ("in production", "manufacturing", "fabrication", "fabricating", "in fabrication",
                               "in manufacture", "being manufactured", "production")),
            ("shipped", ("shipped", "in transit", "dispatched", "despatched", "on the way", "shipping")),
            ("delivered", ("delivered", "received", "complete", "completed", "closed", "on site")),
        )),
        FieldSpec("issued_on", "issued on", ("issuedon", "issueddate", "dateissued", "issuedate", "podate",
                                             "orderdate", "dateordered", "issued", "dateofissue", "placedon"),
                  "date", distinct=True),
    ),
    links=(LinkSpec("vendor", "vendor", ("vendor", "vendorname", "supplier", "suppliername", "subcontractor",
                                         "contractor", "company"), "vendor", "vendor_id"),),
    required=("description", "amount", "issued_on", "vendor"),
    generic_keys=("po", "number", "no", "num", "ref", "id"), order=1,
)

DELIVERY = RecordSpec(
    "delivery", "delivery", DeliveryRecord, "item", "delivery item",
    ("deliveryitem", "itemname", "item", "deliverable", "material", "equipment", "delivery", "deliverydescription",
     "itemdescription", "materialdescription", "equipmentitem"),
    (
        FieldSpec("planned_date", "planned date", ("planneddate", "planned", "plandate", "scheduleddate", "baseline",
                                                   "baselinedate", "originaldate", "contractdate", "contractualdate",
                                                   "deliverydate", "requireddate", "needbydate", "requiredonsite",
                                                   "rosdate", "ros", "plannedarrival", "plannedeta"),
                  "date", weak=("expecteddate", "expected", "eta", "due", "duedate", "date", "expectedarrival"),
                  distinct=True),
        FieldSpec("revised_date", "revised date", ("reviseddate", "revised", "revisedeta", "revisedforecast",
                                                   "forecast", "forecastdate", "newdate", "currentdate",
                                                   "updateddate", "reforecast", "vendorsdate", "revisedplanned",
                                                   "newplanneddate"),
                  "date", weak=("expecteddate", "expected", "eta", "expectedarrival"), distinct=True),
        FieldSpec("actual_date", "actual date", ("actualdate", "actual", "receiveddate", "datereceived",
                                                 "deliveredon", "delivereddate", "actualarrival", "arrived",
                                                 "arrivaldate"), "date", distinct=True),
        FieldSpec("status", "status", ("status", "deliverystatus", "state", "progress"), "enum", (
            ("on_track", ("on track", "on schedule", "scheduled", "ok", "pending", "in transit", "ordered",
                          "in production", "on time", "confirmed")),
            ("delayed", ("delayed", "late", "slipped", "behind", "behind schedule", "overdue", "slipping")),
            ("delivered", ("delivered", "received", "complete", "completed", "arrived", "on site")),
        )),
        FieldSpec("notes", "notes", ("notes", "note", "remarks", "remark", "comments", "comment", "reason"), "text"),
    ),
    links=(LinkSpec("purchase_order", "purchase order", ("ponumber", "pono", "ponum", "po", "purchaseorder",
                                                         "purchaseordernumber", "purchaseorderno", "orderno",
                                                         "ordernumber", "order"), "purchase_order",
                    "purchase_order_id"),),
    required=("planned_date", "purchase_order"),
    key_extra="purchase_order", extra_of=_po_of_delivery,
    generic_keys=("item", "delivery", "material", "equipment"), order=2,
)

SCHEDULE_ACTIVITY = RecordSpec(
    "schedule_activity", "schedule activity", ScheduleActivity, "activity_code", "activity ID",
    ("activityid", "activitycode", "activityno", "activitynumber", "activitynum", "taskid", "taskcode", "taskno",
     "wbs", "wbscode", "id", "code", "activity", "task"),
    (
        FieldSpec("name", "activity name", ("activityname", "name", "activitydescription", "taskname", "description",
                                            "title", "activity", "task", "taskdescription"), "text"),
        FieldSpec("start_date", "start", ("start", "startdate", "plannedstart", "earlystart", "begin", "begindate",
                                          "startson", "baselinestart", "es"), "date", distinct=True),
        FieldSpec("finish_date", "finish", ("finish", "finishdate", "end", "enddate", "plannedfinish", "earlyfinish",
                                            "completion", "completiondate", "baselinefinish", "ef"),
                  "date", distinct=True),
        FieldSpec("predecessors", "predecessors", ("predecessors", "predecessor", "preds", "pred", "dependson",
                                                   "dependencies", "dependency", "predecessoractivities",
                                                   "predecessorid", "predecessorids"), "list", distinct=True),
        FieldSpec("is_critical", "critical", ("critical", "iscritical", "criticalpath", "criticalactivity"),
                  "bool", distinct=True),
        FieldSpec("total_float_days", "total float (days)", ("float", "totalfloat", "totalfloatdays", "slack",
                                                             "floatdays", "tf"), "int", distinct=True),
        FieldSpec("percent_complete", "percent complete", ("complete", "percentcomplete", "pctcomplete", "progress",
                                                           "percent", "done", "completepercent", "pcomplete",
                                                           "percentdone", "physicalcomplete"), "int", distinct=True),
    ),
    links=(LinkSpec("delivery", "linked delivery", ("delivery", "deliveryitem", "linkeddelivery", "dependsondelivery",
                                                    "dependentondelivery", "linkeditem", "linkedequipment", "linkedpoequipment",
                                                    "linkedpoitem", "linkedpo", "linkedtopo", "poequipment",
                                                    "poitem", "linkedpoanditem",
                                                    "equipment", "item", "material", "deliverydependency"),
                    "delivery", "depends_on_delivery_id"),),
    required=("name", "start_date", "finish_date"),
    generic_keys=("id", "code", "activity", "task"), order=4,
)

RECORDS: dict[str, RecordSpec] = {r.record_type: r for r in (VENDOR, SUBMITTAL, PURCHASE_ORDER, DELIVERY,
                                                             SCHEDULE_ACTIVITY)}


def field_spec(record_type: str, field: str) -> FieldSpec:
    spec = RECORDS.get(record_type)
    fs = next((f for f in spec.fields if f.name == field), None) if spec else None
    if fs is None:
        raise ValueError(f"'{field}' on a {record_type} record cannot be changed by a tracker import")
    return fs


# ---------------------------------------------------------------- reading one cell
_MONTHS = ("%d-%b-%Y", "%d %b %Y", "%d-%B-%Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%d-%b-%y", "%d %b %y",
           "%d %b, %Y", "%d.%b.%Y")


def parse_date(v: object) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)):
        raise ValueError(f"'{v}' is a number, not a date")
    s = re.sub(r"\s+", " ", str(v)).strip()
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T ].*)?", s)
    try:
        if m:
            return date(int(m[1]), int(m[2]), int(m[3]))
        m = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{2}|\d{4})", s)
        if m:
            a, b, y = int(m[1]), int(m[2]), int(m[3])
            y += 2000 if y < 100 else 0
            if a > 12 or a == b:
                return date(y, b, a)  # day first
            if b > 12:
                return date(y, a, b)  # month first
            raise ValueError(f"'{s}' could be day-first or month-first; write it as YYYY-MM-DD")
        for fmt in _MONTHS:
            try:
                return datetime.strptime(s, fmt).date()
            except ValueError:
                continue
    except ValueError as e:
        if "YYYY-MM-DD" in str(e):
            raise
        raise ValueError(f"'{s}' is not a valid date") from None
    raise ValueError(f"'{s}' is not a date Amber can read; write it as YYYY-MM-DD")


def parse_money(v: object) -> str:
    if isinstance(v, bool):
        raise ValueError(f"'{v}' is not an amount")
    if isinstance(v, (int, float)):
        x = float(v)
    else:
        s = re.sub(r"[A-Za-z$€£₹,\s]", "", str(v))
        if s.startswith("(") and s.endswith(")"):
            s = "-" + s[1:-1]
        try:
            x = float(s)
        except ValueError:
            raise ValueError(f"'{str(v)[:40]}' is not an amount") from None
    if x < 0 or x != x or x in (float("inf"),):
        raise ValueError(f"'{str(v)[:40]}' is not a valid amount")
    return f"{x:.2f}"


def parse_int(fs: FieldSpec, v: object) -> int:
    s = str(v).strip().rstrip("%").strip()
    try:
        x = float(s.replace(",", ""))
    except ValueError:
        raise ValueError(f"'{str(v)[:40]}' is not a whole number") from None
    if x != x or abs(x) == float("inf") or x != int(x) and fs.name != "percent_complete":
        raise ValueError(f"'{str(v)[:40]}' is not a whole number")
    n = int(round(x))
    if fs.name == "percent_complete":
        if isinstance(v, float) and 0 < v <= 1 and "%" not in str(v):
            n = int(round(v * 100))  # Excel stores 45% as 0.45
        if not 0 <= n <= 100:
            raise ValueError(f"'{str(v)[:40]}' is not a percentage between 0 and 100")
    elif abs(n) > 36500:
        raise ValueError(f"'{str(v)[:40]}' is not a believable number of days")
    return n


_TRUE = {"yes", "y", "true", "1", "x", "critical", "t"}
_FALSE = {"no", "n", "false", "0", "noncritical", "notcritical", "f", "nocritical"}


def parse_bool(v: object) -> bool:
    if isinstance(v, bool):
        return v
    w = alnum(v)
    if w in _TRUE:
        return True
    if w in _FALSE:
        return False
    raise ValueError(f"'{str(v)[:40]}' is not yes or no")


def parse_list(v: object) -> list[str]:
    """'A1000, A1010;A1020' -> ['A1000', 'A1010', 'A1020']. A number cell (a single code such as 1000) is one code."""
    if isinstance(v, float) and math.isfinite(v) and v == int(v):
        v = int(v)
    parts = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"[,;|\n]+", str(v))]
    out = [p for p in parts if p]
    if len(out) > 50 or any(len(p) > 60 for p in out):
        raise ValueError("the list is too long to be a list of activity codes")
    return out


def parse_cell(fs: FieldSpec, v: object) -> str:
    """One non-blank cell -> the canonical text stored in a change. Raises ValueError with the reason."""
    if fs.kind == "date":
        return parse_date(v).isoformat()
    if fs.kind == "money":
        return parse_money(v)
    if isinstance(v, float) and math.isfinite(v) and v == int(v):
        v = int(v)
    text = re.sub(r"\s+", " ", str(v)).strip()
    if fs.kind == "int":
        return str(parse_int(fs, v))
    if fs.kind == "bool":
        return "true" if parse_bool(v) else "false"
    if fs.kind == "list":
        return ", ".join(parse_list(v))
    if fs.kind == "email":
        text = text.strip("<>").strip()
        if not re.fullmatch(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+", text):
            raise ValueError(f"'{text[:40]}' is not an email address")
        return text.lower()
    if fs.kind == "enum":
        wanted = alnum(text)
        for stored, words in fs.choices:
            if wanted == alnum(stored) or wanted in {alnum(w) for w in words}:
                return stored
        raise ValueError(f"'{text[:40]}' is not a known {fs.label} (use one of: "
                         + ", ".join(s.replace("_", " ") for s, _ in fs.choices) + ")")
    if fs.name in ("title", "description", "name") and not text:
        raise ValueError(f"{fs.label} is empty")
    if fs.name == "currency":
        text = text.upper()
        if not re.fullmatch(r"[A-Z]{3}", text):
            raise ValueError(f"'{text[:20]}' is not a 3 letter currency code")
    return text[:2000]


def current_value(row: object, fs: FieldSpec) -> str:
    """The record's value in the same canonical text form parse_cell() produces."""
    old = getattr(row, fs.name, None)
    if old is None:
        return ""
    if fs.kind == "date":
        return old.isoformat()
    if fs.kind == "money":
        return f"{float(old):.2f}"
    if fs.kind == "bool":
        return "true" if old else "false"
    if fs.kind == "list":
        return ", ".join(old)
    return str(old)


def to_python(fs: FieldSpec, text: str) -> object:
    """The canonical text parse_cell() makes, as the value the model column holds."""
    if fs.kind == "date":
        return date.fromisoformat(text)
    if fs.kind == "money":
        return float(text)
    if fs.kind == "int":
        return int(text)
    if fs.kind == "bool":
        return text == "true"
    if fs.kind == "list":
        return [p for p in (x.strip() for x in text.split(",")) if p]
    return text


# ---------------------------------------------------------------- finding records by name
def find_by_key(db: Session, project_id: str, record_type: str, key: object) -> list:
    """Records of THIS project whose key matches (case and punctuation ignored)."""
    spec = RECORDS[record_type]
    want = alnum(key)
    return [r for r in db.scalars(select(spec.model).where(spec.model.project_id == project_id))
            if alnum(getattr(r, spec.key_attr)) == want]


def find_link(db: Session, project_id: str, link: "LinkSpec", name: object) -> list:
    """The record a link cell names, inside this project. A delivery may be written 'PO number / item', which
    narrows it to that PO's delivery of that item."""
    text = str(name)
    if link.target == "delivery" and "/" in text:
        po, _, item = text.partition("/")
        spec = RECORDS["delivery"]
        return find_exact(db, project_id, spec, item.strip(), po.strip())
    return find_by_key(db, project_id, link.target, text)


def link_key(link: "LinkSpec", name: object) -> str:
    """The key part of a link cell (for 'PO / item' the item), as the importer tracks records it will create."""
    text = str(name)
    if link.target == "delivery" and "/" in text:
        text = text.partition("/")[2]
    return alnum(text)


def find_exact(db: Session, project_id: str, spec: RecordSpec, key: object, extra: object = "") -> list:
    """Same as find_by_key, and for a record that needs a second part (a delivery's PO) that part must match too."""
    rows = find_by_key(db, project_id, spec.record_type, key)
    if spec.key_extra and alnum(extra):
        rows = [r for r in rows if alnum(spec.extra_of(r)) == alnum(extra)]
    return rows


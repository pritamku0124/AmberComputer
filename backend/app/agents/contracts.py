"""Specialist contracts: what each skill TAKES IN and GIVES BACK, with a version.

Why: before Phase 4 a specialist could return any dict and the next step would discover a missing key
by crashing (or worse, by quietly reading nothing). Now the conductor checks both sides of every hand-off:

    params  --check_input-->  specialist  --check_output-->  verifier --> next step

A contract is broken  ->  ContractError  ->  the step is retried, then fails with a clear message.

The OUTPUT has two parts:
  * the envelope every skill shares (StepOutput): status, summary, findings, evidence (with the Phase 3
    citation rule: a document needs page + quote), confidence 0..1, ...
  * the skill's own `data` (e.g. compare_quotations must give `comparison` and `requirements`), which is
    what later steps read. A WAITING result (e.g. for an approval) has not produced its data yet, so only
    its envelope is checked.
"""
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.citations import EvidenceRef

VERSION = "1.0"


class ContractError(ValueError):
    """Input or output does not match the skill's contract."""


def _errors(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in err['loc']) or '(root)'}: {err['msg']}" for err in e.errors()[:6])


# ---------------------------------------------------------------- the shared output envelope
class Finding(BaseModel):
    model_config = ConfigDict(extra="allow")
    label: str
    detail: str


class StepOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["completed", "partial", "waiting_approval", "waiting_response", "waiting_input", "failed"]
    summary: str = Field(min_length=1)
    findings: list[Finding] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    confidence: float | None = Field(None, ge=0, le=1)  # computed by the engine, not the specialist
    confidence_reasons: list[dict] = Field(default_factory=list)
    as_of: str | None = None  # the (project) day the facts were true - added by the engine
    recommendations: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)
    # added by the engine when the result is saved
    verification: dict | None = None
    specialist_name: str | None = None


# ---------------------------------------------------------------- inputs (step params)
class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")  # an unknown parameter is a planning bug, not something to ignore
    added_by_amber: str | None = Field(None, description="Why Amber added this step itself (plan adaptation)")


class NoInput(_In):
    pass


class OverdueIn(_In):
    min_days_overdue: int = Field(0, ge=0, le=3650)
    threshold_rule: dict | None = Field(None, description="The exact plain-English rule (app/services/thresholds.py)")


class ChaseIn(_In):
    threshold_rule: dict | None = Field(None, description="The exact plain-English rule, applied to each item")
    measure: Literal["late", "slip"] = "late"


class LateIn(ChaseIn):
    scope: Literal["submittals", "deliveries", "both"] = "both"


class BriefingIn(_In):
    days: int = Field(7, ge=1, le=90)


class ActionsIn(_In):
    document: str | None = Field(None, max_length=200)


class CoverageIn(_In):
    subject: str = Field(max_length=40)
    related: str = Field(max_length=40)
    mode: Literal["without", "with"] = "without"


class PackageIn(_In):
    package: str | None = Field(None, max_length=40)
    # all optional: when absent, the dates are read from the instruction text (bid_compare.stated_dates) and
    # the transport time from the quotation or the documented default
    order_date: date | None = Field(None, description="The day the purchase order would be placed")
    decision_date: date | None = Field(None, description="The day the award is decided")
    transport_days: int | None = Field(None, ge=0, le=365, description="Days from the supplier's gate to site")


class GoalIn(PackageIn):
    """The goal flow: 'ordered by <date> within budget <X>'."""
    budget: float | None = Field(None, gt=0)
    currency: str | None = Field(None, max_length=5)
    order_by: date | None = None
    need_by: date | None = None
    voltage_v: float | None = Field(None, gt=0)


class LocateIn(_In):
    phrase: str | None = Field(None, max_length=200, description="The words that point at the document")
    who: str | None = Field(None, max_length=200, description="The vendor named, if any")


class QueryIn(_In):
    query: str = Field("", max_length=2000)


class DocumentsIn(_In):
    document_ids: list[str] = Field(default_factory=list, max_length=20)


class ScheduleIn(_In):
    recheck: bool = False


# ---------------------------------------------------------------- outputs (each skill's data)
class _Data(BaseModel):
    model_config = ConfigDict(extra="allow")  # a skill may add detail; it may not leave out what others read


class _Row(BaseModel):
    model_config = ConfigDict(extra="allow")


class OverdueRow(_Row):
    id: str
    number: str
    days_overdue: int = Field(ge=0)
    vendor_id: str | None


class DeliveryRow(_Row):
    id: str
    item: str
    po_number: str
    slip_days: int
    revised_date: str | None
    vendor_id: str | None


class RequirementRow(_Row):
    key: str
    label: str
    operator: Literal[">=", "<=", "=", "yes", "range"]
    value: Any
    page: int = Field(ge=1)
    quote: str = Field(min_length=1)


class BidRow(_Row):
    id: str
    vendor: str
    reference: str
    amount: float | None
    checks: list[dict]
    fails: int = Field(ge=0)
    unknowns: int = Field(ge=0)
    compliant: bool


class LeadBidRow(_Row):
    quotation_id: str
    vendor: str
    reference: str
    verdict: Literal["meets", "misses", "disputed", "unknown"]
    estimates: dict[str, dict]
    conflict_id: str | None = None


class OverdueData(_Data):
    overdue: list[OverdueRow]
    threshold: int = Field(ge=0)


class MissingDocsData(_Data):
    missing_documents: list[dict]


class DeliveryData(_Data):
    delayed: list[DeliveryRow]
    deliveries: list[DeliveryRow]


class SpecData(_Data):
    requirements: list[RequirementRow]


class AttachmentsData(_Data):
    documents: list[str]
    requirements: list[RequirementRow]


class SearchData(_Data):
    results: list[dict]


class LocateData(_Data):
    matches: list[dict] = Field(default_factory=list)
    on_file: list[dict] = Field(default_factory=list)


class CompareData(_Data):
    comparison: list[BidRow]
    requirements: list[RequirementRow]


class LeadTimeData(_Data):
    bids: list[LeadBidRow]
    order_date: str
    need_by: str | None
    needs_human: bool


class RecommendationData(_Data):
    recommended_quotation_id: str | None
    excluded: list[dict] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)


class PurchaseOrderData(_Data):
    purchase_order: dict | None = None


class VendorsData(_Data):
    vendors: list[dict]


class ScheduleData(_Data):
    affected: list[dict]


class InvestigateData(_Data):
    answer: str = ""
    needs_human: bool = False


class RisksData(_Data):
    risks: list[dict]


class RecoveryData(_Data):
    options: list


class LateData(_Data):
    items: list[dict]


class LinkData(_Data):
    items: list[dict]
    limits: list[str]


class BriefingData(_Data):
    sections: list[dict]


class ActionsData(_Data):
    rows: list[dict]
    table: dict


class CoverageData(_Data):
    result_ids: list[str]
    matching: list[dict]
    others: int = Field(ge=0)


class TriageData(_Data):
    emails: list[dict]
    flagged: list[dict]


class DraftsData(_Data):
    drafts: list[dict]


class SendData(_Data):
    sent: list[dict]
    rejected: list[str]


class RepliesData(_Data):
    replies: list[dict]


class RecordUpdateData(_Data):
    applied: list[dict]
    delivery_changed: bool


class ReportData(_Data):
    report_markdown: str = Field(min_length=1)


# ---------------------------------------------------------------- the contract itself
@dataclass(frozen=True)
class SpecialistContract:
    skill: str
    specialist: str | None  # None = Amber (the conductor) does it itself
    input_model: type[BaseModel]
    data_model: type[BaseModel]
    version: str = VERSION

    @property
    def label(self) -> str:
        return f"{self.skill}@{self.version}"

    def check_input(self, params: dict | None) -> BaseModel:
        try:
            return self.input_model.model_validate(params or {})
        except ValidationError as e:
            raise ContractError(f"Input breaks the {self.label} contract: {_errors(e)}") from None

    def check_output(self, result: Any) -> StepOutput:
        d = result.to_dict() if hasattr(result, "to_dict") else dict(result)
        try:
            out = StepOutput.model_validate(d)
            if not out.status.startswith("waiting"):
                self.data_model.model_validate(out.data)
        except ValidationError as e:
            raise ContractError(f"Output breaks the {self.label} contract: {_errors(e)}") from None
        return out

    def describe(self) -> dict:
        return {"skill": self.skill, "specialist": self.specialist, "version": self.version,
                "input_schema": self.input_model.model_json_schema(),
                "data_schema": self.data_model.model_json_schema()}


def _c(skill: str, specialist: str | None, inp: type[BaseModel], data: type[BaseModel]) -> SpecialistContract:
    return SpecialistContract(skill, specialist, inp, data)


CONTRACTS: dict[str, SpecialistContract] = {c.skill: c for c in [
    _c("review_attachments", "document", DocumentsIn, AttachmentsData),
    _c("locate_document", "analyst", LocateIn, LocateData),
    _c("search_project_records", "document", QueryIn, SearchData),
    _c("check_technical_specs", "document", PackageIn, SpecData),
    _c("find_overdue_submittals", "document", OverdueIn, OverdueData),
    _c("check_missing_documents", "document", NoInput, MissingDocsData),
    _c("review_delivery_status", "procurement", NoInput, DeliveryData),
    _c("compare_quotations", "procurement", PackageIn, CompareData),
    _c("check_lead_times", None, GoalIn, LeadTimeData),
    _c("identify_responsible_vendors", "communication", ChaseIn, VendorsData),
    _c("link_late_items", "schedule", NoInput, LinkData),
    _c("project_briefing", "schedule", BriefingIn, BriefingData),
    _c("meeting_actions", "schedule", ActionsIn, ActionsData),
    _c("check_late_items", "communication", LateIn, LateData),
    _c("check_record_coverage", "analyst", CoverageIn, CoverageData),
    _c("triage_inbound_emails", "communication", NoInput, TriageData),
    _c("analyse_schedule_impact", "schedule", ScheduleIn, ScheduleData),
    _c("investigate", "analyst", NoInput, InvestigateData),
    _c("assess_risks", "risk", NoInput, RisksData),
    _c("purchase_recommendation", "procurement", GoalIn, RecommendationData),
    _c("recovery_plan", "schedule", NoInput, RecoveryData),
    _c("draft_purchase_order", "procurement", GoalIn, PurchaseOrderData),
    _c("draft_vendor_emails", "communication", NoInput, DraftsData),
    _c("send_approved_emails", "communication", NoInput, SendData),
    _c("track_vendor_replies", "communication", NoInput, RepliesData),
    _c("update_project_records", "document", NoInput, RecordUpdateData),
    _c("final_report", None, NoInput, ReportData),
]}

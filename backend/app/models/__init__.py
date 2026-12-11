"""Importing this package registers every table with SQLAlchemy's Base."""
from app.models.activity import ActivityLog, Notification
from app.models.agent_turn import AgentTurn
from app.models.approval import ApprovalRequest, ApproverAbsence, ExternalResponse, SimulationClock
from app.models.clarification import ClarificationRequest
from app.models.conflict import SpecialistConflict
from app.models.job import (
    AgentExecution, Job, JobEvent, JobPlan, JobStep, SavedJobState, ToolExecution,
)
from app.models.project import (
    DeliveryRecord, EmailMessage, Project, ProjectDocument, PurchaseOrder,
    Quotation, ScheduleActivity, Submittal, Vendor, VendorDeliveryHistory,
)
from app.models.mail_import import MailImportKey
from app.models.record_source import RecordSource
from app.models.user import AppSetting, User

__all__ = [
    "AppSetting", "ApproverAbsence", "ClarificationRequest", "VendorDeliveryHistory",
    "ActivityLog", "AgentExecution", "AgentTurn", "ApprovalRequest", "DeliveryRecord", "EmailMessage",
    "ExternalResponse", "Job", "MailImportKey", "JobEvent", "JobPlan", "JobStep", "Notification", "Project",
    "ProjectDocument", "PurchaseOrder", "Quotation", "RecordSource", "SavedJobState", "ScheduleActivity", "SimulationClock", "SpecialistConflict",
    "Submittal", "ToolExecution", "User", "Vendor",
]

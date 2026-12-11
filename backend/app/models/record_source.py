"""Where a record came from: the file, sheet and row of the register it was imported from.

One row per imported record (the latest import that created or changed it). It is a separate table, so the
record tables keep their shape and old databases only gain a new table (create_all adds it).
The quote is the row's text exactly as the document reader extracted it, so a citation built from this row can
be checked against the stored document (app/citations.py, page 1).
"""
from datetime import datetime

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.common import new_id, utcnow


class RecordSource(Base):
    __tablename__ = "record_sources"
    __table_args__ = (UniqueConstraint("project_id", "record_type", "record_id", name="uq_record_source"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("src"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    record_type: Mapped[str]  # vendor | submittal | purchase_order | delivery | schedule_activity
    record_id: Mapped[str] = mapped_column(index=True)
    document_id: Mapped[str | None]  # no foreign key: deleting the file must not be blocked by its citations
    filename: Mapped[str]
    sheet: Mapped[str | None]  # None for a CSV file
    row: Mapped[int] = mapped_column(Integer)  # 1-based row number in the file
    source: Mapped[str]  # "Submittals.xlsx, sheet Log, row 14"
    quote: Mapped[str | None] = mapped_column(Text)  # the row's text as extracted
    action: Mapped[str] = mapped_column(default="created")  # created | updated
    approval_id: Mapped[str | None]
    imported_at: Mapped[datetime] = mapped_column(default=utcnow)

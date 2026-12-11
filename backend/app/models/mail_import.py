"""One row per imported email, so importing the same mail again adds nothing and replies can find their thread.

`key` is "mid:<message-id>" when the mail has a Message-ID, else "sha:<hash of the raw bytes>". It is a separate
table so the mailbox table keeps its shape (old databases only gain a new table; create_all adds it).
"""
from datetime import datetime

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.common import new_id, utcnow


class MailImportKey(Base):
    __tablename__ = "mail_import_keys"
    __table_args__ = (UniqueConstraint("project_id", "key", name="uq_mail_import_key"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: new_id("mik"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    key: Mapped[str]
    email_id: Mapped[str]  # no foreign key: deleting a message must not be blocked by its import record
    thread_id: Mapped[str]
    source_file: Mapped[str] = mapped_column(default="")
    imported_at: Mapped[datetime] = mapped_column(default=utcnow)

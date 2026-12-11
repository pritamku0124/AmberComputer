"""Import a user's own register (Excel or CSV) as project records, by key, after approval.

    POST /api/projects/{id}/imports/preview            multipart file (+ record_type)   the diff, writes nothing
    POST /api/projects/{id}/imports                    multipart file (+ record_type)   the diff + ONE approval request
    POST /api/projects/{id}/imports/{approval_id}/apply                                 apply a decided import (safe to repeat)
    GET  /api/projects/{id}/imports                                                     the import requests of this project
    GET  /api/projects/{id}/imports/sources?record_type=&record_id=                     where a record came from (file, sheet, row)
    POST /api/projects/{id}/imports/mail                multipart file (.eml, .mbox or a .zip of .eml)  real email into the mailbox

record_type is auto (detect each sheet's register type from its headers), vendor, submittal, purchase_order,
delivery or schedule_activity. Records change only when the approval is approved: POST /api/approvals/{id}/decision
(Approvals page, the Import dialog or MCP), exactly as for every other action. The apply endpoint exists for a
decision made before this server started watching it; it never applies an import that is not approved.

Mail import (see app/services/mail_import.py) only adds inbound mailbox rows and attachment documents: it sends nothing
and changes no record, so it needs no approval. Importing the same mail twice adds nothing.
"""
import logging
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes.documents import _resolve, create_document
from app.database import get_db
from app.models import ApprovalRequest, Project, ProjectDocument
from app.services.documents import DocumentError, file_format
from app.services.mail_import import MAX_UPLOAD_BYTES, MailImportError, import_mail
from app.services.tracker_import import (
    ImportProblem, SourceFile, _is_import, citation_for, load_upload, preview_import, propose_import, scratch_dir,
    settle, source_for)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["imports"])
RecordType = Literal["auto", "vendor", "submittal", "purchase_order", "delivery", "schedule_activity"]
BAD_FILE = "Could not read this file. Check that it is a plain Excel (.xlsx) or CSV register."


def _project(db: Session, project_id: str) -> Project:
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    return project


@router.post("/projects/{project_id}/imports/mail")
def import_mail_file(project_id: str, file: UploadFile = File(...), db: Session = Depends(get_db)) -> dict:
    """Import real email: .eml, .mbox or a .zip of .eml. Counts: imported, duplicates skipped, unmatched senders,
    attachments. Same file again: nothing is added."""
    project = _project(db, project_id)
    data = file.file.read(MAX_UPLOAD_BYTES + 1)  # a plain def: FastAPI runs it in a worker thread, not the event loop
    try:
        return import_mail(db, project, file.filename or "mail", data)
    except MailImportError as e:
        raise HTTPException(422, str(e)) from e


@router.post("/projects/{project_id}/imports/preview")
async def preview(project_id: str, file: UploadFile = File(...), record_type: RecordType = Form("auto"),
                  db: Session = Depends(get_db)) -> dict:
    """What the file would do. Nothing is stored: not the file, not an approval, not a record."""
    _project(db, project_id)
    data = await file.read()
    with scratch_dir() as folder:
        try:
            src = load_upload(file.filename or "register", data, Path(folder))
            return preview_import(db, project_id, src, record_type)
        except (ImportProblem, DocumentError) as e:
            raise HTTPException(422, str(e)) from e
        except Exception as e:  # noqa: BLE001  an unexpected parse failure is a bad file, not a server error
            logger.warning("Register preview could not read the file: %s", e, exc_info=True)
            raise HTTPException(422, BAD_FILE) from e


def _drop(db: Session, doc: ProjectDocument, path: Path | None) -> None:
    """The file was only uploaded for this import and no request was made: keep no copy. Never raises."""
    try:
        db.delete(doc)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
    try:
        if path:
            path.unlink(missing_ok=True)
    except OSError:
        pass


@router.post("/projects/{project_id}/imports")
async def propose(project_id: str, file: UploadFile = File(...), record_type: RecordType = Form("auto"),
                  db: Session = Depends(get_db)) -> dict:
    """The diff plus ONE approval request. The file is kept (as a tracker document) so every record can cite it."""
    project = _project(db, project_id)
    data = await file.read()
    try:
        if file_format(file.filename or "register") not in ("xlsx", "csv"):  # before anything is stored
            raise ImportProblem("Only Excel (.xlsx) and CSV files can be imported as a register.")
        doc = create_document(db, project, file.filename or "register", data, doc_type="tracker")
    except (DocumentError, ImportProblem) as e:
        raise HTTPException(422, str(e)) from e
    path = _resolve(doc)
    try:
        out = propose_import(db, project, doc, path, record_type)
    except (ImportProblem, DocumentError) as e:
        db.commit()
        _drop(db, doc, path)
        raise HTTPException(422, str(e)) from e
    except Exception as e:  # noqa: BLE001
        logger.warning("Register import could not read the file: %s", e, exc_info=True)
        db.rollback()
        try:
            if path:
                path.unlink(missing_ok=True)
        except OSError:
            pass
        raise HTTPException(422, BAD_FILE) from e
    db.commit()
    if out["status"] != "proposed":  # nothing to approve, so no copy of the file is kept
        _drop(db, doc, path)
        return {**out, "document_id": None}
    return {**out, "document_id": doc.id}


def _import_approval(db: Session, project_id: str, approval_id: str) -> ApprovalRequest:
    a = db.get(ApprovalRequest, approval_id)
    if a is None or a.project_id != project_id or not _is_import(a):
        raise HTTPException(404, "Import request not found in this project")
    return a


@router.post("/projects/{project_id}/imports/{approval_id}/apply")
def apply(project_id: str, approval_id: str, db: Session = Depends(get_db)) -> dict:
    """Apply an import that has been APPROVED. Pending or rejected: refused. Already applied: nothing happens."""
    a = _import_approval(db, project_id, approval_id)
    if a.status in ("pending", "rejected"):
        raise HTTPException(409, f"This import is {a.status}. Only an approved import can be applied.")
    if a.status == "failed":
        raise HTTPException(409, a.decision_note or "This import could not be applied.")
    out = settle(a.id)
    db.expire_all()
    a = db.get(ApprovalRequest, approval_id)
    if out is None or out.get("status") == "failed":
        raise HTTPException(409, (out or {}).get("error") or "This import could not be applied.")
    return {**out, "approval_status": a.status, "approval_id": a.id, "job_id": a.job_id}


@router.get("/projects/{project_id}/imports")
def list_imports(project_id: str, db: Session = Depends(get_db)) -> list[dict]:
    _project(db, project_id)
    out = []
    stmt = select(ApprovalRequest).where(ApprovalRequest.project_id == project_id,
                                         ApprovalRequest.action_type == "update_record").order_by(
        ApprovalRequest.created_at.desc())
    for a in list(db.scalars(stmt)):
        if not _is_import(a):
            continue
        if a.status == "approved":  # decided, but not applied yet (decided before this server was watching)
            settle(a.id)
            db.refresh(a)
        meta = a.proposed_changes["import"]
        out.append({"approval_id": a.id, "job_id": a.job_id, "status": a.status, "title": a.title,
                    "filename": meta["filename"], "counts": meta["counts"], "created_at": a.created_at,
                    "executed_at": a.executed_at})
    return out


@router.get("/projects/{project_id}/imports/sources")
def record_source(project_id: str, record_type: str = Query(...), record_id: str = Query(...),
                  db: Session = Depends(get_db)) -> dict:
    """The file, sheet and row an imported record came from, and the citation a report can use for it."""
    _project(db, project_id)
    s = source_for(db, project_id, record_type, record_id)
    if s is None:
        raise HTTPException(404, "This record was not imported from a file")
    return {"record_type": s.record_type, "record_id": s.record_id, "document_id": s.document_id,
            "filename": s.filename, "sheet": s.sheet, "row": s.row, "source": s.source, "action": s.action,
            "approval_id": s.approval_id, "imported_at": s.imported_at,
            "citation": citation_for(db, project_id, record_type, record_id)}

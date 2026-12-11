// Calls for the register import. Kept next to the import dialog so the shared client stays small.
import { approverHeaders } from "../../api/client";

export type RecordType = "auto" | "vendor" | "submittal" | "purchase_order" | "delivery" | "schedule_activity";

export interface ImportItem {
  row: number; sheet: string; source: string; key?: string | null; ref?: string; reason?: string;
  record_type?: string; fields?: Record<string, unknown>; field?: string; old?: unknown; new?: unknown;
  column?: string; excerpt?: string; action?: string;
}

export interface ImportDiff {
  status: "preview" | "proposed" | "no_changes" | "already_pending";
  message?: string;
  filename: string;
  document_id: string | null;
  record_type: string;
  record_types: string[];
  sheet: string;
  header_row: number;
  columns: { key: string; mapped: Record<string, string>; ignored: string[] };
  creates: ImportItem[];
  changes: ImportItem[];
  new_rows: ImportItem[];
  unparseable: ImportItem[];
  flagged: ImportItem[];
  counts: { rows_read: number; created: number; rows_with_changes: number; field_changes: number; unchanged_rows: number };
  approval: { id: string; job_id: string } | null;
  truncated: boolean;
}

export interface Decided { id: string; status: string; job_id: string; decision_note?: string | null }

async function call<T>(path: string, init: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, init);
  } catch {
    throw new Error("Amber's server is not reachable. Is the backend running on port 8000?");
  }
  if (!res.ok) {
    const body = (await res.json().catch(() => ({}))) as { detail?: unknown };
    const d = body.detail;
    throw new Error(typeof d === "string" ? d : Array.isArray(d) && d[0]?.msg ? String(d[0].msg) : `Request failed (${res.status})`);
  }
  return (await res.json()) as T;
}

function form(file: File, recordType: RecordType): FormData {
  const f = new FormData();
  f.append("file", file);
  f.append("record_type", recordType);
  return f;
}

export const importApi = {
  preview: (projectId: string, file: File, recordType: RecordType) =>
    call<ImportDiff>(`/projects/${encodeURIComponent(projectId)}/imports/preview`, { method: "POST", body: form(file, recordType) }),
  propose: (projectId: string, file: File, recordType: RecordType) =>
    call<ImportDiff>(`/projects/${encodeURIComponent(projectId)}/imports`, { method: "POST", body: form(file, recordType) }),
  decide: (approvalId: string, decision: "approve" | "reject") =>
    call<Decided>(`/approvals/${encodeURIComponent(approvalId)}/decision`, {
      method: "POST", headers: { "Content-Type": "application/json", ...approverHeaders() }, body: JSON.stringify({ decision }),
    }),
};

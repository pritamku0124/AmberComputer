import { FileSearch, Search, Upload } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../../api/client";
import { timeAgo } from "../../lib/format";
import { useApi } from "../../lib/useApi";
import { ImportRegister } from "../imports/ImportRegister";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { EmptyState, ErrorState, LoadingState } from "../ui/States";
import { DocumentPreview } from "./DocumentPreview";
import { DOC_TYPES, FileIcon, formatBytes } from "./FileIcon";
import { UploadDropzone } from "./UploadDropzone";

/** Search, filter, preview and upload a project's documents. */
export function DocumentBrowser({ projectId, openId, onOpenChange }: {
  projectId: string; openId?: string | null; onOpenChange?: (id: string | null) => void;
}) {
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [docType, setDocType] = useState("");
  const [fmt, setFmt] = useState("");
  const [showUpload, setShowUpload] = useState(false);
  const [selected, setSelected] = useState<string | null>(openId ?? null);

  useEffect(() => { const t = setTimeout(() => setDebounced(q.trim()), 300); return () => clearTimeout(t); }, [q]);
  useEffect(() => { if (openId) setSelected(openId); }, [openId]);
  const { data, error, loading, reload } = useApi(
    () => api.documents(projectId, { q: debounced, doc_type: docType, file_format: fmt }), [projectId, debounced, docType, fmt]);

  const open = (id: string | null) => { setSelected(id); onOpenChange?.(id); };

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-end">
        <label className="relative flex-1">
          <span className="sr-only">Search documents</span>
          <Search size={16} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted" />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search inside documents, e.g. busbar, warranty, AHU…"
                 className="w-full rounded-lg border border-line bg-surface py-2 pl-9 pr-3 text-sm placeholder:text-muted/70 focus:border-accent focus:outline-none" />
        </label>
        <div className="grid grid-cols-2 gap-2 sm:flex">
          <select aria-label="Document type" value={docType} onChange={(e) => setDocType(e.target.value)}
                  className="rounded-lg border border-line bg-surface px-3 py-2 text-sm">
            <option value="">All types</option>
            {[...DOC_TYPES, "job_attachment"].map((t) => <option key={t} value={t}>{t.replace("_", " ")}</option>)}
          </select>
          <select aria-label="File format" value={fmt} onChange={(e) => setFmt(e.target.value)}
                  className="rounded-lg border border-line bg-surface px-3 py-2 text-sm">
            <option value="">All formats</option>
            {["pdf", "docx", "xlsx", "csv", "txt"].map((f) => <option key={f} value={f}>{f.toUpperCase()}</option>)}
          </select>
          <Button className="col-span-2 sm:col-span-1" variant={showUpload ? "secondary" : "primary"} onClick={() => setShowUpload((s) => !s)}>
            <Upload size={15} /> Upload
          </Button>
          <ImportRegister projectId={projectId} onDone={() => reload()} />
        </div>
      </div>

      {showUpload && <UploadDropzone projectId={projectId} onUploaded={() => reload()} />}
      {error && <ErrorState message={error} onRetry={reload} />}

      {loading && !data ? <LoadingState /> : data && data.length ? (
        <ul className="divide-y divide-line overflow-hidden rounded-xl border border-line">
          {data.map((d) => (
            <li key={d.id}>
              <button onClick={() => open(d.id)} className="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-card-hover">
                <FileIcon format={d.file_format} />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium">{d.title}</p>
                  <p className="truncate text-xs text-muted">{d.filename} · {formatBytes(d.size_bytes)} · {timeAgo(d.uploaded_at)}</p>
                </div>
                <div className="hidden shrink-0 gap-1.5 sm:flex">
                  {d.meta.warning && <Badge tone="wait">needs attention</Badge>}
                  {d.source === "job_attachment" && <Badge tone="ai">attachment</Badge>}
                  <Badge tone="neutral">{d.doc_type}</Badge>
                </div>
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState icon={FileSearch} title={debounced || docType || fmt ? "No documents match" : "No documents yet"}>
          {debounced ? "Try a different word, or clear the filters." : "Upload PDFs, Word, Excel, CSV or text files so Amber can use them."}
        </EmptyState>
      )}
      {data && <p className="text-xs text-muted">{data.length} document(s){debounced && ` containing “${debounced}”`}</p>}

      {selected && <DocumentPreview id={selected} highlight={debounced} onClose={() => open(null)} onDeleted={reload} />}
    </div>
  );
}

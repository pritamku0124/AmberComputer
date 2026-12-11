import { AlertTriangle, CheckCircle2, ChevronDown, FileSpreadsheet, ShieldAlert, Upload } from "lucide-react";
import { useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { Badge } from "../ui/Badge";
import { Button, buttonClass } from "../ui/Button";
import { Modal } from "../ui/Modal";
import { importApi, type Decided, type ImportDiff, type ImportItem, type RecordType } from "./importApi";

const TYPES: [RecordType, string][] = [
  ["auto", "Detect automatically"], ["vendor", "Vendors"], ["submittal", "Submittals"], ["purchase_order", "Purchase orders"],
  ["delivery", "Deliveries"], ["schedule_activity", "Schedule activities"],
];
const label = (s: string) => s.replace(/_/g, " ");
const show = (v: unknown) => (v === null || v === undefined || v === "" ? "empty" : String(v));

function Tile({ name, value, tone, hint }: { name: string; value: number; tone: string; hint: string }) {
  return (
    <div className="rounded-lg bg-surface px-3 py-2" title={hint}>
      <p className="text-[11px] text-muted">{name}</p>
      <p className={`text-xl font-semibold ${value ? tone : "text-muted"}`}>{value}</p>
    </div>
  );
}

function Section({ title, count, tone, hint, children }: {
  title: string; count: number; tone: "ok" | "wait" | "err" | "accent"; hint: string; children: ReactNode;
}) {
  if (!count) return null;
  return (
    <details className="group rounded-lg border border-line bg-surface" title={hint}>
      <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-3 py-2 text-sm font-medium">
        <span className="flex items-center gap-2">{title} <Badge tone={tone}>{count}</Badge></span>
        <ChevronDown size={15} className="text-muted transition-transform group-open:rotate-180" />
      </summary>
      <div className="max-h-56 overflow-y-auto border-t border-line px-3 py-2 text-xs">{children}</div>
    </details>
  );
}

/** What the file would do, per row. Every line names its file, sheet and row. */
export function ImportDiffView({ diff }: { diff: ImportDiff }) {
  const skipped = [...diff.unparseable, ...diff.new_rows.map((n) => ({ ...n, reason: n.action ?? "Not in this project" }))];
  const rowsChanged = new Set(diff.changes.map((c) => c.row)).size;
  const mapped = Object.entries(diff.columns?.mapped ?? {});
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-4 gap-2">
        <Tile name="New" value={diff.creates.length} tone="text-ok" hint="Records that will be created" />
        <Tile name="Updated" value={rowsChanged} tone="text-accent" hint="Existing records matched by key that will change" />
        <Tile name="Skipped" value={skipped.length} tone="text-wait" hint="Rows Amber could not use, with the reason" />
        <Tile name="Flagged" value={diff.flagged.length} tone="text-err" hint="Cells that look like instructions. They are ignored." />
      </div>
      {mapped.length > 0 && (
        <p className="text-xs text-muted" title="Columns were matched to fields by their header names">
          Key: <span className="text-ink">{diff.columns.key}</span>
          {" · "}{mapped.map(([f, h]) => `${h} -> ${label(f)}`).join(" · ")}
        </p>
      )}
      <Section title="New records" count={diff.creates.length} tone="ok" hint="Created only after you approve">
        <ul className="space-y-1.5">
          {diff.creates.map((c: ImportItem, i) => (
            <li key={i}>
              <span className="font-medium text-ink">{c.ref}</span>
              <span className="text-muted"> · {Object.entries(c.fields ?? {}).slice(0, 4).map(([k, v]) => `${label(k)} ${show(v)}`).join(" · ")}</span>
              <span className="block text-[11px] text-muted/80">{c.source}</span>
            </li>
          ))}
        </ul>
      </Section>
      <Section title="Updates" count={diff.changes.length} tone="accent" hint="Current value, then the new one">
        <ul className="space-y-1.5">
          {diff.changes.map((c, i) => (
            <li key={i}>
              <span className="font-medium text-ink">{c.ref}</span>
              <span className="text-muted"> {label(c.field ?? "")}: {show(c.old)} <span className="text-accent">-&gt; {show(c.new)}</span></span>
              <span className="block text-[11px] text-muted/80">{c.source}</span>
            </li>
          ))}
        </ul>
      </Section>
      <Section title="Skipped rows" count={skipped.length} tone="wait" hint="Nothing is written for these rows">
        <ul className="space-y-1">
          {skipped.map((s, i) => (
            <li key={i} className="text-muted"><span className="text-ink">{s.source}{s.key ? ` (${s.key})` : ""}</span>: {s.reason}</li>
          ))}
        </ul>
      </Section>
      <Section title="Flagged cells" count={diff.flagged.length} tone="err" hint="Text that tries to give Amber orders. It is treated as data and ignored.">
        <ul className="space-y-1">
          {diff.flagged.map((f, i) => (
            <li key={i} className="flex gap-2 text-err">
              <ShieldAlert size={13} className="mt-0.5 shrink-0" />
              <span className="min-w-0">{f.source}, {f.column}: ignored
                {f.excerpt && <span className="block truncate text-muted">&ldquo;{f.excerpt}&rdquo;</span>}
              </span>
            </li>
          ))}
        </ul>
      </Section>
      {diff.truncated && <p className="text-xs text-wait">Only the first rows were read.</p>}
    </div>
  );
}

/** Button + dialog: choose a register, preview it, ask for approval, approve. Nothing is written before approval. */
export function ImportRegister({ projectId, onDone }: { projectId: string; onDone?: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant="secondary" onClick={() => setOpen(true)}
              title="Upload your own submittal log, PO register, delivery log, vendor list or schedule (xlsx or csv)">
        <FileSpreadsheet size={15} /> Import register
      </Button>
      {open && <ImportDialog projectId={projectId} onClose={() => { setOpen(false); onDone?.(); }} />}
    </>
  );
}

function ImportDialog({ projectId, onClose }: { projectId: string; onClose: () => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [type, setType] = useState<RecordType>("auto");
  const [preview, setPreview] = useState<ImportDiff | null>(null);
  const [asked, setAsked] = useState<ImportDiff | null>(null);
  const [decided, setDecided] = useState<Decided | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const run = async <T,>(job: () => Promise<T>, then: (v: T) => void) => {
    setBusy(true);
    setError(null);
    try { then(await job()); } catch (e) { setError(e instanceof Error ? e.message : "Could not read this file"); } finally { setBusy(false); }
  };

  const nothing = !!preview && preview.creates.length + preview.changes.length === 0;
  const waiting = asked?.status === "proposed" || asked?.status === "already_pending";

  return (
    <Modal title="Import register" onClose={onClose} wide={!!preview}>
      <div className="space-y-4 p-5">
        {decided ? (
          <div className="flex flex-col items-center gap-3 py-4 text-center">
            {decided.status === "executed" ? <CheckCircle2 size={28} className="text-ok" /> : <AlertTriangle size={28} className="text-wait" />}
            <p className="font-medium">
              {decided.status === "executed" ? "Imported" : decided.status === "rejected" ? "Rejected, nothing changed" : "Could not import"}
            </p>
            {decided.status === "failed" && decided.decision_note && <p className="text-xs text-err">{decided.decision_note}</p>}
            <Button onClick={onClose}>Close</Button>
          </div>
        ) : asked && waiting ? (
          <div className="space-y-4">
            <ImportDiffView diff={asked} />
            <p className="text-xs text-muted">Nothing changes until you approve.</p>
            {error && <p className="flex items-start gap-2 text-sm text-err"><AlertTriangle size={15} className="mt-0.5 shrink-0" />{error}</p>}
            <div className="flex flex-col gap-2 sm:flex-row sm:justify-end">
              <Link to="/approvals" onClick={onClose} className={buttonClass("ghost")}>Decide later</Link>
              <Button variant="secondary" disabled={busy} onClick={() => run(() => importApi.decide(asked.approval!.id, "reject"), setDecided)}>Reject</Button>
              <Button disabled={busy} onClick={() => run(() => importApi.decide(asked.approval!.id, "approve"), setDecided)}>
                {busy ? "Importing…" : "Approve and import"}
              </Button>
            </div>
          </div>
        ) : asked ? (
          <div className="flex flex-col items-center gap-3 py-4 text-center">
            <CheckCircle2 size={28} className="text-ok" />
            <p className="font-medium">Already up to date</p>
            <Button onClick={onClose}>Close</Button>
          </div>
        ) : (
          <>
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <input ref={inputRef} type="file" accept=".xlsx,.csv" className="hidden" aria-label="Register file"
                       onChange={(e) => { setFile(e.target.files?.[0] ?? null); setPreview(null); setError(null); }} />
                <button type="button" onClick={() => inputRef.current?.click()} title="Excel (.xlsx) or CSV"
                        className="flex w-full items-center gap-2 rounded-lg border border-dashed border-line bg-surface px-3 py-2 text-sm hover:bg-card-hover">
                  <Upload size={15} className="shrink-0 text-accent" />
                  <span className={`truncate ${file ? "text-ink" : "text-muted"}`}>{file ? file.name : "Choose file"}</span>
                </button>
              </div>
              <select value={type} onChange={(e) => { setType(e.target.value as RecordType); setPreview(null); }} aria-label="Register type"
                      className="block w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm focus:border-accent focus:outline-none">
                {TYPES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </select>
            </div>
            {preview && (
              <div className="space-y-3">
                <p className="flex flex-wrap items-center gap-2 text-xs text-muted">
                  <Badge tone="ai">{preview.record_types.map(label).join(" + ")}</Badge>
                  <span>Sheet: {preview.sheet}</span>
                </p>
                <ImportDiffView diff={preview} />
                {nothing && <p className="text-sm text-muted">Already up to date</p>}
              </div>
            )}
            {error && <p className="flex items-start gap-2 text-sm text-err"><AlertTriangle size={15} className="mt-0.5 shrink-0" />{error}</p>}
            <div className="flex flex-col gap-2 sm:flex-row sm:justify-end">
              <Button variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
              {preview && !nothing ? (
                <Button disabled={busy} onClick={() => file && run(() => importApi.propose(projectId, file, type), setAsked)}>
                  {busy ? "Sending…" : "Ask for approval"}
                </Button>
              ) : (
                <Button disabled={!file || busy} onClick={() => file && run(() => importApi.preview(projectId, file, type), setPreview)}>
                  {busy ? "Reading…" : "Preview"}
                </Button>
              )}
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}

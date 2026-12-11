import { FileSearch, Mail, X } from "lucide-react";
import { createContext, useContext, useEffect, useState } from "react";
import { api } from "../../api/client";
import type { EmailSource, Evidence } from "../../api/types";
import { useProject } from "../../context/ProjectContext";
import { formatDateTime } from "../../lib/format";

/** The project a source belongs to (an email is only shown through its own project). Falls back to the selected one. */
export const SourceProjectContext = createContext<string | null>(null);

/** Short text for a chip: the file and page, or the record's label. */
function chipText(e: Evidence): string {
  const label = e.label ?? "";
  if (e.type === "document" && e.page) return `${(e.source ?? "").replace(/\.[a-z0-9]+$/i, "") || label} p.${e.page}`;
  return label;
}

/** A small source chip. Hover shows the quote; click opens the side panel with the exact quote. */
export function SourceChip({ e }: { e: Evidence }) {
  const [open, setOpen] = useState(false);
  const Icon = e.type === "email" ? Mail : FileSearch;
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}
              title={e.quote ? `“${e.quote}” (${e.source ?? ""}${e.page ? `, p.${e.page}` : ""})` : `${e.label ?? ""} (${e.source ?? ""})`}
              className="inline-flex max-w-[16rem] items-center gap-1 rounded-md border border-line bg-surface px-1.5 py-0.5 text-[11px] text-muted hover:border-ai/50 hover:text-ink">
        <Icon size={11} className="shrink-0 text-ai" /> <span className="truncate">{chipText(e)}</span>
      </button>
      {open && <SourcePanel e={e} onClose={() => setOpen(false)} />}
    </>
  );
}

export function SourceChips({ items, max = 4 }: { items: Evidence[]; max?: number }) {
  const [all, setAll] = useState(false);
  if (!items.length) return null;
  const shown = all ? items : items.slice(0, max);
  return (
    <span className="mt-1 flex flex-wrap items-center gap-1">
      {shown.map((e, i) => <SourceChip key={`${e.type}${e.id}${e.page ?? ""}${i}`} e={e} />)}
      {!all && items.length > max && (
        <button type="button" onClick={() => setAll(true)} className="text-[11px] text-muted underline">+{items.length - max}</button>
      )}
    </span>
  );
}

function SourcePanel({ e, onClose }: { e: Evidence; onClose: () => void }) {
  const [mail, setMail] = useState<EmailSource | null>(null);
  const [mailError, setMailError] = useState(false);
  const ctxProject = useContext(SourceProjectContext);
  const selected = useProject().project?.id ?? null;
  const projectId = ctxProject ?? selected;
  useEffect(() => {
    const onKey = (k: KeyboardEvent) => k.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);
  useEffect(() => {
    if (e.type !== "email") return;
    if (!projectId) return void setMailError(true);
    api.emailSource(e.id, projectId).then(setMail).catch(() => setMailError(true));
  }, [e.type, e.id, projectId]);

  return (
    <div className="fixed inset-0 z-50 bg-black/40" onMouseDown={onClose}>
      <aside role="dialog" aria-label="Source" onMouseDown={(ev) => ev.stopPropagation()}
             className="absolute inset-y-0 right-0 flex w-full max-w-md flex-col border-l border-line bg-card shadow-2xl">
        <div className="flex items-center justify-between gap-3 border-b border-line px-5 py-4">
          <h2 className="min-w-0 truncate text-sm font-semibold">Source</h2>
          <button onClick={onClose} aria-label="Close" className="rounded-md p-1.5 text-muted hover:bg-card-hover hover:text-ink"><X size={18} /></button>
        </div>
        <div className="space-y-4 overflow-y-auto p-5 text-sm">
          <p className="font-medium">{e.label ?? ""}</p>
          {e.type === "email" ? (
            <div className="space-y-1 text-xs text-muted">
              {mail ? (
                <>
                  <p><span className="text-ink">{mail.subject}</span></p>
                  <p>From {mail.from} to {mail.to} · {formatDateTime(mail.sent_at)}{mail.is_simulated && " · simulated"}</p>
                </>
              ) : <p>{mailError ? `Email ${e.id} (${e.source ?? ""})` : "Loading…"}</p>}
            </div>
          ) : (
            <p className="text-xs text-muted">
              {e.type === "document" ? "Document" : "Record"}: <span className="break-all text-ink">{e.source || e.id}</span>{e.page ? ` · page ${e.page}` : ""}{e.row ? ` · ${e.row}` : ""}
            </p>
          )}
          {e.quote && (
            <blockquote className="break-words rounded-md border-l-2 border-ai bg-surface p-3 italic">“{e.quote}”</blockquote>
          )}
          {e.grounded && <p className="text-xs text-ok">Checked: this quote was found on the cited page.</p>}
          {mail?.body && (
            <details className="text-xs text-muted">
              <summary className="cursor-pointer">Full email</summary>
              <pre className="mt-2 whitespace-pre-wrap break-words font-sans">{mail.body}</pre>
            </details>
          )}
        </div>
      </aside>
    </div>
  );
}

/** Evidence that belongs to one finding: its label, or its id, is named in the finding. Never guesses. */
export function evidenceFor(f: { label: string; detail: string }, items: Evidence[], limit = 6): Evidence[] {
  const text = `${f.label} ${f.detail}`.toLowerCase();
  const label = f.label.toLowerCase();
  return items.filter((e) => {
    const full = (e.label ?? "").toLowerCase();
    const tail = full.split(": ").pop() ?? full;
    return full === label || tail === label || (full.length >= 6 && text.includes(full)) ||
      ((e.id ?? "").length >= 5 && !e.id.startsWith("doc_") && text.includes(e.id.toLowerCase()));
  }).slice(0, limit);
}

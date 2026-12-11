import { AlertTriangle, BriefcaseBusiness, Mail, ShieldCheck, Table2, Swords, type LucideIcon } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import type { DailyProject } from "../../api/types";
import { formatDate, formatDateTime } from "../../lib/format";
import { useApi } from "../../lib/useApi";
import { SourceChip, SourceProjectContext } from "../jobs/SourceChip";
import { Badge } from "../ui/Badge";
import { Card, CardHeader } from "../ui/Card";
import { ErrorState, LoadingState } from "../ui/States";

type Key = "emails" | "records" | "approvals" | "jobs" | "conflicts";

/** "Since yesterday": what changed since the previous business day. Tap a tile for the lines behind it. */
export function DailyCard({ projectId }: { projectId: string }) {
  const { data, error, loading, reload } = useApi(() => api.daily(projectId), [projectId]);
  const [open, setOpen] = useState<Key | null>(null);
  const p = data?.projects[0];

  return (
    <Card>
      <CardHeader title="Since yesterday"
                  subtitle={p ? `Changes since ${formatDate(p.since)}, the previous business day` : "What changed"} />
      {loading && !data ? <LoadingState /> : error ? <ErrorState message={error} onRetry={reload} /> : p && (
        <SourceProjectContext.Provider value={projectId}>
          <div className="space-y-3 p-4">
            <Tiles p={p} open={open} onOpen={(k) => setOpen(open === k ? null : k)} />
            {open && <Lines p={p} which={open} />}
          </div>
        </SourceProjectContext.Provider>
      )}
    </Card>
  );
}

function Tiles({ p, open, onOpen }: { p: DailyProject; open: Key | null; onOpen: (k: Key) => void }) {
  const tiles: { key: Key; label: string; icon: LucideIcon; n: number; note: string; hot: boolean; hint: string }[] = [
    { key: "emails", label: "New emails", icon: Mail, n: p.emails.count, note: p.emails.flagged ? `${p.emails.flagged} flagged` : "",
      hot: p.emails.flagged > 0, hint: "Emails since yesterday; flagged ones look suspicious and are never acted on" },
    { key: "records", label: "Records changed", icon: Table2, n: p.records.count, note: "", hot: false,
      hint: "Records created or updated from imports and approved updates" },
    { key: "approvals", label: "Approvals waiting", icon: ShieldCheck, n: p.approvals_waiting.count,
      note: p.approvals_waiting.new ? `${p.approvals_waiting.new} new` : "", hot: p.approvals_waiting.count > 0,
      hint: "Actions waiting for your decision" },
    { key: "jobs", label: "Jobs done", icon: BriefcaseBusiness, n: p.jobs.count,
      note: p.jobs.failed ? `${p.jobs.failed} failed` : "", hot: p.jobs.failed > 0, hint: "Jobs finished or failed since yesterday" },
    { key: "conflicts", label: "New conflicts", icon: Swords, n: p.conflicts.count,
      note: p.conflicts.needs_person ? `${p.conflicts.needs_person} need you` : "", hot: p.conflicts.needs_person > 0,
      hint: "Specialists disagreed; 'need you' means a person must decide" },
  ];
  return (
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
      {tiles.map(({ key, label, icon: Icon, n, note, hot, hint }) => (
        <button key={key} type="button" title={hint} onClick={() => onOpen(key)} aria-pressed={open === key}
                className={`rounded-lg border p-3 text-left transition-colors hover:bg-card-hover ${
                  open === key ? "border-accent/60 bg-accent/5" : "border-line bg-surface"}`}>
          <span className="flex items-center justify-between text-xs text-muted">{label}<Icon size={14} className={hot ? "text-wait" : ""} /></span>
          <span className="mt-1 block text-xl font-semibold">{n}</span>
          <span className={`block h-4 text-[11px] ${hot ? "text-wait" : "text-muted"}`}>{note}</span>
        </button>
      ))}
    </div>
  );
}

function Row({ children }: { children: ReactNode }) {
  return <li className="flex flex-wrap items-center gap-x-2 gap-y-1 px-3 py-2 text-xs">{children}</li>;
}

function Lines({ p, which }: { p: DailyProject; which: Key }) {
  const empty = <li className="px-3 py-3 text-xs text-muted">Nothing since yesterday.</li>;
  let rows: ReactNode[] = [];
  let total = 0;
  if (which === "emails") {
    total = p.emails.count;
    rows = p.emails.items.map((e) => (
      <Row key={e.id}>
        {e.flagged && <Badge tone="wait"><AlertTriangle size={11} /> flagged</Badge>}
        <span className="min-w-0 flex-1 truncate text-ink" title={e.reasons.join("; ") || e.subject}>{e.subject}</span>
        <span className="text-muted">{e.direction === "inbound" ? `from ${e.from}` : `to ${e.to}`}</span>
        <SourceChip e={{ type: "email", id: e.id, label: e.subject, source: "Mailbox" }} />
      </Row>));
  } else if (which === "records") {
    total = p.records.count;
    rows = p.records.items.map((r, i) => (
      <Row key={`${r.id}${i}`}>
        <Badge tone="neutral">{r.what}</Badge>
        <span className="min-w-0 flex-1 truncate text-ink">{r.kind} {r.id}</span>
        <span className="text-muted">{formatDateTime(r.at)}</span>
        <SourceChip e={{ type: "record", id: r.id, label: `${r.kind} ${r.id}`, source: r.source, quote: r.quote ?? undefined }} />
      </Row>));
  } else if (which === "approvals") {
    total = p.approvals_waiting.count;
    rows = p.approvals_waiting.items.map((a) => (
      <Row key={a.id}>
        {a.new && <Badge tone="accent">new</Badge>}
        <span className="min-w-0 flex-1 truncate text-ink" title={a.title}>{a.title}</span>
        <Link to="/approvals" className="text-accent underline">Review</Link>
      </Row>));
  } else if (which === "jobs") {
    total = p.jobs.count;
    rows = p.jobs.items.map((j) => (
      <Row key={j.id}>
        <Badge tone={j.status === "failed" ? "err" : "ok"}>{j.status}</Badge>
        <Link to={`/jobs/${j.id}`} className="min-w-0 flex-1 truncate text-ink underline" title={j.message}>{j.title}</Link>
      </Row>));
  } else {
    total = p.conflicts.count;
    rows = p.conflicts.items.map((c) => (
      <Row key={c.id}>
        <Badge tone={c.needs_person ? "wait" : "neutral"}>{c.needs_person ? "needs you" : "settled"}</Badge>
        <Link to={`/jobs/${c.job_id}`} className="min-w-0 flex-1 truncate text-ink underline" title={c.outcome}>{c.topic}: {c.subject}</Link>
      </Row>));
  }
  return (
    <ul className="divide-y divide-line rounded-md border border-line">
      {rows.length ? rows : empty}
      {total > rows.length && <li className="px-3 py-2 text-[11px] text-muted">+{total - rows.length} more</li>}
    </ul>
  );
}

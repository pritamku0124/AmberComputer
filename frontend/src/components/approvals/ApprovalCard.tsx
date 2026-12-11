import { AlertTriangle, Check, FolderKanban, KeyRound, Mail, PencilLine, ShoppingCart, Target, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { ApiError, api, approverToken } from "../../api/client";
import type { Approval } from "../../api/types";
import { formatDateTime, timeAgo } from "../../lib/format";
import { EvidenceList } from "../jobs/StepList";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";

const STATUS_TONE = { pending: "wait", approved: "ok", executed: "ok", rejected: "err", failed: "err", superseded: "neutral" } as const;
const STATUS_TEXT = {
  pending: "Waiting for you", approved: "Approved", executed: "Approved & done", rejected: "Rejected", failed: "Failed",
  superseded: "Out of date (replaced)", // e.g. the vendor changed the price after this was approved
};

function ProposedChanges({ a }: { a: Approval }) {
  const pc = a.proposed_changes;
  if (a.action_type === "send_email") {
    return (
      <div className="overflow-hidden rounded-lg border border-line bg-surface text-sm">
        <div className="space-y-0.5 border-b border-line px-4 py-2.5 text-xs text-muted">
          <p><span className="inline-block w-14">To</span><span className="text-ink">{pc.to}</span></p>
          <p><span className="inline-block w-14">Subject</span><span className="text-ink">{pc.subject}</span></p>
        </div>
        <pre className="whitespace-pre-wrap break-words px-4 py-3 font-sans text-xs leading-relaxed text-muted">{pc.body}</pre>
      </div>
    );
  }
  if (a.action_type === "place_purchase_order" && pc.summary) {
    return (
      <div className="space-y-2">
        <ul className="rounded-lg border border-line bg-surface px-4 py-3 text-xs text-muted">
          {pc.summary.filter((l) => !l.startsWith("Warning:")).map((l, i) => {
            const [k, ...v] = l.split(":");
            return <li key={i}><span className="inline-block w-36 text-muted">{k}</span><span className="text-ink">{v.join(":").trim()}</span></li>;
          })}
        </ul>
        {(pc.warnings ?? []).length > 0 && (
          <div className="rounded-lg border border-wait/40 bg-wait/5 px-4 py-3 text-xs">
            <p className="flex items-center gap-1.5 font-semibold text-wait"><AlertTriangle size={13} /> Read before approving</p>
            <ul className="mt-1.5 list-disc space-y-1 pl-4 text-muted">{pc.warnings!.map((w, i) => <li key={i}>{w}</li>)}</ul>
          </div>
        )}
      </div>
    );
  }
  if (pc.changes) {
    return (
      <div className="overflow-x-auto rounded-lg border border-line">
        <table className="w-full min-w-[28rem] text-left text-xs">
          <thead className="bg-surface text-muted">
            <tr><th className="px-3 py-2 font-medium">Record</th><th className="px-3 py-2 font-medium">Field</th>
              <th className="px-3 py-2 font-medium">Current</th><th className="px-3 py-2 font-medium">New</th>
              <th className="px-3 py-2 font-medium">Source</th></tr>
          </thead>
          <tbody className="divide-y divide-line">
            {pc.changes.map((c, i) => (
              <tr key={i}>
                <td className="px-3 py-2 text-ink">{c.ref}</td>
                <td className="px-3 py-2 text-muted">{c.field.replace(/_/g, " ")}</td>
                <td className="px-3 py-2 text-muted">{c.old ?? "—"}</td>
                <td className="px-3 py-2 font-medium text-accent">{c.new}</td>
                <td className="px-3 py-2 text-muted">{c.source}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  return <pre className="overflow-x-auto rounded-lg bg-surface p-3 text-xs text-muted">{JSON.stringify(pc, null, 2)}</pre>;
}

export function ApprovalCard({ a, onDecided }: { a: Approval; onDecided: () => void }) {
  const [mode, setMode] = useState<"idle" | "confirm" | "reject">("idle");
  const [understood, setUnderstood] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Set when the server needs the approver token: holds the decision to retry once it is entered.
  const [tokenFor, setTokenFor] = useState<"approve" | "reject" | null>(null);
  const [token, setToken] = useState("");

  const send = async (decision: "approve" | "reject") => {
    setBusy(true);
    setError(null);
    try {
      await api.decide(a.id, { decision, note: note || undefined, confirm_irreversible: decision === "approve" && understood });
      setTokenFor(null);
      onDecided();
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        if (approverToken.get()) setError(e.message); // a stored token was wrong: say so, ask again
        approverToken.set("");
        setTokenFor(decision);
      } else {
        setError(e instanceof Error ? e.message : "Could not save your decision");
      }
      setBusy(false);
    }
  };

  const sendWithToken = () => {
    if (!tokenFor || !token.trim()) return;
    approverToken.set(token.trim());
    setToken("");
    void send(tokenFor);
  };

  const Icon = a.action_type === "send_email" ? Mail : a.action_type === "place_purchase_order" ? ShoppingCart : PencilLine;
  const pending = a.status === "pending";

  return (
    // min-w-0: a grid item may not shrink below its content by default; this lets the
    // wide changes table scroll inside its own box on phones instead of widening the card.
    <Card className={`min-w-0 p-5 ${pending ? "border-wait/30" : ""}`}>
      <div className="flex items-start gap-3">
        <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-ai/10 text-ai"><Icon size={17} /></span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="font-medium">{a.title}</h3>
            <Badge tone={STATUS_TONE[a.status]}>{STATUS_TEXT[a.status]}</Badge>
            {a.is_irreversible
              ? <Badge tone="err"><AlertTriangle size={11} /> Cannot be undone</Badge>
              : <Badge tone="neutral">Reversible</Badge>}
          </div>
          <p className="mt-1 text-sm text-muted">{a.description}</p>
          <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
            <span className="inline-flex items-center gap-1"><FolderKanban size={12} />{a.project_name}</span>
            <span className="inline-flex items-center gap-1"><Target size={12} />{a.target}</span>
            <span>Requested {timeAgo(a.created_at)}</span>
            {a.assigned_to && (
              <span title={a.assigned_reason ?? undefined}>
                For <span className="text-ink">{a.assigned_to.name}</span>
                {a.assigned_reason && ` (${a.assigned_reason})`}
              </span>
            )}
            <Link to={`/jobs/${a.job_id}`} className="text-accent hover:underline">{a.job_title}</Link>
          </div>
        </div>
      </div>

      <div className="mt-4 space-y-4">
        <div>
          <p className="mb-1 text-xs font-semibold">Why Amber wants to do this</p>
          <p className="text-sm text-muted">{a.reason}</p>
        </div>
        <div>
          <p className="mb-1.5 text-xs font-semibold">Exactly what will happen</p>
          <ProposedChanges a={a} />
        </div>
        {a.evidence.length > 0 && (
          <div>
            <p className="mb-1.5 text-xs font-semibold">Supporting evidence</p>
            <EvidenceList items={a.evidence} />
          </div>
        )}
      </div>

      {pending ? (
        <div className="mt-5 border-t border-line pt-4">
          {mode === "idle" && (
            <div className="flex flex-col gap-2 sm:flex-row sm:justify-end">
              <Button variant="secondary" onClick={() => setMode("reject")} disabled={busy}><X size={15} /> Reject</Button>
              <Button onClick={() => (a.is_irreversible ? setMode("confirm") : send("approve"))} disabled={busy}>
                <Check size={15} /> Approve
              </Button>
            </div>
          )}

          {mode === "confirm" && (
            <div role="alertdialog" aria-labelledby={`c-${a.id}`} className="rounded-lg border border-err/40 bg-err/5 p-4">
              <p id={`c-${a.id}`} className="flex items-center gap-2 text-sm font-semibold"><AlertTriangle size={16} className="text-err" /> This cannot be undone</p>
              <p className="mt-1 text-xs text-muted">Once sent, an email cannot be recalled. Amber will do this once, exactly as shown above.</p>
              <label className="mt-3 flex items-start gap-2 text-sm">
                <input type="checkbox" checked={understood} onChange={(e) => setUnderstood(e.target.checked)} className="mt-0.5 accent-[var(--color-accent)]" />
                I have checked the details and want Amber to go ahead.
              </label>
              <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:justify-end">
                <Button variant="ghost" onClick={() => { setMode("idle"); setUnderstood(false); }} disabled={busy}>Cancel</Button>
                <Button onClick={() => send("approve")} disabled={!understood || busy}><Check size={15} /> {busy ? "Saving…" : "Confirm & approve"}</Button>
              </div>
            </div>
          )}

          {mode === "reject" && (
            <div className="rounded-lg border border-line bg-surface p-4">
              <label className="text-sm font-medium" htmlFor={`n-${a.id}`}>Reason (optional)</label>
              <textarea id={`n-${a.id}`} value={note} onChange={(e) => setNote(e.target.value)} rows={2} maxLength={1000}
                        placeholder="e.g. I'll call this vendor myself"
                        className="mt-1 w-full rounded-lg border border-line bg-bg p-2 text-sm focus:border-accent focus:outline-none" />
              <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:justify-end">
                <Button variant="ghost" onClick={() => setMode("idle")} disabled={busy}>Cancel</Button>
                <Button variant="secondary" onClick={() => send("reject")} disabled={busy}><X size={15} /> {busy ? "Saving…" : "Reject"}</Button>
              </div>
            </div>
          )}
          {tokenFor && (
            <form onSubmit={(e) => { e.preventDefault(); sendWithToken(); }}
                  className="mt-3 flex flex-col gap-2 rounded-lg border border-wait/40 bg-wait/5 p-3 sm:flex-row sm:items-center">
              <label htmlFor={`t-${a.id}`} className="flex items-center gap-1.5 text-sm font-medium"
                     title="Set as AMBER_APPROVER_TOKEN on the server. Kept for this tab only.">
                <KeyRound size={14} /> Approver token
              </label>
              <input id={`t-${a.id}`} type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)}
                     className="flex-1 rounded-lg border border-line bg-bg p-1.5 text-sm focus:border-accent focus:outline-none" />
              <Button type="submit" disabled={!token.trim() || busy}>{busy ? "Saving…" : tokenFor === "approve" ? "Approve" : "Reject"}</Button>
            </form>
          )}
          {error && <p className="mt-2 text-sm text-err">{error}</p>}
        </div>
      ) : (
        <p className="mt-4 border-t border-line pt-3 text-xs text-muted">
          {STATUS_TEXT[a.status]} {a.decided_at && `on ${formatDateTime(a.decided_at)}`}
          {a.executed_at && ` · carried out ${formatDateTime(a.executed_at)}`}
          {a.decision_note && ` · Note: “${a.decision_note}”`}
        </p>
      )}
    </Card>
  );
}

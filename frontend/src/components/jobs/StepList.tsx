import { AlertTriangle, CheckCircle2, FileSearch, HelpCircle, Lightbulb, ShieldAlert, XCircle } from "lucide-react";
import type { ComparisonRow, Evidence, JobStep } from "../../api/types";
import { formatTime } from "../../lib/format";
import { Badge, StatusBadge } from "../ui/Badge";
import { Disclosure } from "./Disclosure";
import { SourceChips, evidenceFor } from "./SourceChip";
import { StepIcon } from "./StepIcon";

/** Evidence: a cited passage (page + exact quote) is shown as a quote block; other records as chips. */
export function EvidenceList({ items }: { items: Evidence[] }) {
  if (!items.length) return null;
  const quoted = items.filter((e) => e.quote);
  const plain = items.filter((e) => !e.quote);
  return (
    <div className="space-y-1.5">
      {quoted.length > 0 && (
        <ul className="space-y-1.5">
          {quoted.map((e, i) => (
            <li key={`${e.type}${e.id}${e.page}${i}`}
                className="min-w-0 rounded-md border border-line bg-surface px-2 py-1.5 text-[11px] text-muted">
              <p className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
                <FileSearch size={12} className="shrink-0 text-ai" />
                <span className="font-medium text-ink">{e.label}</span>
                <span className="break-all">{e.source}{e.page ? ` · p.${e.page}` : ""}</span>
                {e.grounded && <span className="text-ok" title="The quote was found on this page">✓ checked</span>}
              </p>
              <blockquote className="mt-0.5 break-words border-l-2 border-ai/40 pl-2 italic">“{e.quote}”</blockquote>
            </li>
          ))}
        </ul>
      )}
      {plain.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {plain.map((e, i) => (
            <span key={`${e.type}${e.id}${i}`} title={e.source}
                  className="inline-flex max-w-full items-center gap-1 rounded-md border border-line bg-surface px-2 py-1 text-[11px] text-muted">
              <FileSearch size={12} className="shrink-0 text-ai" /> <span className="truncate">{e.label}</span>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

/** The supplier comparison: one row per bid, each with chips for the quotes its figures came from. */
function ComparisonTable({ rows, evidence }: { rows?: ComparisonRow[]; evidence: Evidence[] }) {
  if (!rows?.length) return null;
  return (
    <div>
      <p className="mb-1 text-xs font-semibold text-ink">Comparison</p>
      <ul className="divide-y divide-line rounded-md border border-line">
        {rows.map((c, i) => {
          // the label is built the way the procurement specialist builds it: "{vendor} ({reference})"
          const who = `${c.vendor ?? "Bid"} (${c.reference ?? ""})`;
          const mine = evidence.filter((e) => (c.document_id && e.id === c.document_id) || (c.id && e.id === c.id) ||
            (e.label ?? "").startsWith(`${who}:`));
          return (
            <li key={i} className="px-3 py-2 text-xs">
              <span className="font-medium text-ink">{who}</span>
              <span className="block text-muted">
                {typeof c.amount === "number" ? `${c.currency ?? ""} ${c.amount.toLocaleString()}`.trim() : "price not stated"}
                {typeof c.lead_time_weeks === "number" && ` · ${c.lead_time_weeks} weeks`}
                {` · ${c.compliant ? "meets the specification" : `${c.fails ?? 0} not met, ${c.unknowns ?? 0} unknown`}`}
              </span>
              <SourceChips items={mine} />
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function Section({ icon: Icon, title, tone, items }: {
  icon: typeof Lightbulb; title: string; tone: string; items?: string[];
}) {
  if (!items?.length) return null;
  return (
    <div>
      <p className={`mb-1 flex items-center gap-1.5 text-xs font-semibold ${tone}`}><Icon size={13} /> {title}</p>
      <ul className="space-y-1 pl-5 text-xs text-muted">{items.map((t, i) => <li key={i} className="list-disc">{t}</li>)}</ul>
    </div>
  );
}

function StepDetails({ step }: { step: JobStep }) {
  const r = step.result;
  const v = r.verification;
  return (
    <div className="space-y-4 rounded-lg bg-surface p-4">
      <p className="text-xs text-muted">{step.description}</p>
      {step.error && <p className="rounded-md bg-err/10 p-2 text-xs text-err">Error: {step.error}</p>}

      {r.findings && r.findings.length > 0 && (
        <div>
          <p className="mb-1 text-xs font-semibold text-ink">Findings</p>
          <ul className="divide-y divide-line rounded-md border border-line">
            {r.findings.map((f, i) => (
              <li key={i} className="px-3 py-2 text-xs">
                <span className="font-medium text-ink">{f.label}</span>
                <span className="block text-muted">{f.detail}</span>
                <SourceChips items={evidenceFor(f, step.evidence)} />
              </li>
            ))}
          </ul>
        </div>
      )}
      <ComparisonTable rows={r.data?.comparison} evidence={step.evidence} />
      <Section icon={ShieldAlert} title="Conflicting evidence" tone="text-err" items={r.conflicts} />
      <Section icon={Lightbulb} title="Recommendations" tone="text-accent" items={r.recommendations} />
      <Section icon={HelpCircle} title="Missing information (not assumed)" tone="text-wait" items={r.missing_information} />
      <Section icon={AlertTriangle} title="Assumptions" tone="text-muted" items={r.assumptions} />
      {typeof r.confidence === "number" && (
        <div>
          <p className="mb-1 text-xs font-semibold text-ink">Why Amber is {Math.round(r.confidence * 100)}% sure</p>
          {r.confidence_reasons && r.confidence_reasons.length > 0 ? (
            <ul className="space-y-0.5 text-xs text-muted">
              {r.confidence_reasons.map((c, i) => (
                <li key={i}><span className="text-ink">{c.signal === "person" ? "✓" : `×${c.effect.toFixed(2)}`}</span> {c.detail}</li>
              ))}
            </ul>
          ) : (
            <p className="text-xs text-muted">Nothing lowered it: every finding has a source and nothing is missing.
              Amber never claims 100%.</p>
          )}
        </div>
      )}

      {step.evidence.length > 0 && (
        <div>
          <p className="mb-1.5 text-xs font-semibold text-ink">Evidence & sources</p>
          <EvidenceList items={step.evidence} />
        </div>
      )}

      {v && (
        <div>
          <p className="mb-1 text-xs font-semibold text-ink">
            Amber’s verification: <span className={v.status === "passed" ? "text-ok" : v.status === "warning" ? "text-wait" : "text-err"}>{v.summary}</span>
          </p>
          <ul className="space-y-1 text-xs">
            {v.checks.map((c, i) => (
              <li key={i} className="flex items-start gap-1.5 text-muted">
                {c.passed ? <CheckCircle2 size={13} className="mt-0.5 shrink-0 text-ok" /> : <XCircle size={13} className="mt-0.5 shrink-0 text-err" />}
                <span><span className="text-ink">{c.check}</span> - {c.detail}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <p className="text-[11px] text-muted">
        Tools: {step.tools.length ? step.tools.join(", ") : "none"} · Attempts: {step.attempts}
        {typeof r.confidence === "number" && ` · Confidence: ${Math.round(r.confidence * 100)}%`}
      </p>
    </div>
  );
}

export function StepList({ steps }: { steps: JobStep[] }) {
  return (
    <ol className="relative space-y-3">
      {steps.map((s) => {
        const active = s.status === "in_progress" || s.status.startsWith("waiting");
        return (
          <li key={s.id} className={`rounded-lg border p-4 transition-colors ${
            active ? "border-accent/40 bg-accent/5" : s.status === "failed" ? "border-err/40" : "border-line"}`}>
            <Disclosure
              defaultOpen={s.status === "failed"}
              summary={
                <div className="flex items-start gap-3">
                  <span className="mt-0.5"><StepIcon status={s.status} /></span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className={`text-sm font-medium ${s.status === "upcoming" ? "text-muted" : ""}`}>
                        {s.order}. {s.title}
                      </span>
                      <StatusBadge status={s.status} />
                      {s.result.verification?.status === "warning" && <Badge tone="wait">Check warnings</Badge>}
                    </div>
                    <p className="mt-1 text-xs text-muted">
                      <span className={s.specialist ? "text-ai" : "text-accent"}>{s.specialist_name}</span>
                      {s.started_at && ` · started ${formatTime(s.started_at)}`}
                      {s.completed_at && ` · done ${formatTime(s.completed_at)}`}
                    </p>
                    {s.result_summary && <p className="mt-1.5 text-sm text-ink/90">{s.result_summary}</p>}
                  </div>
                </div>
              }
            >
              <StepDetails step={s} />
            </Disclosure>
          </li>
        );
      })}
    </ol>
  );
}

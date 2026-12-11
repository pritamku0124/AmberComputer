import { useEffect, useRef } from "react";
import { ArrowLeft, Clock, FileText, Hourglass, ListChecks, Radio, Save, ShieldCheck } from "lucide-react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api/client";
import type { Evidence } from "../api/types";
import { ActivityLog } from "../components/jobs/ActivityLog";
import { Disclosure } from "../components/jobs/Disclosure";
import { JobActions } from "../components/jobs/JobActions";
import { QuestionCard } from "../components/questions/QuestionCard";
import { SpecialistActivity } from "../components/jobs/SpecialistActivity";
import { StepIcon } from "../components/jobs/StepIcon";
import { StepList } from "../components/jobs/StepList";
import { SourceChips, SourceProjectContext } from "../components/jobs/SourceChip";
import { StatusBadge } from "../components/ui/Badge";
import { buttonClass } from "../components/ui/Button";
import { Card, CardHeader } from "../components/ui/Card";
import { Markdown } from "../components/ui/Markdown";
import { ProgressBar } from "../components/ui/ProgressBar";
import { ErrorState, LoadingState } from "../components/ui/States";
import { ACTIVE_STATUSES, formatDate, formatDateTime, timeAgo } from "../lib/format";
import { useApi } from "../lib/useApi";
import { useJobStream } from "../lib/useJobStream";

export default function JobWorkspacePage() {
  const { id } = useParams();
  const { data: job, error, loading, reload } = useApi(() => api.job(id!), [id]);
  const live = useJobStream(id, !!job && ACTIVE_STATUSES.includes(job.status), reload);
  const waitingInput = job?.status === "waiting_input";
  const { data: questions, reload: reloadQuestions } = useApi(
    () => (waitingInput ? api.questions("pending", id) : Promise.resolve([])), [id, waitingInput]);

  // The report is the point of a job: when it arrives, bring it into view once.
  const reportRef = useRef<HTMLDivElement>(null);
  const scrolled = useRef(false);
  const hasReport = !!job?.final_report;
  useEffect(() => {
    if (hasReport && !scrolled.current) {
      scrolled.current = true;
      reportRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [hasReport]);

  if (loading && !job) return <LoadingState label="Opening job…" />;
  if (error && !job) return <ErrorState message={error} onRetry={reload} />;
  if (!job) return null;

  const working = job.status === "in_progress" || job.status === "planning";
  const pendingApprovals = job.approvals.filter((a) => a.status === "pending");
  const sources = dedupeEvidence(job.steps.flatMap((s) => s.evidence));
  const waits = job.waiting_for.filter((w) => w.status === "waiting");

  return (
    <SourceProjectContext.Provider value={job.project_id}>
    <div className="space-y-6">
      <Link to="/jobs" className="inline-flex items-center gap-1 text-sm text-muted hover:text-ink">
        <ArrowLeft size={15} /> My Jobs
      </Link>

      {/* 1. Job overview */}
      <Card className="p-5 sm:p-6">
        <div className="flex flex-col gap-4 md:flex-row md:items-start md:justify-between">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-xl font-semibold">{job.title}</h1>
              <StatusBadge status={job.status} />
            </div>
            <p className="mt-1 text-xs text-muted">
              {job.project_name} · Created {formatDateTime(job.created_at)} · Updated {timeAgo(job.updated_at)}
              {job.deadline && ` · Deadline ${formatDate(job.deadline)}`}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Link to={`/job-journey?job=${job.id}`} className={buttonClass("secondary")}>View journey</Link>
            <JobActions job={job} onChanged={reload} />
          </div>
        </div>

        <blockquote className="mt-4 border-l-2 border-ai pl-3 text-sm text-muted">
          <span className="block text-[11px] font-semibold uppercase tracking-wide text-ai">Your instruction</span>
          {job.instruction}
        </blockquote>

        <div className="mt-5">
          <div className="mb-1.5 flex justify-between text-xs text-muted">
            <span>{job.steps_completed} of {job.steps_total} steps completed</span>
            <span>{job.progress}%</span>
          </div>
          <ProgressBar value={job.progress} tone={job.status === "completed" ? "bg-ok" : job.status === "failed" ? "bg-err" : "bg-accent"} />
        </div>

        {questions && questions.length > 0 && (
          <div className="mt-5 space-y-3">
            {questions.map((q) => (
              <QuestionCard key={q.id} q={q} showJob={false} onAnswered={() => { reloadQuestions(); reload(); }} />
            ))}
          </div>
        )}

        {/* What is Amber doing now? */}
        <div className={`mt-5 flex items-start gap-3 rounded-lg border p-4 ${
          working ? "border-accent/40 bg-accent/5" : job.status.startsWith("waiting") ? "border-wait/40 bg-wait/5"
            : job.status === "failed" ? "border-err/40 bg-err/5" : "border-line bg-surface"}`}>
          <StepIcon status={job.status} />
          <div className="min-w-0 flex-1">
            <p className="text-xs font-semibold uppercase tracking-wide text-muted">What Amber is doing now</p>
            <p className="mt-0.5 text-sm">{job.status_message || "—"}</p>
            {pendingApprovals.length > 0 && (
              <p className="mt-2 flex items-center gap-1.5 text-xs text-wait">
                <ShieldCheck size={13} /> {pendingApprovals.length} action(s) need your approval:{" "}
                {pendingApprovals.map((a) => a.title).join("; ")}.{" "}
                <Link to="/approvals" className="font-medium underline">Review approvals →</Link>
              </p>
            )}
            {waits.length > 0 && (
              <p className="mt-2 flex items-center gap-1.5 text-xs text-wait">
                <Hourglass size={13} /> Waiting for: {waits.map((w) => w.waiting_for).join("; ")}
              </p>
            )}
          </div>
          {ACTIVE_STATUSES.includes(job.status) && (
            <span className={`flex shrink-0 items-center gap-1 text-[11px] ${live ? "text-ok" : "text-muted"}`}
                  title={live ? "Receiving live updates from the server" : "Connecting for live updates…"}>
              <Radio size={12} /> {live ? "Live" : "…"}
            </span>
          )}
        </div>
        {job.checkpoint && (
          <p className="mt-3 flex items-center gap-1.5 text-xs text-muted">
            <Save size={13} /> Progress saved {timeAgo(job.checkpoint.saved_at)}. Next: {job.checkpoint.next_action}
          </p>
        )}
      </Card>

      <div className="grid gap-6 xl:grid-cols-5">
        <div className="space-y-6 xl:col-span-3">
          {/* How Amber understood the job */}
          {job.plan && (
            <Card className="p-5">
              <Disclosure summary={<h2 className="flex items-center gap-2 text-sm font-semibold"><ListChecks size={16} className="text-ai" /> How Amber understood your request</h2>}>
                <div className="space-y-3 text-sm">
                  <p className="text-muted">{job.plan.understanding}</p>
                  <div>
                    <p className="text-xs font-semibold">Constraints</p>
                    <ul className="mt-1 list-disc pl-5 text-xs text-muted">{job.plan.constraints.map((c) => <li key={c}>{c}</li>)}</ul>
                  </div>
                  {job.plan.missing_information.length > 0 && (
                    <div>
                      <p className="text-xs font-semibold text-wait">Missing information</p>
                      <ul className="mt-1 list-disc pl-5 text-xs text-muted">{job.plan.missing_information.map((c) => <li key={c}>{c}</li>)}</ul>
                    </div>
                  )}
                  <p className="text-[11px] text-muted">
                    {job.plan.mode === "rules"
                      ? "Planned with Amber's offline rules (no AI model) - new kinds of questions get a document search, not a guess."
                      : `Planned by an AI model (${job.plan.planner.replace(/^ai:/, "")})`}
                  </p>
                </div>
              </Disclosure>
            </Card>
          )}

          {/* 2. Execution plan */}
          <Card>
            <CardHeader title="Execution Plan" subtitle="Steps Amber created for this job. Open a step to see its results and evidence." />
            <div className="p-4 sm:p-5">
              {job.steps.length ? <StepList steps={job.steps} /> : <LoadingState label="Amber is creating the plan…" />}
            </div>
          </Card>

          {job.final_report && (
            <div ref={reportRef} className="scroll-mt-20"><Card>
              <CardHeader title="Final Report" subtitle="Built from the recorded step results and their evidence" action={<FileText size={16} className="text-ok" />} />
              <div className="p-5"><Markdown source={job.final_report} /></div>
              {sources.length > 0 && (
                <div className="border-t border-line px-5 py-3" title="Click a source to see the exact quote, document and page">
                  <p className="text-xs font-semibold text-ink">Sources ({sources.length})</p>
                  <SourceChips items={sources} max={12} />
                </div>
              )}
            </Card></div>
          )}
        </div>

        <div className="space-y-6 xl:col-span-2">
          {/* 3. Specialist activity */}
          <Card>
            <CardHeader title="Specialist Activity" subtitle="Who worked on what, and why" />
            <SpecialistActivity executions={job.agent_executions} steps={job.steps} />
          </Card>
          {/* 4. Live activity log */}
          <Card>
            <CardHeader title="Live Activity Log" subtitle={`${job.activity.length} recorded actions · newest first`}
                        action={<Clock size={16} className="text-muted" />} />
            <div className="max-h-[40rem] overflow-y-auto">
              <ActivityLog entries={job.activity} />
            </div>
          </Card>
        </div>
      </div>
    </div>
    </SourceProjectContext.Provider>
  );
}

/** Each distinct source once (same record, page and quote), documents with quotes first. */
function dedupeEvidence(items: Evidence[]): Evidence[] {
  const seen = new Set<string>();
  const out = items.filter((e) => {
    const k = `${e.type}|${e.id}|${e.page ?? ""}|${e.quote ?? ""}`;
    return seen.has(k) ? false : (seen.add(k), true);
  });
  return out.sort((a, b) => Number(!!b.quote) - Number(!!a.quote));
}

import {
  AlertTriangle, BriefcaseBusiness, CalendarClock, CheckCircle2, Clock, Database, FileWarning, History,
  FlaskConical, ShieldCheck, Sparkles, Truck, type LucideIcon,
} from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api/client";
import type { Alert } from "../api/types";
import { Badge, StatusBadge } from "../components/ui/Badge";
import { DemoPathCard } from "../components/jobs/DemoPathCard";
import { DailyCard } from "../components/projects/DailyCard";
import { JobComposer } from "../components/jobs/JobComposer";
import { Button, buttonClass } from "../components/ui/Button";
import { Card, CardHeader } from "../components/ui/Card";
import { ProgressBar } from "../components/ui/ProgressBar";
import { EmptyState, ErrorState, LoadingState } from "../components/ui/States";
import { useProject } from "../context/ProjectContext";
import { timeAgo } from "../lib/format";
import { useApi } from "../lib/useApi";

const ALERT_ICON: Record<Alert["kind"], LucideIcon> = {
  overdue_submittal: Clock,
  upcoming_deadline: CalendarClock,
  missing_document: FileWarning,
  delayed_delivery: Truck,
  approval_required: ShieldCheck,
};
const SEVERITY_TONE = { high: "err", medium: "wait", low: "neutral" } as const;

export default function DashboardPage() {
  const { project, loading: projectLoading, health } = useProject();
  const { data, error, loading, reload } = useApi(
    () => (project ? api.dashboard(project.id) : Promise.resolve(null)),
    [project?.id],
  );

  if (projectLoading) return <LoadingState />;
  if (!project) return <EmptyState icon={Database} title="No projects yet">Create a project to get started.</EmptyState>;

  const s = data?.summary;
  const cards: { label: string; value: number | undefined; icon: LucideIcon; tone: string; hint: string }[] = [
    { label: "Active Jobs", value: s?.active_jobs, icon: BriefcaseBusiness, tone: "text-accent", hint: "Jobs Amber is working on or waiting on" },
    { label: "Completed Jobs", value: s?.completed_jobs, icon: CheckCircle2, tone: "text-ok", hint: "Jobs Amber has finished" },
    { label: "Pending Approvals", value: s?.pending_approvals, icon: ShieldCheck, tone: "text-wait", hint: "Actions waiting for your decision" },
    { label: "Project Risks", value: s?.project_risks, icon: AlertTriangle, tone: "text-err", hint: "High and medium alerts found in project records" },
  ];

  return (
    <div className="space-y-6">
      {/* Welcome */}
      <section className="flex flex-col gap-4 rounded-xl border border-line bg-surface p-5 sm:p-6 md:flex-row md:items-center md:justify-between">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-semibold sm:text-2xl">Welcome back</h1>
          </div>
          <p className="mt-1 text-sm text-muted">
            <span className="text-ink">{project.name}</span> · {project.location}
          </p>
          <p className="mt-3 max-w-2xl text-sm text-muted">
            Amber is your AI construction project engineer. Describe a job in plain English — chasing submittals,
            comparing quotes, checking schedule risk — and Amber plans it, works through it, and asks you before
            doing anything that can’t be undone.
          </p>
        </div>
        <Link to="/new-job" className={buttonClass("primary", "shrink-0")}>
          <Sparkles size={16} /> Give Amber a Job
        </Link>
      </section>

      <DemoPathCard />

      {error && <ErrorState message={error} onRetry={reload} />}

      <DailyCard projectId={project.id} />

      {/* Summary cards */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4 lg:gap-4">
        {cards.map(({ label, value, icon: Icon, tone, hint }) => (
          <Card key={label} className="p-4 sm:p-5">
            <div className="flex items-center justify-between" title={hint}>
              <span className="text-xs font-medium text-muted sm:text-sm">{label}</span>
              <Icon size={18} className={tone} />
            </div>
            <p className="mt-3 text-2xl font-semibold sm:text-3xl">{loading ? "–" : value ?? 0}</p>
          </Card>
        ))}
      </div>

      {/* First-time visitors: one click shows Amber handling three very different jobs */}
      {health?.demo_mode && !loading && data && data.summary.active_jobs + data.summary.completed_jobs === 0 && (
        <DemoJobsCard onStarted={reload} />
      )}

      {/* Quick job input */}
      <QuickJob />

      <div className="grid gap-6 lg:grid-cols-5">
        <div className="min-w-0 space-y-6 lg:col-span-3">
          {/* Active jobs */}
          <Card>
            <CardHeader title="Active Jobs" subtitle="Jobs Amber is currently handling" />
            {loading ? (
              <LoadingState />
            ) : data && data.active_jobs.length > 0 ? (
              <ul className="divide-y divide-line">
                {data.active_jobs.map((j) => (
                  <li key={j.id} className="flex flex-col gap-3 px-5 py-4 sm:flex-row sm:items-center">
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-medium">{j.title}</p>
                      <div className="mt-1 flex items-center gap-2 text-xs text-muted">
                        <StatusBadge status={j.status} /> Updated {timeAgo(j.updated_at)}
                      </div>
                      <p className="mt-1 truncate text-xs text-muted">{j.status_message}</p>
                      <div className="mt-2"><ProgressBar value={j.progress} /></div>
                    </div>
                    <Link to={`/jobs/${j.id}`} className={buttonClass("secondary")}>View Job</Link>
                  </li>
                ))}
              </ul>
            ) : (
              <EmptyState icon={BriefcaseBusiness} title="No active jobs yet">
                Give Amber its first job and you’ll see its progress here.
              </EmptyState>
            )}
          </Card>

          {/* Recent activity */}
          <Card>
            <CardHeader title="Recent Activity" subtitle="What Amber has done recently" />
            {loading ? (
              <LoadingState />
            ) : data && data.recent_activity.length > 0 ? (
              <ul className="divide-y divide-line">
                {data.recent_activity.map((a) => (
                  <li key={a.id} className="flex items-start gap-3 px-5 py-3 text-sm">
                    <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-ai" />
                    <span className="flex-1">{a.action}</span>
                    {a.is_simulated && <Badge tone="ai">Simulated</Badge>}
                    <span className="shrink-0 text-xs text-muted">{timeAgo(a.timestamp)}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <EmptyState icon={History} title="Nothing yet">
                Every action Amber takes will be recorded here so you can see exactly what happened.
              </EmptyState>
            )}
          </Card>
        </div>

        {/* Alerts */}
        <Card className="min-w-0 lg:col-span-2">
          <CardHeader
            title="Project Alerts"
            subtitle="Found by checking submittals, deliveries and approvals"
            action={data && <Badge tone="neutral">{data.alerts.length}</Badge>}
          />
          {loading ? (
            <LoadingState />
          ) : data && data.alerts.length > 0 ? (
            <ul className="max-h-[32rem] divide-y divide-line overflow-y-auto">
              {data.alerts.map((a, i) => {
                const Icon = ALERT_ICON[a.kind];
                return (
                  <li key={i} className="flex gap-3 px-5 py-3">
                    <Icon size={16} className="mt-0.5 shrink-0 text-muted" />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-start justify-between gap-2">
                        <p className="text-sm font-medium">{a.title}</p>
                        <Badge tone={SEVERITY_TONE[a.severity]}>{a.severity}</Badge>
                      </div>
                      <p className="mt-0.5 text-xs text-muted">{a.detail}</p>
                    </div>
                  </li>
                );
              })}
            </ul>
          ) : (
            <EmptyState icon={CheckCircle2} title="No alerts">Everything looks on track.</EmptyState>
          )}
        </Card>
      </div>
    </div>
  );
}

function DemoJobsCard({ onStarted }: { onStarted: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();
  const start = async () => {
    setBusy(true);
    try {
      await api.startDemoJobs();
      onStarted();
      navigate("/jobs");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not start the demo jobs");
      setBusy(false);
    }
  };
  return (
    <Card className="flex flex-col gap-4 border-ai/40 p-5 sm:flex-row sm:items-center sm:justify-between">
      <div>
        <p className="flex items-center gap-2 font-semibold"><FlaskConical size={17} className="text-ai" /> New here? See Amber in action</p>
        <p className="mt-1 text-sm text-muted">
          Start the three demo jobs - overdue submittals, a switchgear purchase and a schedule risk check. The same
          agent plans each one differently, live.
        </p>
        {error && <p className="mt-1 text-sm text-err">{error}</p>}
      </div>
      <Button onClick={start} disabled={busy} className="shrink-0"><Sparkles size={16} /> {busy ? "Starting…" : "Run the 3 demo jobs"}</Button>
    </Card>
  );
}

function QuickJob() {
  return (
    <Card className="p-5">
      <JobComposer compact />
    </Card>
  );
}

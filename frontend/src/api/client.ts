// One place for every call to the backend. Components never call fetch() directly.
import type {
  Clarification,
  ActivityPage, AppSettings, Approval, Daily, Dashboard, DemoStart, EmailSource, DocumentDetail, DocumentItem, Health, JobDetail, JobListItem,
  Journey, NotificationItem, Project, ProjectDetail, ProjectRecords, SearchResults, SimulationStatus, SpecialistInfo,
  WorldEventKind,
} from "./types";

export class ApiError extends Error {
  constructor(public status: number, message: string, public code?: string) {
    super(message);
  }
}

// The approver token (AMBER_APPROVER_TOKEN), asked for once when the server requires it. Kept for this
// browser tab only, never in localStorage.
const TOKEN_KEY = "amber.approverToken";
const store = (): Storage | undefined => (typeof sessionStorage === "undefined" ? undefined : sessionStorage);
export const approverToken = {
  get: () => store()?.getItem(TOKEN_KEY) ?? "",
  set: (t: string) => (t ? store()?.setItem(TOKEN_KEY, t) : store()?.removeItem(TOKEN_KEY)),
};
export const approverHeaders = (): Record<string, string> => {
  const t = approverToken.get();
  return t ? { "X-Approver-Token": t } : {};
};

function errorMessage(body: { detail?: unknown }, status: number): string {
  const d = body.detail;
  if (typeof d === "string") return d;
  // FastAPI validation errors arrive as a list of {msg}
  if (Array.isArray(d) && d[0]?.msg) return String(d[0].msg).replace(/^Value error, /, "");
  return `Request failed (${status})`;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    // FormData (file uploads) must NOT get a JSON content type - the browser sets the multipart boundary itself
    const isForm = init?.body instanceof FormData;
    res = await fetch(`/api${path}`, {
      ...init,
      headers: { ...(isForm ? {} : { "Content-Type": "application/json" }), ...(init?.headers as Record<string, string> | undefined) },
    });
  } catch {
    throw new ApiError(0, "Amber's server is not reachable. Is the backend running on port 8000?");
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new ApiError(res.status, errorMessage(body, res.status), res.headers.get("X-Approver-Error") ?? undefined);
  }
  return res.json() as Promise<T>;
}

const post = <T>(path: string, body?: unknown) =>
  request<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

export const api = {
  health: () => request<Health>("/health"),
  projects: () => request<Project[]>("/projects"),
  dashboard: (projectId: string) => request<Dashboard>(`/dashboard?project_id=${encodeURIComponent(projectId)}`),

  daily: (projectId: string) => request<Daily>(`/daily?project_id=${encodeURIComponent(projectId)}`),
  emailSource: (id: string, projectId: string) =>
    request<EmailSource>(`/sources/email/${encodeURIComponent(id)}?project_id=${encodeURIComponent(projectId)}`),
  demoStart: () => request<DemoStart>("/demo/start"),

  createJob: (body: { instruction: string; project_id: string; deadline?: string | null; attachment_ids?: string[] }) =>
    post<JobListItem>("/jobs", body),
  jobs: (status = "all", projectId?: string) =>
    request<JobListItem[]>(`/jobs?status=${status}${projectId ? `&project_id=${encodeURIComponent(projectId)}` : ""}`),
  job: (id: string) => request<JobDetail>(`/jobs/${encodeURIComponent(id)}`),
  pauseJob: (id: string) => post<JobListItem>(`/jobs/${encodeURIComponent(id)}/pause`),
  resumeJob: (id: string) => post<JobListItem>(`/jobs/${encodeURIComponent(id)}/resume`),
  jobStreamUrl: (id: string) => `/api/jobs/${encodeURIComponent(id)}/stream`,

  specialists: () => request<SpecialistInfo[]>("/specialists"),

  journey: (id: string) => request<Journey>(`/jobs/${encodeURIComponent(id)}/journey`),

  approvals: (status = "pending") => request<Approval[]>(`/approvals?status=${status}`),
  decide: (id: string, body: { decision: "approve" | "reject"; note?: string; confirm_irreversible?: boolean }) =>
    request<Approval & { job_resumed: boolean }>(`/approvals/${encodeURIComponent(id)}/decision`,
      { method: "POST", body: JSON.stringify(body), headers: approverHeaders() }),

  questions: (status = "pending", jobId?: string) =>
    request<Clarification[]>(`/clarifications?status=${status}${jobId ? `&job_id=${encodeURIComponent(jobId)}` : ""}`),
  answerQuestion: (id: string, body: { answer: string; proceed: boolean }) =>
    post<Clarification & { job_resumed: boolean }>(`/clarifications/${encodeURIComponent(id)}/answer`, body),

  activity: (params: Record<string, string | number | undefined>) => {
    const q = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => v !== undefined && v !== "" && q.set(k, String(v)));
    return request<ActivityPage>(`/activity?${q}`);
  },
  notifications: () => request<{ unread: number; pending_approvals: number; items: NotificationItem[] }>("/notifications"),
  readAllNotifications: () => post<{ ok: boolean }>("/notifications/read-all"),

  simulation: () => request<SimulationStatus>("/simulation"),
  advanceTime: (days: number) => post<{ day: number; happened: string[]; resumed_jobs: string[] }>("/simulation/advance", { days }),
  replyNow: (extId: string) => post<{ happened: string[] }>(`/simulation/responses/${encodeURIComponent(extId)}/reply`),
  startDemoJobs: () => post<{ job_ids: string[] }>("/simulation/demo-jobs"),
  injectFault: (tool_name: string, after = 0) => post<SimulationStatus>("/simulation/faults", { tool_name, after }),
  worldEvent: (kind: WorldEventKind, values: { percent?: number; days?: number; tool?: string } = {}) =>
    post<{ happened: string[] }>("/simulation/events", { kind, ...values }),

  project: (id: string) => request<ProjectDetail>(`/projects/${encodeURIComponent(id)}`),
  createProject: (body: Record<string, unknown>) => post<ProjectDetail>("/projects", body),
  updateProject: (id: string, body: Record<string, unknown>) =>
    request<ProjectDetail>(`/projects/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) }),
  records: (id: string) => request<ProjectRecords>(`/projects/${encodeURIComponent(id)}/records`),

  documents: (projectId: string, filters: { q?: string; doc_type?: string; file_format?: string } = {}) => {
    const q = new URLSearchParams(Object.entries(filters).filter(([, v]) => v) as [string, string][]);
    return request<DocumentItem[]>(`/projects/${encodeURIComponent(projectId)}/documents?${q}`);
  },
  uploadDocument: (projectId: string, file: File, opts: { purpose?: "library" | "job_attachment"; doc_type?: string } = {}) => {
    const form = new FormData();
    form.append("file", file);
    form.append("purpose", opts.purpose ?? "library");
    if (opts.doc_type) form.append("doc_type", opts.doc_type);
    return request<DocumentDetail>(`/projects/${encodeURIComponent(projectId)}/documents`, { method: "POST", body: form });
  },
  document: (id: string) => request<DocumentDetail>(`/documents/${encodeURIComponent(id)}`),
  documentFileUrl: (id: string) => `/api/documents/${encodeURIComponent(id)}/file`,
  deleteDocument: (id: string) => request<{ deleted: string }>(`/documents/${encodeURIComponent(id)}`, { method: "DELETE" }),

  search: (q: string) => request<SearchResults>(`/search?q=${encodeURIComponent(q)}`),

  settings: () => request<AppSettings>("/settings"),
  saveSettings: (section: string, values: Record<string, unknown>) =>
    request<AppSettings>(`/settings/${section}`, { method: "PUT", body: JSON.stringify(values) }),
  testAI: () => post<{ ok: boolean; message: string }>("/settings/ai/test"),
  resetDemo: () => post<{ ok: boolean; message: string }>("/settings/reset-demo", { confirm: "RESET" }),
};

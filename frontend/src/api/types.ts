// TypeScript shapes of the JSON the backend returns.
// Keep these in sync with backend/app/schemas and services.

export interface Project {
  id: string;
  name: string;
  code: string;
  description: string;
  location: string;
  status: string;
  start_date: string | null;
  target_completion_date: string | null;
  is_demo: boolean;
}

export interface Health {
  status: string;
  app: string;
  demo_mode: boolean;
  llm_provider: string;
}

export type Severity = "high" | "medium" | "low";

export interface Alert {
  kind: "overdue_submittal" | "upcoming_deadline" | "missing_document" | "delayed_delivery" | "approval_required";
  severity: Severity;
  title: string;
  detail: string;
  source: { type: string; id: string; ref: string };
}

export interface JobSummary {
  id: string;
  title: string;
  status: string;
  status_message: string;
  progress: number;
  updated_at: string;
  is_demo: boolean;
}

export interface ActivityItem {
  id: number;
  timestamp: string;
  job_id: string | null;
  action: string;
  category: string;
  status: string;
  is_simulated: boolean;
}

export interface Dashboard {
  summary: {
    active_jobs: number;
    completed_jobs: number;
    pending_approvals: number;
    project_risks: number;
  };
  active_jobs: JobSummary[];
  recent_activity: ActivityItem[];
  alerts: Alert[];
}

// ---------------------------------------------------------------- Phase 2: jobs
export type JobStatus =
  | "planning" | "in_progress" | "waiting_approval" | "waiting_response" | "waiting_input" | "paused" | "failed" | "blocked"
  | "completed";
export type StepStatus =
  | "upcoming" | "in_progress" | "completed" | "waiting_approval" | "waiting_response" | "waiting_input" | "failed"
  | "blocked";

/** Phase 5: why Amber is (not) sure - one entry per factor that lowered its confidence. */
export interface ConfidenceReason { signal: string; effect: number; detail: string }

/** Phase 5: Amber was not sure enough, so it stopped and asked a person. */
export interface Clarification {
  id: string; job_id: string; job_title: string | null; step_id: string; step_title: string | null;
  question: string; reasons: ConfidenceReason[]; confidence: number; threshold: number;
  status: "pending" | "answered"; answer: string | null; proceed: boolean | null; answered_by: string | null;
  created_at: string | null; answered_at: string | null;
}

/** One source. Documents always carry `page` + `quote` (checked against the text: `grounded`). */
export interface Evidence {
  type: string; id: string; label: string; source: string;
  page?: number; row?: string; quote?: string; grounded?: boolean;
}
export interface Finding { label: string; detail: string }
export interface VerificationCheck { check: string; passed: boolean; detail: string; severity: "error" | "warning" }
export interface Verification { status: "passed" | "warning" | "failed"; summary: string; checks: VerificationCheck[] }

export interface StepResult {
  status?: string;
  summary?: string;
  findings?: Finding[];
  evidence?: Evidence[];
  assumptions?: string[];
  missing_information?: string[];
  confidence?: number | null;
  confidence_reasons?: ConfidenceReason[];
  recommendations?: string[];
  conflicts?: string[];
  verification?: Verification;
  /** Step data; the supplier comparison rows live in `data.comparison`. */
  data?: { comparison?: ComparisonRow[] } & Record<string, unknown>;
}

export interface ComparisonRow {
  id?: string; document_id?: string | null;
  vendor?: string; reference?: string; amount?: number | null; currency?: string | null;
  lead_time_weeks?: number | null; fails?: number; unknowns?: number; compliant?: boolean;
}

export interface JobListItem {
  id: string;
  title: string;
  instruction: string;
  status: JobStatus;
  status_message: string;
  progress: number;
  project_id: string;
  project_name: string | null;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
  deadline: string | null;
  is_demo: boolean;
  steps_total: number;
  steps_completed: number;
  current_step: string | null;
}

export interface JobStep {
  id: string;
  order: number;
  title: string;
  description: string;
  skill: string;
  specialist: string | null;
  specialist_name: string;
  status: StepStatus;
  started_at: string | null;
  completed_at: string | null;
  result_summary: string | null;
  result: StepResult;
  evidence: Evidence[];
  attempts: number;
  error: string | null;
  tools: string[];
}

export interface AgentExecution {
  id: string;
  step_id: string | null;
  specialist: string;
  specialist_name: string;
  reason_selected: string;
  input_summary: string;
  input_data: Record<string, unknown>;
  output: StepResult;
  confidence: number | null;
  status: string;
  started_at: string;
  finished_at: string | null;
}

export interface ToolExecution {
  id: string;
  step_id: string | null;
  tool_name: string;
  status: string;
  input: Record<string, unknown>;
  output: Record<string, unknown>;
  summary: string | null;
  is_external: boolean;
  is_simulated: boolean;
  idempotency_key: string | null;
  attempt: number;
  error: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface ActivityEntry {
  id: number;
  timestamp: string;
  job_id: string | null;
  step_id: string | null;
  action_id: string | null;
  action: string;
  category: string;
  tool_name: string | null;
  specialist: string | null;
  input_summary: string | null;
  output_summary: string | null;
  verification_result: string | null;
  approval_status: string | null;
  status: string;
  error_details: string | null;
  is_simulated: boolean;
}

export interface JobEventItem {
  id: number;
  type: string;
  message: string;
  step_id: string | null;
  data: Record<string, unknown>;
  created_at: string;
}

export interface JobDetail extends JobListItem {
  final_report: string | null;
  plan: {
    understanding: string;
    objectives: string[];
    constraints: string[];
    missing_information: string[];
    planner: string;
    mode: "ai" | "rules"; // "rules" = offline keyword planner (no AI model)
    created_at: string;
  } | null;
  steps: JobStep[];
  agent_executions: AgentExecution[];
  tool_executions: ToolExecution[];
  activity: ActivityEntry[];
  events: JobEventItem[];
  approvals: { id: string; title: string; status: string; target: string; action_type: string; step_id: string | null; created_at: string }[];
  waiting_for: { id: string; waiting_for: string; status: string; source: string; is_simulated: boolean; created_at: string }[];
  checkpoint: { saved_at: string; execution_state: string; next_action: string; can_resume: boolean } | null;
}

export interface SpecialistInfo {
  key: string;
  name: string;
  remote: boolean; // runs as a separate service, reached only through its contract
  contract: string | null;
  purpose: string;
  capabilities: string[];
  skills: { key: string; title: string }[];
  status: "working" | "idle";
  jobs_handled: number;
  last_execution: {
    at: string;
    job_id: string;
    job_title: string | null;
    summary: string | null;
    confidence: number | null;
    status: string;
  } | null;
}

// ---------------------------------------------------------------- Phase 3
export interface Approval {
  id: string;
  job_id: string;
  job_title: string | null;
  project_id: string;
  project_name: string | null;
  step_title: string | null;
  action_type: "send_email" | "update_record" | "place_purchase_order" | "contract_commitment" | string;
  title: string;
  description: string;
  reason: string;
  target: string;
  proposed_changes: {
    to?: string; subject?: string; body?: string;
    changes?: { record_type: string; record_id: string; ref: string; field: string; old?: string | null; new: string; source: string }[];
    summary?: string[];
    warnings?: string[]; // purchase orders: things to read before approving
    [k: string]: unknown;
  };
  evidence: Evidence[];
  is_irreversible: boolean;
  status: "pending" | "approved" | "rejected" | "executed" | "failed" | "superseded";
  assigned_to: { id: string; name: string; role: string } | null; // who must decide (a delegate while the PM is away)
  assigned_reason: string | null;
  decided_by: string | null;
  decided_at: string | null;
  decision_note: string | null;
  executed_at: string | null;
  created_at: string;
  is_demo: boolean;
}

export interface JourneyEntry {
  key: string;
  kind: "understood" | "step";
  title: string;
  status: string;
  description: string;
  specialist: string | null;
  at: string | null;
  notes: { message: string; at: string; type: string }[];
  is_current: boolean;
  added_by_amber: string | null;
  skill?: string;
  /** How Amber checked this step's output (null until it ran). */
  checked?: { status: "passed" | "warning" | "failed"; summary: string; checks: number; failed: string[] } | null;
  /** Remote specialists Amber asked during this step (Phase 4). */
  consulted?: { key: string; name: string; status: string; transport: string | null; contract: string | null; answer: string | null }[];
}

/** Two specialists disagreed: who said what, how Amber re-checked it, how it was settled. */
export interface SpecialistConflict {
  id: string; topic: string; subject: string;
  claims: { specialist: string; name: string; says: string; basis: string[] }[];
  tie_break: { method: string; finding: string; sides_with: string | null; quote?: string | null; page?: number | null };
  resolution: "resolved" | "escalated"; outcome: string; created_at: string; step_title: string | null;
}

export interface Journey {
  job: {
    id: string; title: string; instruction: string; status: JobStatus; project_name: string; progress: number;
    is_demo: boolean; steps_total: number; steps_completed: number; created_at: string; completed_at: string | null;
  };
  plan: { understanding: string; objectives: string[]; constraints: string[]; planner: string } | null;
  timeline: JourneyEntry[];
  conflicts: SpecialistConflict[];
  now: {
    status: string; headline: string; detail: string;
    approvals: { id: string; title: string; waiting_days: number }[];
    waiting_for: { id: string; text: string; waiting_days: number; is_simulated: boolean }[];
  };
  next: { title: string; text: string; condition: string | null }[];
  saved: { saved_at: string | null; execution_state: string; next_action: string; can_resume: boolean; will_continue_automatically: boolean };
  simulated_day: number;
}

export interface ActivityPage { total: number; items: (ActivityEntry & { job_title: string | null })[] }

export interface NotificationItem { id: string; kind: string; title: string; body: string; job_id: string | null; is_read: boolean; created_at: string }

export interface SimulationStatus {
  day: number;
  waiting: { id: string; job_id: string; waiting_for: string; vendor: string | null; waiting_days: number; reply_expected: boolean }[];
  injected_faults: Record<string, { succeed_first: number; failures: number }>;
}

export type WorldEventKind = "price_change" | "approver_leave" | "tool_outage";

// ---------------------------------------------------------------- Phase 4
export interface ProjectDetail extends Project {
  counts: { documents: number; vendors: number; submittals: number; purchase_orders: number; deliveries: number; schedule_activities: number; jobs: number };
  created_at: string;
}

export interface DocumentItem {
  id: string;
  project_id: string;
  title: string;
  filename: string;
  doc_type: string;
  file_format: "pdf" | "docx" | "xlsx" | "csv" | "txt";
  size_bytes: number;
  tags: string[];
  meta: { pages?: number; sheets?: Record<string, number>; rows?: number; lines?: number; paragraphs?: number; tables?: number; characters?: number; truncated?: boolean; warning?: string };
  source: "upload" | "demo" | "job_attachment";
  is_demo: boolean;
  uploaded_at: string;
  has_file: boolean;
}

export interface DocumentDetail extends DocumentItem {
  text: string;
  text_truncated: boolean;
  used_in: { job_id: string; job_title: string; step_title: string; at: string | null }[];
  attached_to: { job_id: string; job_title: string }[];
}

export interface ProjectRecords {
  vendors: { id: string; name: string; trade: string; contact_name: string; contact_email: string; phone: string; is_demo: boolean; open_submittals: number }[];
  submittals: { id: string; number: string; title: string; spec_section: string; vendor: string | null; status: string; required_by: string; submitted_on: string | null; committed_date: string | null; has_document: boolean; document_id: string | null; days_overdue: number; notes: string }[];
  purchase_orders: { id: string; po_number: string; description: string; vendor: string | null; amount: number; currency: string; status: string; issued_on: string }[];
  deliveries: { id: string; item: string; po_number: string; vendor: string | null; planned_date: string; revised_date: string | null; actual_date: string | null; status: string; slip_days: number; notes: string }[];
  schedule: { code: string; name: string; start: string; finish: string; predecessors: string[]; is_critical: boolean; float_days: number; percent_complete: number }[];
}

export interface SearchResults {
  query: string;
  documents: { id: string; title: string; filename: string; project_id: string; snippet: string }[];
  jobs: { id: string; title: string; status: string }[];
  vendors: { id: string; name: string; trade: string; project_id: string }[];
  submittals: { id: string; number: string; title: string; status: string; project_id: string }[];
}

export interface AppSettings {
  profile: { name: string; email: string; role: string } | null;
  ai: { provider: string; model: string; use_for_planning: boolean; use_for_summaries: boolean };
  execution: { step_delay_seconds: number; max_step_attempts: number; reply_timeout_days: number; confidence_threshold: number };
  simulation: { seconds_per_day: number; chaos_seed: number | null };
  notifications: { approvals: boolean; completed: boolean; vendor_replies: boolean; failures: boolean };
  projects: { default_project_id: string | null; default_overdue_days: number };
  ai_status: {
    providers: { id: string; label: string; key_configured: boolean; default_model: string }[];
    active: string; using_ai: boolean; note: string | null;
  };
  integrations: { name: string; description: string; category: string; external: boolean; simulated: boolean }[];
  data: { demo_mode: boolean; database: string; database_size_kb: number; documents: number; jobs: number; audit_entries: number; secrets: string };
}

// ---------------------------------------------------------------- Phase 7: daily view, sources, 3-click demo
export interface DailyProject {
  project_id: string; project_name: string; since: string;
  emails: { count: number; flagged: number; items: { id: string; subject: string; from: string; to: string; direction: string; sent_at: string; flagged: boolean; reasons: string[] }[] };
  records: { count: number; items: { kind: string; id: string; what: string; source: string; quote: string | null; at: string }[] };
  approvals_waiting: { count: number; new: number; items: { id: string; title: string; job_id: string; irreversible: boolean; since: string; new: boolean }[] };
  jobs: { count: number; completed: number; failed: number; items: { id: string; title: string; status: string; at: string; message: string }[] };
  conflicts: { count: number; needs_person: number; items: { id: string; job_id: string; topic: string; subject: string; needs_person: boolean; outcome: string; at: string }[] };
}
export interface Daily { business_date: string; simulated_days: number; projects: DailyProject[] }

export interface EmailSource { id: string; subject: string; from: string; to: string; direction: string; sent_at: string; body: string; is_simulated: boolean }
export interface DemoStart {
  enabled: boolean; projects: { id: string; name: string }[];
  headline: { title: string; instruction: string };
}

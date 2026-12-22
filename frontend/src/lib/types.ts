// The JSON the Python server answers with (marketing/web/app.py, goal_routes.py).

export type User = { email: string };

export type Session = {
  user: User | null;
  csrf: string;
  runs_left: number;
  runs_per_day: number;
  needs_code: boolean;
};

export type AgentStatus = "queued" | "running" | "waiting" | "done" | "failed" | "stopped";

export type AgentRunSummary = {
  id: number;
  agent: string;
  title: string;
  message: string;
  status: AgentStatus;
  created_at: number;
  cost: number;
};

export type AgentRun = AgentRunSummary & {
  log: string[];
  question: string | null;
  reply: string;
  error: string;
  files: string[];
  can_stop: boolean;
  can_retry: boolean;
};

export type Overview = {
  has_profile: boolean;
  agents: { key: string; title: string }[];
  runs: AgentRunSummary[];
  files: string[];
};

export type When = { key: string; words: string[] };

export type Question = {
  key: string;
  section: string;
  text: string;
  example: string;
  required: boolean;
  when: When | null;
};

export type ProfileForm = { questions: Question[]; answers: Record<string, string>; missing: string[] };

export type GoalStatus =
  | "queued"
  | "running"
  | "waiting_approval"
  | "interrupted"
  | "done"
  | "not_done"
  | "failed"
  | "stopped"
  | "stale";

export type GoalInfo = { key: string; title: string; description: string; requires?: string | null };

export type GoalRunSummary = {
  id: number;
  goal: string;
  title: string;
  status: GoalStatus;
  status_words: string;
  cost_usd: number;
  created_at: number;
};

export type Goals = { ready: GoalInfo[]; soon: GoalInfo[]; runs: GoalRunSummary[]; runs_left: number };

export type FieldKind =
  | "text"
  | "textarea"
  | "date"
  | "integer"
  | "number"
  | "checkbox"
  | "select"
  | "multi"
  | "list";

export type FormField = {
  name: string;
  title: string;
  description: string;
  kind: FieldKind;
  required: boolean;
  minimum: number | null;
  maximum: number | null;
  max_length: number | null;
  choices: string[];
};

export type FieldValue = string | boolean | string[];

export type GoalForm = GoalInfo & {
  ready: boolean;
  fields: FormField[];
  values: Record<string, FieldValue>;
  runs_left: number;
};

export type ApprovalItem = { key: string; channel: string; payload: Record<string, unknown>; text: string };

export type Approval = {
  id: number;
  kind: string;
  status: string;
  question: string;
  summary: string;
  items: ApprovalItem[];
  details: Record<string, unknown>;
  decision: { items?: string[] } | null;
};

export type GoalRecord = { key: string; status: string; data: Record<string, unknown> };

export type GoalRun = {
  id: number;
  goal: string;
  title: string;
  status: GoalStatus;
  status_words: string;
  reason: string;
  reason_words: string;
  error: string;
  note: string;
  executing: boolean;
  created_at: number;
  cost_usd: number;
  budget_usd: number;
  steps: number;
  max_steps: number;
  pending: Approval[];
  answered: Approval[];
  columns: string[];
  records: GoalRecord[];
  unmet: string[];
  downloads: string[];
  dry_runs: string[];
  delivery: { key: string; channel: string; status: string; reason: string }[];
  log: {
    seq: number;
    agent: string;
    kind: string;
    name: string;
    summary: string;
    args: unknown;
    cost_usd: number;
  }[];
  can_resume: boolean;
  can_stop: boolean;
  can_redeliver: boolean;
  lang: string;
  dir: "ltr" | "rtl";
};

export type Lead = {
  key: string;
  company: string;
  status: string;
  region: string;
  contacts: string[];
  source_url: string;
};

export type Leads = { leads: Lead[]; statuses: string[]; lang: string; dir: "ltr" | "rtl" };

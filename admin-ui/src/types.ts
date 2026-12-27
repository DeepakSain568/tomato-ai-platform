// Shapes returned by the control-plane API (control_plane/api/admin.py).
export const POLICIES = ["cheapest", "fastest", "best_quality"] as const;
export type Policy = (typeof POLICIES)[number];

export interface Team {
  id: string;
  name: string;
  policy: Policy;
  rpm: number;
  budget_inr: number;
  token_budget: number | null;
  blocked_topics: string[];
  allowed_models: string[] | null; // null = every enabled model
  route_policies: Record<string, Policy>;
  disabled: boolean;
  cache_enabled?: boolean;
  cache_ttl_s?: number;
  cache_threshold?: number; // min cosine similarity for a semantic hit
  cache_epoch?: number;
  shadow_enabled?: boolean;
  shadow_model?: string | null;
  shadow_sample_pct?: number; // 0-100
  created_at?: string;
  updated_at?: string;
}

export interface Usage {
  month: string; // YYYYMM
  spent_inr: number;
  tokens: number;
  budget_inr: number;
  token_budget: number | null;
  budget_used_pct: number | null;
}

export interface ApiKey {
  id: string;
  team_id: string;
  prefix: string;
  label: string | null;
  rpm: number | null;
  created_at: string;
  revoked_at: string | null;
}

export interface NewApiKey extends ApiKey {
  api_key: string; // plaintext, returned exactly once
}

export interface ModelRow {
  name: string;
  provider: string;
  inr_per_1m_input: number;
  inr_per_1m_output: number;
  quality: number;
  default_latency_ms: number;
  enabled: boolean;
  updated_at?: string;
}

export type CircuitState = "closed" | "open" | "half_open";

export interface ProviderStatus {
  provider: string;
  circuit: CircuitState;
  open_until: number | null;
}

export interface OverviewTeam extends Team {
  active_keys: number;
  usage: Usage;
}

export interface Overview {
  teams: OverviewTeam[];
  providers: ProviderStatus[];
  total_spent_inr: number;
}

export interface TeamDetail {
  team: Team;
  keys: ApiKey[];
  usage: Usage;
}

export interface CreateTeamResult {
  team: Team;
  key?: NewApiKey;
}

export interface AuditEntry {
  id: number;
  at: string;
  actor: string;
  action: string;
  entity: string;
  entity_id: string;
  detail: unknown;
}

// ---------- Phase 4: traces and dashboard (control_plane/api/observability.py)
export const TRACE_STATUSES = [
  "success", "stream_error", "all_providers_failed", "client_error", "rate_limited", "blocked",
  "budget_exceeded", "schema_validation_failed", "shadow_error",
] as const;
export const TRACE_SOURCES = ["api", "eval", "shadow"] as const;

export interface TraceSummary {
  trace_id: string;
  ts: string;
  team_id: string | null;
  status: string;
  http_status: number | null;
  requested_model: string | null;
  provider: string | null;
  model: string | null;
  policy: string | null;
  route: string | null;
  stream: boolean;
  fallback: boolean;
  cache_hit: boolean;
  cache_type: string | null;
  latency_ms: number | null;
  provider_ms: number | null;
  overhead_ms: number | null;
  prompt_tokens: number;
  completion_tokens: number;
  cost_inr: number;
  cost_saved_inr: number;
  source?: "api" | "eval" | "shadow";
  shadow_of?: string | null;
  prompt_name?: string | null;
  prompt_version?: number | null;
}

export interface TraceAttempt {
  provider: string;
  model: string;
  status?: number;
  error?: string;
}

export interface TraceDetail extends TraceSummary {
  detail: {
    attempts?: TraceAttempt[];
    pii?: Record<string, number>;
    input_preview?: string;
    output_preview?: string;
    schema?: string;
    schema_errors?: string[];
    blocked_topic?: string;
    cache?: string;
    cache_similarity?: number;
    cache_stored?: boolean;
    prompt?: { name: string; version: number; label: string | null };
    eval_run?: string;
    shadowed?: boolean;
    similarity?: number;
    exact_match?: boolean;
    json_match?: boolean | null;
    primary?: { trace_id: string; model: string | null; provider: string | null; provider_ms: number | null;
      latency_ms: number | null; cost_inr: number | null };
  };
}

export interface TracePage {
  traces: TraceSummary[];
  next_before: string | null;
}

export type TraceFilters = Partial<Record<
  "team_id" | "status" | "provider" | "model" | "cache_hit" | "source" | "prompt_name" | "shadow_of", string>>;

export interface StatsTotals {
  requests: number;
  success: number;
  errors: number;
  rejected: number;
  cache_hits: number;
  fallbacks: number;
  tokens: number;
  cost_inr: number;
  cost_saved_inr: number;
  error_rate: number;
  cache_hit_rate: number;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  p99_latency_ms: number | null;
  p50_overhead_ms: number | null;
  p95_overhead_ms: number | null;
}

export interface StatsPoint {
  t: string;
  requests: number;
  errors: number;
  cache_hits: number;
  cost_inr: number;
  p95_latency_ms: number | null;
}

export interface Stats {
  window: Window;
  team_id: string | null;
  since: string;
  until: string;
  bucket_s: number;
  totals: StatsTotals;
  series: StatsPoint[];
  by_model: { provider: string | null; model: string; requests: number; errors: number; cache_hits: number;
    tokens: number; cost_inr: number; p95_latency_ms: number | null }[];
  by_team: { team_id: string | null; team_name: string | null; requests: number; errors: number; rejected: number;
    cache_hits: number; cost_inr: number; cost_saved_inr: number; tokens: number }[];
  by_status: { status: string; count: number }[];
}

export const WINDOWS = ["1h", "24h", "7d"] as const;
export type Window = (typeof WINDOWS)[number];

export interface PipelineStatus {
  worker: { ts: number; age_s: number; host: string; ingested: number; dead_lettered: number;
    failed_batches: number; last_error: string | null } | null;
  worker_alive: boolean;
  stream: { length: number; pending: number | null; lag: number | null; error?: string } | null;
}

// ---------------------------------------------------------------- Phase 5: prompt registry
export type Role = "system" | "user" | "assistant";
export interface PromptMessage {
  role: Role;
  content: string;
}

export interface PromptVersion {
  prompt_id: string;
  version: number;
  messages: PromptMessage[];
  model: string | null;
  params: Record<string, number | string | string[]>;
  response_format: Record<string, unknown> | null;
  variables: string[];
  note: string | null;
  created_by: string;
  created_at: string;
}

export interface RunBrief {
  id: string;
  status: RunStatus;
  dataset_name: string;
  created_at: string;
  pass_rate: number | null;
  cases: number | null;
}

export interface Prompt {
  id: string;
  team_id: string;
  name: string;
  description: string | null;
  labels: Record<string, number>;
  latest_version: number | null;
  version_count: number;
  created_at: string;
  updated_at: string;
  versions?: PromptVersion[];
  latest_runs?: Record<string, RunBrief>; // by version
}

export interface PromptVersionInput {
  messages: PromptMessage[];
  model: string | null;
  params: Record<string, number | string | string[]>;
  response_format: Record<string, unknown> | null;
  note: string | null;
}

// ---------------------------------------------------------------- Phase 5: evals
export const CHECK_TYPES = [
  "contains", "not_contains", "equals", "regex", "json_valid", "json_schema", "json_path", "status",
  "max_latency_ms", "max_cost_inr", "llm_judge",
] as const;
export type CheckType = (typeof CHECK_TYPES)[number];

export interface Check {
  type: CheckType;
  value?: unknown;
  path?: string;
  json_schema?: Record<string, unknown>;
  rubric?: string;
  model?: string;
  case_sensitive?: boolean;
}

export interface EvalCase {
  id: string;
  variables?: Record<string, unknown>;
  messages?: PromptMessage[];
  checks: Check[];
  tags?: string[];
}

export interface DatasetBrief {
  id: string;
  team_id: string;
  name: string;
  description: string | null;
  case_count: number;
  created_at: string;
  updated_at: string;
}

export interface Dataset extends Omit<DatasetBrief, "case_count"> {
  cases: EvalCase[];
}

export type RunStatus = "queued" | "running" | "completed" | "failed" | "cancelled";

export interface RunSummary {
  cases: number;
  passed: number;
  failed: number;
  errored: number;
  pass_rate: number;
  avg_score: number;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  cost_inr: number;
  tokens: number;
  by_check: Record<string, { passed: number; total: number }>;
}

export interface EvalRun {
  id: string;
  team_id: string;
  prompt_id: string;
  prompt_name: string;
  prompt_version: number;
  dataset_id: string;
  dataset_name: string;
  model: string | null;
  concurrency: number;
  status: RunStatus;
  summary: Partial<RunSummary>;
  error: string | null;
  created_by: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface CheckResult {
  type: string;
  passed: boolean;
  detail: string;
}

export interface EvalResult {
  run_id: string;
  case_id: string;
  idx: number;
  passed: boolean;
  score: number;
  http_status: number | null;
  output: string | null;
  checks: CheckResult[];
  latency_ms: number | null;
  cost_inr: number;
  tokens: number;
  trace_id: string | null;
  error: string | null;
}

export interface RunDetail {
  run: EvalRun;
  results: EvalResult[];
}

export type Change = "regressed" | "fixed" | "still_passing" | "still_failing" | "only_in_one";

export interface Comparison {
  a: EvalRun;
  b: EvalRun;
  counts: Record<Change, number>;
  delta: Record<"pass_rate" | "avg_score" | "p50_latency_ms" | "p95_latency_ms" | "cost_inr", number | null>;
  same_dataset: boolean;
  cases: {
    case_id: string;
    change: Change;
    a: { passed: boolean; score: number; output: string | null; latency_ms: number | null } | null;
    b: { passed: boolean; score: number; output: string | null; latency_ms: number | null } | null;
  }[];
}

// ---------------------------------------------------------------- Phase 6: shadow traffic
export interface ShadowPair {
  primary_model: string | null;
  shadow_model: string;
  samples: number;
  shadow_success: number;
  shadow_error_rate: number;
  avg_similarity: number | null;
  exact_match_rate: number | null;
  json_match_rate: number | null;
  json_compared: number;
  shadow_p50_ms: number | null;
  shadow_p95_ms: number | null;
  primary_p50_ms: number | null;
  primary_p95_ms: number | null;
  shadow_avg_cost_inr: number | null;
  primary_avg_cost_inr: number | null;
  shadow_cost_inr: number;
}

export interface ShadowReport {
  window: Window;
  team_id: string | null;
  since: string;
  until: string;
  pairs: ShadowPair[];
  teams: { id: string; name: string; shadow_enabled: boolean; shadow_model: string | null; shadow_sample_pct: number }[];
}

// ---- Refund agent (Phase 6 reference app), reached through /api/agent/*
export interface AgentStatus { configured: boolean; reachable: boolean; detail: string | null }
export interface AgentOrder {
  id: string; status: string; total_inr: number; delivered_on: string | null; items: string[]; refunded_inr: number;
}
export interface AgentCustomer { id: string; name: string; orders: AgentOrder[] }
export interface AgentAction { tool: string | null; arguments: unknown; result: unknown }
export interface AgentChatResult {
  conversation_id: string; reply: string; actions: AgentAction[]; escalated: boolean; steps: number;
  stopped: string | null; trace_ids: string[];
}
export interface AgentRefund {
  id: string; day: string; customer_id: string; order_id: string; amount_inr: number; reason: string; conversation_id: string;
}
export interface AgentTicket {
  id: string; customer_id: string; order_id: string | null; conversation_id: string; reason: string; amount_inr?: number;
}
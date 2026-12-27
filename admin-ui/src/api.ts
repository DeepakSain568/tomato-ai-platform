// Thin client for the control-plane admin API. Same origin in production (nginx /api),
// proxied to :8001 by Vite in development.
import type {
  AgentChatResult, AgentCustomer, AgentRefund, AgentStatus, AgentTicket, AuditEntry, Comparison, CreateTeamResult, Dataset, DatasetBrief, EvalCase, EvalRun, ModelRow, NewApiKey, Overview,
  PipelineStatus, Policy, Prompt, PromptMessage, PromptVersion, PromptVersionInput, ProviderStatus, RunDetail,
  ShadowReport, Stats, Team, TeamDetail, TraceDetail, TraceFilters, TracePage, Window,
} from "./types";

const TOKEN_KEY = "tomato.adminToken";

export const auth = {
  get(): string | null {
    try {
      return typeof window === "undefined" ? null : window.sessionStorage.getItem(TOKEN_KEY);
    } catch {
      return null;
    }
  },
  set(token: string): void {
    window.sessionStorage.setItem(TOKEN_KEY, token);
  },
  clear(): void {
    window.sessionStorage.removeItem(TOKEN_KEY);
  },
};

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

/** Turns a FastAPI error body ({detail: string | [{loc, msg}]}) into one readable line. */
export function errorMessage(status: number, body: unknown): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((d: { loc?: unknown[]; msg?: string }) => {
        const field = (d.loc ?? []).filter((p) => p !== "body").join(".");
        return field ? `${field}: ${d.msg}` : String(d.msg);
      })
      .join("; ");
  }
  return `Request failed (HTTP ${status})`;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {};
  const token = auth.get();
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const resp = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (resp.status === 204) return undefined as T;
  const data: unknown = await resp.json().catch(() => null);
  if (!resp.ok) {
    if (resp.status === 401 && path !== "/api/me") auth.clear();
    throw new ApiError(resp.status, errorMessage(resp.status, data));
  }
  return data as T;
}

export type TeamInput = Partial<{
  name: string;
  policy: Policy;
  rpm: number;
  budget_inr: number;
  token_budget: number | null;
  blocked_topics: string[];
  allowed_models: string[] | null;
  route_policies: Record<string, Policy>;
  disabled: boolean;
  cache_enabled: boolean;
  cache_ttl_s: number;
  cache_threshold: number;
  shadow_enabled: boolean;
  shadow_model: string | null;
  shadow_sample_pct: number;
}>;

/** Query string from non-empty values only. */
export function qs(params: Record<string, string | number | null | undefined>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== null && v !== undefined && v !== "") p.set(k, String(v));
  const s = p.toString();
  return s ? `?${s}` : "";
}

export const api = {
  // Refund agent (through the control plane, admin token)
  agentStatus: () => request<AgentStatus>("GET", "/api/agent/healthz"),
  agentCustomers: () => request<AgentCustomer[]>("GET", "/api/agent/customers"),
  agentChat: (customer_id: string, message: string, conversation_id: string | null) =>
    request<AgentChatResult>("POST", "/api/agent/chat", { customer_id, message, conversation_id }),
  agentRefunds: () => request<AgentRefund[]>("GET", "/api/agent/refunds"),
  agentTickets: () => request<AgentTicket[]>("GET", "/api/agent/tickets"),
  me: () => request<{ actor: string }>("GET", "/api/me"),
  overview: () => request<Overview>("GET", "/api/overview"),
  teams: () => request<Team[]>("GET", "/api/teams"),
  team: (id: string) => request<TeamDetail>("GET", `/api/teams/${encodeURIComponent(id)}`),
  createTeam: (body: TeamInput & { name: string; create_key?: boolean }) =>
    request<CreateTeamResult>("POST", "/api/teams", body),
  updateTeam: (id: string, changes: TeamInput) =>
    request<Team>("PATCH", `/api/teams/${encodeURIComponent(id)}`, changes),
  createKey: (teamId: string, label: string | null, rpm: number | null) =>
    request<NewApiKey>("POST", `/api/teams/${encodeURIComponent(teamId)}/keys`, { label, rpm }),
  revokeKey: (keyId: string) => request<unknown>("POST", `/api/keys/${encodeURIComponent(keyId)}/revoke`),
  models: () => request<ModelRow[]>("GET", "/api/models"),
  upsertModel: (m: ModelRow) =>
    request<ModelRow>("PUT", `/api/models/${encodeURIComponent(m.name)}`, {
      provider: m.provider,
      inr_per_1m_input: m.inr_per_1m_input,
      inr_per_1m_output: m.inr_per_1m_output,
      quality: m.quality,
      default_latency_ms: m.default_latency_ms,
      enabled: m.enabled,
    }),
  deleteModel: (name: string) => request<void>("DELETE", `/api/models/${encodeURIComponent(name)}`),
  providers: () => request<ProviderStatus[]>("GET", "/api/providers"),
  audit: () => request<AuditEntry[]>("GET", "/api/audit?limit=200"),
  resync: () => request<{ teams: number }>("POST", "/api/admin/resync"),
  purgeCache: (teamId: string) =>
    request<{ team_id: string; cache_epoch: number }>("POST", `/api/teams/${encodeURIComponent(teamId)}/cache/purge`),
  traces: (f: TraceFilters, before: string | null = null, limit = 50) =>
    request<TracePage>("GET", `/api/traces${qs({ ...f, before, limit })}`),
  trace: (id: string) => request<TraceDetail>("GET", `/api/traces/${encodeURIComponent(id)}`),
  stats: (window: Window, teamId: string | null) => request<Stats>("GET", `/api/stats${qs({ window, team_id: teamId })}`),
  pipeline: () => request<PipelineStatus>("GET", "/api/pipeline"),
  // Phase 5: prompt registry
  prompts: (teamId: string | null) => request<Prompt[]>("GET", `/api/prompts${qs({ team_id: teamId })}`),
  prompt: (id: string) => request<Prompt>("GET", `/api/prompts/${encodeURIComponent(id)}`),
  createPrompt: (body: { team_id: string; name: string; description?: string | null; version?: PromptVersionInput }) =>
    request<Prompt>("POST", "/api/prompts", body),
  updatePrompt: (id: string, description: string | null) =>
    request<Prompt>("PATCH", `/api/prompts/${encodeURIComponent(id)}`, { description }),
  addVersion: (id: string, v: PromptVersionInput) =>
    request<PromptVersion>("POST", `/api/prompts/${encodeURIComponent(id)}/versions`, v),
  setLabel: (id: string, label: string, version: number, force = false) =>
    request<Prompt>("PUT", `/api/prompts/${encodeURIComponent(id)}/labels/${encodeURIComponent(label)}`, { version, force }),
  deleteLabel: (id: string, label: string) =>
    request<Prompt>("DELETE", `/api/prompts/${encodeURIComponent(id)}/labels/${encodeURIComponent(label)}`),
  renderPrompt: (id: string, version: number, variables: Record<string, unknown>) =>
    request<{ messages: PromptMessage[] }>("POST", `/api/prompts/${encodeURIComponent(id)}/render`, { version, variables }),
  // Phase 5: evals
  datasets: (teamId: string | null) => request<DatasetBrief[]>("GET", `/api/evals/datasets${qs({ team_id: teamId })}`),
  dataset: (id: string) => request<Dataset>("GET", `/api/evals/datasets/${encodeURIComponent(id)}`),
  createDataset: (body: { team_id: string; name: string; description?: string | null; cases: EvalCase[] }) =>
    request<Dataset>("POST", "/api/evals/datasets", body),
  updateDataset: (id: string, changes: { description?: string | null; cases?: EvalCase[] }) =>
    request<Dataset>("PATCH", `/api/evals/datasets/${encodeURIComponent(id)}`, changes),
  deleteDataset: (id: string) => request<void>("DELETE", `/api/evals/datasets/${encodeURIComponent(id)}`),
  runs: (f: { team_id?: string | null; prompt_id?: string | null; dataset_id?: string | null }) =>
    request<EvalRun[]>("GET", `/api/evals/runs${qs({ ...f, limit: 100 })}`),
  run: (id: string) => request<RunDetail>("GET", `/api/evals/runs/${encodeURIComponent(id)}`),
  startRun: (body: { prompt_id: string; version: number; dataset_id: string; model?: string | null; concurrency?: number }) =>
    request<EvalRun>("POST", "/api/evals/runs", body),
  cancelRun: (id: string) => request<EvalRun>("POST", `/api/evals/runs/${encodeURIComponent(id)}/cancel`),
  compare: (a: string, b: string) => request<Comparison>("GET", `/api/evals/compare${qs({ a, b })}`),
  // Phase 6: shadow traffic
  shadow: (window: Window, teamId: string | null) =>
    request<ShadowReport>("GET", `/api/shadow${qs({ window, team_id: teamId })}`),
};
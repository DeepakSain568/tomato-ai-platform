export type Policy = "cheapest" | "fastest" | "best_quality";

export interface Team {
  id: string;
  name: string;
  policy: Policy;
  rpm: number;
  budget_inr: number;
  token_budget: number | null;
  blocked_topics: string[];
  allowed_models: string[] | null;
  route_policies: Record<string, Policy>;
  disabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface Usage {
  month: string;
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

export interface NewKey extends ApiKey {
  api_key: string;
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

export interface ProviderStatus {
  provider: string;
  circuit: "closed" | "open" | "half_open";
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

export interface AuditEntry {
  id: number;
  at: string;
  actor: string;
  action: string;
  entity: string;
  entity_id: string;
  detail: Record<string, unknown>;
}

export interface TeamDetail {
  team: Team;
  keys: ApiKey[];
  usage: Usage;
}

export const POLICIES: Policy[] = ["cheapest", "fastest", "best_quality"];

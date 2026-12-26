import type {
  AuditEntry,
  ModelRow,
  NewKey,
  Overview,
  ProviderStatus,
  Team,
  TeamDetail,
  ApiKey,
} from "./types";

const TOKEN_KEY = "tomato_admin_token";

export const auth = {
  get: () => sessionStorage.getItem(TOKEN_KEY) ?? "",
  set: (t: string) => sessionStorage.setItem(TOKEN_KEY, t),
  clear: () => sessionStorage.removeItem(TOKEN_KEY),
};

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

function errorMessage(status: number, body: unknown): string {
  if (body && typeof body === "object" && "detail" in body) {
    const d = (body as { detail: unknown }).detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d)) {
      return d
        .map(
          (e: { loc?: unknown[]; msg?: string }) =>
            `${(e.loc ?? []).slice(1).join(".")}: ${e.msg ?? "invalid"}`,
        )
        .join("; ");
    }
  }
  return `Request failed (${status})`;
}

async function request<T>(
  method: string,
  path: string,
  body?: unknown,
): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: {
      Authorization: `Bearer ${auth.get()}`,
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (res.status === 204) return undefined as T;
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    if (res.status === 401) auth.clear();
    throw new ApiError(res.status, errorMessage(res.status, data));
  }
  return data as T;
}

export type TeamInput = Partial<
  Omit<Team, "id" | "created_at" | "updated_at">
> & { create_key?: boolean };

export const api = {
  me: () => request<{ actor: string }>("GET", "/api/me"),
  overview: () => request<Overview>("GET", "/api/overview"),
  team: (id: string) => request<TeamDetail>("GET", `/api/teams/${id}`),
  createTeam: (t: TeamInput) =>
    request<{ team: Team; key?: NewKey }>("POST", "/api/teams", t),
  updateTeam: (id: string, t: TeamInput) =>
    request<Team>("PATCH", `/api/teams/${id}`, t),
  createKey: (teamId: string, label: string | null, rpm: number | null) =>
    request<NewKey>("POST", `/api/teams/${teamId}/keys`, { label, rpm }),
  revokeKey: (keyId: string) =>
    request<ApiKey>("POST", `/api/keys/${keyId}/revoke`),
  models: () => request<ModelRow[]>("GET", "/api/models"),
  upsertModel: (m: ModelRow) => {
    const { name, updated_at: _ignored, ...rest } = m;
    return request<ModelRow>(
      "PUT",
      `/api/models/${encodeURIComponent(name)}`,
      rest,
    );
  },
  deleteModel: (name: string) =>
    request<void>("DELETE", `/api/models/${encodeURIComponent(name)}`),
  providers: () => request<ProviderStatus[]>("GET", "/api/providers"),
  audit: () => request<AuditEntry[]>("GET", "/api/audit?limit=200"),
  resync: () => request<{ teams: number }>("POST", "/api/admin/resync"),
};

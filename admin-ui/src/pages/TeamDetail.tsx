import { useEffect, useState, type FormEvent } from "react";
import { api, type TeamInput } from "../api";
import { Badge, BudgetBar, Card, ErrorBanner, Field, NewKeyNotice } from "../components/ui";
import { num, policyLabel, when } from "../format";
import { POLICIES, type ApiKey, type ModelRow, type Policy, type Team, type TeamDetail as Detail } from "../types";
import { useAsync } from "../useAsync";

interface FormState {
  name: string;
  policy: Policy;
  rpm: string;
  budget_inr: string;
  token_budget: string;
  blocked_topics: string;
  restrictModels: boolean;
  allowed_models: string[];
  routes: { route: string; policy: Policy }[];
  disabled: boolean;
}

export function toForm(t: Team): FormState {
  return {
    name: t.name,
    policy: t.policy,
    rpm: String(t.rpm),
    budget_inr: String(t.budget_inr),
    token_budget: t.token_budget == null ? "" : String(t.token_budget),
    blocked_topics: t.blocked_topics.join(", "),
    restrictModels: t.allowed_models != null,
    allowed_models: t.allowed_models ?? [],
    routes: Object.entries(t.route_policies).map(([route, policy]) => ({ route, policy })),
    disabled: t.disabled,
  };
}

/** Builds a PATCH body containing only the fields that changed. */
export function diffTeam(t: Team, f: FormState): TeamInput {
  const out: TeamInput = {};
  if (f.name.trim() !== t.name) out.name = f.name.trim();
  if (f.policy !== t.policy) out.policy = f.policy;
  if (Number(f.rpm) !== t.rpm) out.rpm = Number(f.rpm);
  if (Number(f.budget_inr) !== t.budget_inr) out.budget_inr = Number(f.budget_inr);
  const tb = f.token_budget.trim() === "" ? null : Number(f.token_budget);
  if (tb !== t.token_budget) out.token_budget = tb;
  const topics = f.blocked_topics.split(",").map((s) => s.trim().toLowerCase()).filter(Boolean);
  if ([...new Set(topics)].sort().join("|") !== t.blocked_topics.join("|")) out.blocked_topics = topics;
  const allowed = f.restrictModels ? [...f.allowed_models].sort() : null;
  if (JSON.stringify(allowed) !== JSON.stringify(t.allowed_models ? [...t.allowed_models].sort() : null))
    out.allowed_models = allowed;
  const routes = Object.fromEntries(f.routes.filter((r) => r.route.trim()).map((r) => [r.route.trim(), r.policy]));
  if (JSON.stringify(routes) !== JSON.stringify(t.route_policies)) out.route_policies = routes;
  if (f.disabled !== t.disabled) out.disabled = f.disabled;
  return out;
}

function Settings({ team, models, onSaved }: { team: Team; models: ModelRow[]; onSaved: () => void }) {
  const [f, setF] = useState<FormState>(() => toForm(team));
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  useEffect(() => setF(toForm(team)), [team]);
  const set = <K extends keyof FormState>(k: K, v: FormState[K]) => {
    setSaved(false);
    setF((prev) => ({ ...prev, [k]: v }));
  };
  const changes = diffTeam(team, f);
  const dirty = Object.keys(changes).length > 0;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (f.restrictModels && f.allowed_models.length === 0) {
      setError("Select at least one model, or allow all models.");
      return;
    }
    try {
      await api.updateTeam(team.id, changes);
      setSaved(true);
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <Card title="Settings">
      <ErrorBanner error={error} />
      {saved && <div className="banner success">Saved. Gateways apply the change within a few seconds.</div>}
      <form onSubmit={submit}>
        <div className="grid-form">
          <Field label="Name">
            <input value={f.name} onChange={(e) => set("name", e.target.value)} required minLength={2} />
          </Field>
          <Field label="Default routing policy" hint='Used when a request sends model "auto" or an unknown model'>
            <select value={f.policy} onChange={(e) => set("policy", e.target.value as Policy)}>
              {POLICIES.map((p) => (
                <option key={p} value={p}>
                  {policyLabel(p)}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Requests / minute per key">
            <input type="number" min={1} value={f.rpm} onChange={(e) => set("rpm", e.target.value)} required />
          </Field>
          <Field label="Monthly budget (₹)">
            <input type="number" min={0} step="0.01" value={f.budget_inr} onChange={(e) => set("budget_inr", e.target.value)} required />
          </Field>
          <Field label="Monthly token budget" hint="Leave empty for unlimited">
            <input type="number" min={0} value={f.token_budget} onChange={(e) => set("token_budget", e.target.value)} />
          </Field>
          <Field label="Blocked topics" hint="Comma-separated, e.g. gambling, weapons">
            <input value={f.blocked_topics} onChange={(e) => set("blocked_topics", e.target.value)} />
          </Field>
        </div>

        <fieldset>
          <legend>Allowed models</legend>
          <label className="check">
            <input type="checkbox" checked={!f.restrictModels} onChange={(e) => set("restrictModels", !e.target.checked)} />
            All enabled models
          </label>
          {f.restrictModels && (
            <div className="checks">
              {models.map((m) => (
                <label className="check" key={m.name}>
                  <input
                    type="checkbox"
                    checked={f.allowed_models.includes(m.name)}
                    onChange={(e) =>
                      set("allowed_models", e.target.checked ? [...f.allowed_models, m.name] : f.allowed_models.filter((x) => x !== m.name))
                    }
                  />
                  {m.name} <span className="muted">({m.provider})</span>
                </label>
              ))}
            </div>
          )}
        </fieldset>

        <fieldset>
          <legend>Per-route policies</legend>
          <p className="hint">Requests sending header <code>X-Tomato-Route: &lt;route&gt;</code> use this policy instead.</p>
          {f.routes.map((r, i) => (
            <div className="row route-row" key={i}>
              <input
                aria-label="Route name"
                placeholder="route name"
                value={r.route}
                onChange={(e) => set("routes", f.routes.map((x, j) => (j === i ? { ...x, route: e.target.value } : x)))}
              />
              <select
                aria-label="Route policy"
                value={r.policy}
                onChange={(e) => set("routes", f.routes.map((x, j) => (j === i ? { ...x, policy: e.target.value as Policy } : x)))}
              >
                {POLICIES.map((p) => (
                  <option key={p} value={p}>
                    {policyLabel(p)}
                  </option>
                ))}
              </select>
              <button type="button" className="secondary" onClick={() => set("routes", f.routes.filter((_, j) => j !== i))}>
                Remove
              </button>
            </div>
          ))}
          <button type="button" className="secondary" onClick={() => set("routes", [...f.routes, { route: "", policy: "fastest" }])}>
            Add route
          </button>
        </fieldset>

        <label className="check danger">
          <input type="checkbox" checked={f.disabled} onChange={(e) => set("disabled", e.target.checked)} />
          Disable team (all its keys stop working)
        </label>

        <div className="form-actions">
          <button type="submit" disabled={!dirty}>
            Save changes
          </button>
          <button type="button" className="secondary" disabled={!dirty} onClick={() => setF(toForm(team))}>
            Reset
          </button>
        </div>
      </form>
    </Card>
  );
}

export function KeysTable({ keys, onRevoke }: { keys: ApiKey[]; onRevoke: (k: ApiKey) => void }) {
  if (keys.length === 0) return <p className="muted">No keys.</p>;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Key</th>
            <th>Label</th>
            <th>RPM override</th>
            <th>Created</th>
            <th>Status</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {keys.map((k) => (
            <tr key={k.id}>
              <td>
                <code>{k.prefix}…</code>
              </td>
              <td>{k.label ?? "—"}</td>
              <td>{k.rpm ?? "team default"}</td>
              <td>{when(k.created_at)}</td>
              <td>{k.revoked_at ? <Badge tone="muted">revoked {when(k.revoked_at)}</Badge> : <Badge tone="ok">active</Badge>}</td>
              <td>
                {!k.revoked_at && (
                  <button type="button" className="danger" onClick={() => onRevoke(k)}>
                    Revoke
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Keys({ teamId, keys, onChange }: { teamId: string; keys: ApiKey[]; onChange: () => void }) {
  const [label, setLabel] = useState("");
  const [rpm, setRpm] = useState("");
  const [newKey, setNewKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function create(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const k = await api.createKey(teamId, label.trim() || null, rpm.trim() ? Number(rpm) : null);
      setNewKey(k.api_key);
      setLabel("");
      setRpm("");
      onChange();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function revoke(k: ApiKey) {
    if (!window.confirm(`Revoke key ${k.prefix}…? Requests using it will be rejected within seconds.`)) return;
    try {
      await api.revokeKey(k.id);
      onChange();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <Card title="API keys">
      {newKey && <NewKeyNotice apiKey={newKey} onDone={() => setNewKey(null)} />}
      <ErrorBanner error={error} />
      <KeysTable keys={keys} onRevoke={(k) => void revoke(k)} />
      <form className="row new-key" onSubmit={create}>
        <input aria-label="Key label" placeholder="label (optional)" value={label} onChange={(e) => setLabel(e.target.value)} />
        <input aria-label="RPM override" type="number" min={1} placeholder="RPM override (optional)" value={rpm} onChange={(e) => setRpm(e.target.value)} />
        <button type="submit">Create key</button>
      </form>
    </Card>
  );
}

export function TeamDetail({ teamId }: { teamId: string }) {
  const detail = useAsync<Detail>(() => api.team(teamId), [teamId]);
  const models = useAsync(api.models);
  const d = detail.data;
  return (
    <>
      <div className="page-head">
        <h1>
          <a href="#/">Overview</a> / {d?.team.name ?? "…"}
        </h1>
        {d && <code className="muted">{d.team.id}</code>}
      </div>
      <ErrorBanner error={detail.error ?? models.error} />
      {d && (
        <>
          <Card title={`Usage · ${d.usage.month.slice(0, 4)}-${d.usage.month.slice(4)}`}>
            <div className="stats">
              <div className="stat wide">
                <span className="muted">₹ budget</span>
                <BudgetBar spent={d.usage.spent_inr} budget={d.usage.budget_inr} />
              </div>
              <div className="stat">
                <span className="muted">Tokens</span>
                <strong>
                  {num(d.usage.tokens)}
                  {d.usage.token_budget != null && <span className="muted"> / {num(d.usage.token_budget)}</span>}
                </strong>
              </div>
            </div>
          </Card>
          <Settings team={d.team} models={models.data ?? []} onSaved={() => void detail.reload()} />
          <Keys teamId={teamId} keys={d.keys} onChange={() => void detail.reload()} />
        </>
      )}
    </>
  );
}
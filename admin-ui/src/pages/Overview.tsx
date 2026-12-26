import { useState, type FormEvent } from "react";
import { api } from "../api";
import {
  Badge,
  BudgetBar,
  Card,
  ErrorBanner,
  Field,
  NewKeyNotice,
  circuitTone,
} from "../components/ui";
import { inr, num, policyLabel } from "../format";
import { POLICIES, type Overview as OverviewData, type Policy } from "../types";
import { useAsync } from "../useAsync";

export function OverviewView({
  data,
  onOpen,
}: {
  data: OverviewData;
  onOpen: (id: string) => void;
}) {
  return (
    <>
      <div className="stats">
        <div className="stat">
          <span className="muted">Teams</span>
          <strong>{data.teams.length}</strong>
        </div>
        <div className="stat">
          <span className="muted">Spend this month</span>
          <strong>{inr(data.total_spent_inr)}</strong>
        </div>
        {data.providers.map((p) => (
          <div className="stat" key={p.provider}>
            <span className="muted">{p.provider}</span>
            <Badge
              tone={circuitTone(p.circuit)}
            >{`circuit ${p.circuit.replace("_", "-")}`}</Badge>
          </div>
        ))}
      </div>
      <Card title="Teams">
        {data.teams.length === 0 ? (
          <p className="muted">No teams yet. Create one below.</p>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Team</th>
                  <th>Policy</th>
                  <th>RPM / key</th>
                  <th>Budget (this month)</th>
                  <th>Tokens</th>
                  <th>Keys</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {data.teams.map((t) => (
                  <tr
                    key={t.id}
                    className="clickable"
                    onClick={() => onOpen(t.id)}
                  >
                    <td>
                      <a
                        href={`#/teams/${t.id}`}
                        onClick={(e) => e.stopPropagation()}
                      >
                        {t.name}
                      </a>
                    </td>
                    <td>{policyLabel(t.policy)}</td>
                    <td>{num(t.rpm)}</td>
                    <td>
                      <BudgetBar
                        spent={t.usage.spent_inr}
                        budget={t.budget_inr}
                      />
                    </td>
                    <td>
                      {num(t.usage.tokens)}
                      {t.token_budget != null && (
                        <span className="muted"> / {num(t.token_budget)}</span>
                      )}
                    </td>
                    <td>{t.active_keys}</td>
                    <td>
                      {t.disabled ? (
                        <Badge tone="muted">disabled</Badge>
                      ) : (
                        <Badge tone="ok">active</Badge>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </>
  );
}

function CreateTeam({ onCreated }: { onCreated: () => void }) {
  const [name, setName] = useState("");
  const [policy, setPolicy] = useState<Policy>("cheapest");
  const [rpm, setRpm] = useState("60");
  const [budget, setBudget] = useState("1000");
  const [error, setError] = useState<string | null>(null);
  const [newKey, setNewKey] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const out = await api.createTeam({
        name: name.trim(),
        policy,
        rpm: Number(rpm),
        budget_inr: Number(budget),
      });
      setNewKey(out.key?.api_key ?? null);
      setName("");
      onCreated();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <Card title="Create team">
      {newKey && (
        <NewKeyNotice apiKey={newKey} onDone={() => setNewKey(null)} />
      )}
      <ErrorBanner error={error} />
      <form className="grid-form" onSubmit={submit}>
        <Field label="Name">
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="refund-team"
            required
            minLength={2}
          />
        </Field>
        <Field label="Routing policy">
          <select
            value={policy}
            onChange={(e) => setPolicy(e.target.value as Policy)}
          >
            {POLICIES.map((p) => (
              <option key={p} value={p}>
                {policyLabel(p)}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Requests / minute per key">
          <input
            type="number"
            min={1}
            value={rpm}
            onChange={(e) => setRpm(e.target.value)}
            required
          />
        </Field>
        <Field label="Monthly budget (₹)">
          <input
            type="number"
            min={0}
            step="0.01"
            value={budget}
            onChange={(e) => setBudget(e.target.value)}
            required
          />
        </Field>
        <div className="form-actions">
          <button type="submit">Create team + key</button>
        </div>
      </form>
    </Card>
  );
}

export function Overview() {
  const { data, error, loading, reload } = useAsync(api.overview);
  return (
    <>
      <div className="page-head">
        <h1>Overview</h1>
        <button
          type="button"
          className="secondary"
          onClick={() => void reload()}
          disabled={loading}
        >
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      </div>
      <ErrorBanner error={error} />
      {data && (
        <OverviewView
          data={data}
          onOpen={(id) => (window.location.hash = `#/teams/${id}`)}
        />
      )}
      <CreateTeam onCreated={() => void reload()} />
    </>
  );
}

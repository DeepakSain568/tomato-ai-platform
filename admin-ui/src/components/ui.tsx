import { useState, type ReactNode } from "react";
import { inr } from "../format";

export function Card({ title, actions, children }: { title?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="card">
      {(title || actions) && (
        <header className="card-head">
          <h2>{title}</h2>
          <div className="row">{actions}</div>
        </header>
      )}
      {children}
    </section>
  );
}

export function ErrorBanner({ error }: { error: string | null }) {
  return error ? (
    <div className="banner error" role="alert">
      {error}
    </div>
  ) : null;
}

export function Badge({ tone, children }: { tone: "ok" | "warn" | "bad" | "muted"; children: ReactNode }) {
  return <span className={`badge ${tone}`}>{children}</span>;
}

export function BudgetBar({ spent, budget }: { spent: number; budget: number }) {
  const pct = budget > 0 ? Math.min(100, (spent / budget) * 100) : spent > 0 ? 100 : 0;
  const tone = pct >= 90 ? "bad" : pct >= 70 ? "warn" : "ok";
  return (
    <div className="budget" title={`${pct.toFixed(1)}% used`}>
      <div className="budget-text">
        {inr(spent)} <span className="muted">/ {inr(budget)}</span>
      </div>
      <div className="bar" role="progressbar" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={100}>
        <div className={`fill ${tone}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

export function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="hint">{hint}</span>}
    </label>
  );
}

/** Shows a freshly created API key exactly once. */
export function NewKeyNotice({ apiKey, onDone }: { apiKey: string; onDone: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="banner success" role="status">
      <strong>New API key: copy it now, it won't be shown again.</strong>
      <div className="row key-row">
        <code className="key">{apiKey}</code>
        <button
          type="button"
          onClick={async () => {
            await navigator.clipboard.writeText(apiKey);
            setCopied(true);
          }}
        >
          {copied ? "Copied" : "Copy"}
        </button>
        <button type="button" className="secondary" onClick={onDone}>
          Done
        </button>
      </div>
    </div>
  );
}

export function circuitTone(state: string): "ok" | "warn" | "bad" {
  return state === "closed" ? "ok" : state === "half_open" ? "warn" : "bad";
}

export function Kpi({ label, value, sub, tone }: { label: string; value: string; sub?: string; tone?: "bad" | "warn" | "ok" }) {
  return (
    <div className="stat kpi">
      <span className="muted">{label}</span>
      <strong className={tone ? `tone-${tone}` : undefined}>{value}</strong>
      {sub && <span className="hint">{sub}</span>}
    </div>
  );
}

/** Team picker used by the Prompts, Evals and Shadow pages. */
export function TeamSelect({ teams, value, onChange, allLabel = "All teams" }: {
  teams: { id: string; name: string }[]; value: string; onChange: (id: string) => void; allLabel?: string | null;
}) {
  return (
    <select aria-label="Team" value={value} onChange={(e) => onChange(e.target.value)}>
      {allLabel !== null && <option value="">{allLabel}</option>}
      {teams.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
    </select>
  );
}
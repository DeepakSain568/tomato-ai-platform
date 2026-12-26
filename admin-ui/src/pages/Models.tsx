import { useState } from "react";
import { api } from "../api";
import { Card, ErrorBanner } from "../components/ui";
import type { ModelRow } from "../types";
import { useAsync } from "../useAsync";

const EMPTY: ModelRow = {
  name: "",
  provider: "openai",
  inr_per_1m_input: 0,
  inr_per_1m_output: 0,
  quality: 70,
  default_latency_ms: 800,
  enabled: true,
};

function ModelEditor({
  initial,
  isNew,
  onSaved,
  onDelete,
}: {
  initial: ModelRow;
  isNew: boolean;
  onSaved: () => void;
  onDelete?: () => void;
}) {
  const [m, setM] = useState<ModelRow>(initial);
  const [error, setError] = useState<string | null>(null);
  const dirty = JSON.stringify(m) !== JSON.stringify(initial);
  const numField = (k: keyof ModelRow, step = "1") => (
    <input
      type="number"
      min={0}
      step={step}
      aria-label={String(k)}
      value={String(m[k])}
      onChange={(e) =>
        setM({ ...m, [k]: e.target.value === "" ? 0 : Number(e.target.value) })
      }
    />
  );

  async function save() {
    setError(null);
    if (!m.name.trim()) {
      setError("Model name is required");
      return;
    }
    try {
      await api.upsertModel({ ...m, name: m.name.trim() });
      onSaved();
      if (isNew) setM(EMPTY);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <>
      <tr>
        <td>
          {isNew ? (
            <input
              aria-label="name"
              placeholder="model id"
              value={m.name}
              onChange={(e) => setM({ ...m, name: e.target.value })}
            />
          ) : (
            <code>{m.name}</code>
          )}
        </td>
        <td>
          <input
            aria-label="provider"
            value={m.provider}
            onChange={(e) =>
              setM({ ...m, provider: e.target.value.toLowerCase() })
            }
          />
        </td>
        <td>{numField("inr_per_1m_input", "0.01")}</td>
        <td>{numField("inr_per_1m_output", "0.01")}</td>
        <td>{numField("quality")}</td>
        <td>{numField("default_latency_ms")}</td>
        <td>
          <input
            type="checkbox"
            aria-label="enabled"
            checked={m.enabled}
            onChange={(e) => setM({ ...m, enabled: e.target.checked })}
          />
        </td>
        <td className="row">
          <button type="button" disabled={!dirty} onClick={() => void save()}>
            {isNew ? "Add" : "Save"}
          </button>
          {onDelete && (
            <button type="button" className="danger" onClick={onDelete}>
              Delete
            </button>
          )}
        </td>
      </tr>
      {error && (
        <tr>
          <td colSpan={8}>
            <ErrorBanner error={error} />
          </td>
        </tr>
      )}
    </>
  );
}

export function Models() {
  const { data, error, reload } = useAsync(api.models);
  const [actionError, setActionError] = useState<string | null>(null);

  async function remove(name: string) {
    if (
      !window.confirm(
        `Delete model ${name}? Teams restricted to it will lose access.`,
      )
    )
      return;
    try {
      await api.deleteModel(name);
      void reload();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <>
      <div className="page-head">
        <h1>Model catalog</h1>
      </div>
      <div className="banner warn">
        Prices drive ₹ budgets and the <em>cheapest</em> policy; quality drives{" "}
        <em>best quality</em>. Use your providers' current prices converted to
        INR, and quality scores from your eval runs.
      </div>
      <ErrorBanner error={error ?? actionError} />
      <Card>
        <div className="table-wrap">
          <table className="models">
            <thead>
              <tr>
                <th>Model</th>
                <th>Provider</th>
                <th>₹ / 1M input</th>
                <th>₹ / 1M output</th>
                <th>Quality (0–100)</th>
                <th>Seed latency (ms)</th>
                <th>Enabled</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {(data ?? []).map((m) => (
                <ModelEditor
                  key={`${m.name}-${m.updated_at ?? ""}`}
                  initial={m}
                  isNew={false}
                  onSaved={() => void reload()}
                  onDelete={() => void remove(m.name)}
                />
              ))}
              <ModelEditor
                key="new"
                initial={EMPTY}
                isNew
                onSaved={() => void reload()}
              />
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}

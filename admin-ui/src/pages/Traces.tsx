import { useEffect, useState, type ReactNode } from "react";
import { api, qs } from "../api";
import { Badge, Card, ErrorBanner } from "../components/ui";
import { inr, ms, num, statusTone, when } from "../format";
import { TRACE_SOURCES, TRACE_STATUSES, type Team, type TraceDetail, type TraceFilters, type TraceSummary } from "../types";
import { useAsync } from "../useAsync";

const FILTER_KEYS = ["team_id", "status", "provider", "model", "cache_hit", "source", "prompt_name", "shadow_of"] as const;

export function filtersFrom(params: Record<string, string> | undefined): TraceFilters {
  const f: TraceFilters = {};
  for (const k of FILTER_KEYS) if (params?.[k]) f[k] = params[k];
  return f;
}

export function CacheBadge({ t }: { t: Pick<TraceSummary, "cache_hit" | "cache_type"> }) {
  return t.cache_hit ? <Badge tone="ok">{t.cache_type ?? "hit"}</Badge> : <span className="muted">—</span>;
}

export function SourceBadge({ t }: { t: Pick<TraceSummary, "source"> }) {
  return t.source === "eval" ? <Badge tone="muted">eval</Badge> : t.source === "shadow" ? <Badge tone="warn">shadow</Badge> : null;
}

export function TracesTable({ rows, teams }: { rows: TraceSummary[]; teams: Record<string, string> }) {
  if (rows.length === 0) return <p className="muted">No traces match these filters.</p>;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Time</th><th>Team</th><th>Status</th><th>Model</th><th>Latency</th><th>Tokens</th><th>Cost</th><th>Cache</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.trace_id} className="clickable" onClick={() => { window.location.hash = `#/traces/${r.trace_id}`; }}>
              <td><a href={`#/traces/${r.trace_id}`}>{when(r.ts)}</a></td>
              <td>{r.team_id ? teams[r.team_id] ?? r.team_id : "—"}</td>
              <td>
                <Badge tone={statusTone(r.status)}>{r.status}</Badge>
                {r.fallback && <> <Badge tone="warn">fallback</Badge></>}
                {r.source && r.source !== "api" && <> <SourceBadge t={r} /></>}
              </td>
              <td>
                {r.model ?? <span className="muted">{r.requested_model ?? "—"}</span>}{r.stream && <span className="muted"> · SSE</span>}
                {r.prompt_name && <div className="muted small">prompt {r.prompt_name}@v{r.prompt_version}</div>}
              </td>
              <td>{ms(r.latency_ms)}</td>
              <td>{num(r.prompt_tokens + r.completion_tokens)}</td>
              <td>{r.cache_hit ? <span className="muted">saved {inr(r.cost_saved_inr)}</span> : inr(r.cost_inr)}</td>
              <td><CacheBadge t={r} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Traces({ params }: { params?: Record<string, string> }) {
  const filters = filtersFrom(params);
  const key = JSON.stringify(filters);
  const [rows, setRows] = useState<TraceSummary[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const teams = useAsync<Team[]>(api.teams);
  const teamNames = Object.fromEntries((teams.data ?? []).map((t) => [t.id, t.name]));

  async function load(before: string | null) {
    setLoading(true);
    setError(null);
    try {
      const page = await api.traces(filters, before);
      setRows((prev) => (before ? [...prev, ...page.traces] : page.traces));
      setNext(page.next_before);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }

  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { void load(null); }, [key]);

  const setFilter = (k: (typeof FILTER_KEYS)[number], v: string) => {
    window.location.hash = `#/traces${qs({ ...filters, [k]: v })}`;
  };

  return (
    <>
      <div className="page-head">
        <h1>Traces</h1>
        <button type="button" className="secondary" onClick={() => void load(null)}>Refresh</button>
      </div>
      <Card>
        <form className="row filters" onSubmit={(e) => e.preventDefault()}>
          <select aria-label="Team" value={filters.team_id ?? ""} onChange={(e) => setFilter("team_id", e.target.value)}>
            <option value="">All teams</option>
            {(teams.data ?? []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
          </select>
          <select aria-label="Status" value={filters.status ?? ""} onChange={(e) => setFilter("status", e.target.value)}>
            <option value="">Any status</option>
            {TRACE_STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
          <select aria-label="Cache" value={filters.cache_hit ?? ""} onChange={(e) => setFilter("cache_hit", e.target.value)}>
            <option value="">Cache: any</option>
            <option value="true">Cache hits</option>
            <option value="false">Not from cache</option>
          </select>
          <select aria-label="Source" value={filters.source ?? ""} onChange={(e) => setFilter("source", e.target.value)}>
            <option value="">Any source</option>
            {TRACE_SOURCES.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
          <input aria-label="Prompt" placeholder="prompt name" defaultValue={filters.prompt_name ?? ""} key={`n${filters.prompt_name ?? ""}`}
            onBlur={(e) => e.target.value !== (filters.prompt_name ?? "") && setFilter("prompt_name", e.target.value.trim())} />
          <input aria-label="Provider" placeholder="provider" defaultValue={filters.provider ?? ""} key={`p${filters.provider ?? ""}`}
            onBlur={(e) => e.target.value !== (filters.provider ?? "") && setFilter("provider", e.target.value.trim())} />
          <input aria-label="Model" placeholder="model" defaultValue={filters.model ?? ""} key={`m${filters.model ?? ""}`}
            onBlur={(e) => e.target.value !== (filters.model ?? "") && setFilter("model", e.target.value.trim())} />
          {Object.keys(filters).length > 0 && <a href="#/traces">Clear filters</a>}
        </form>
        <ErrorBanner error={error} />
        {!loading || rows.length ? <TracesTable rows={rows} teams={teamNames} /> : <p className="muted">Loading…</p>}
        {next && (
          <div className="form-actions load-more">
            <button type="button" className="secondary" disabled={loading} onClick={() => void load(next)}>
              {loading ? "Loading…" : "Load older"}
            </button>
          </div>
        )}
      </Card>
    </>
  );
}

function Row({ k, children }: { k: string; children: ReactNode }) {
  return (<><dt>{k}</dt><dd>{children}</dd></>);
}

export function TraceDetailView({ t, teamName }: { t: TraceDetail; teamName?: string | null }) {
  const d = t.detail ?? {};
  const pii = Object.entries(d.pii ?? {});
  return (
    <>
      <Card title="Summary">
        <dl className="kv">
          <Row k="Status"><Badge tone={statusTone(t.status)}>{t.status}</Badge> <span className="muted">HTTP {t.http_status ?? "—"}</span></Row>
          <Row k="Time">{when(t.ts)}</Row>
          <Row k="Team">{t.team_id ? <a href={`#/teams/${t.team_id}`}>{teamName ?? t.team_id}</a> : "—"}</Row>
          <Row k="Model">
            {t.requested_model ?? "—"} → {t.model ? <>{t.model} <span className="muted">({t.provider})</span></> : "—"}
            {t.fallback && <> <Badge tone="warn">fallback</Badge></>}
          </Row>
          {t.source && t.source !== "api" && (
            <Row k="Source">
              <SourceBadge t={t} />
              {d.eval_run && <> run <code>{d.eval_run}</code></>}
              {t.shadow_of && <> of <a href={`#/traces/${t.shadow_of}`}><code>{t.shadow_of}</code></a></>}
            </Row>
          )}
          {d.prompt && <Row k="Prompt"><code>{d.prompt.name}@v{d.prompt.version}</code>{d.prompt.label && <span className="muted"> (label {d.prompt.label})</span>}</Row>}
          {d.shadowed && <Row k="Shadowed"><a href={`#/traces?shadow_of=${t.trace_id}`}>view shadow call</a></Row>}
          {t.source === "shadow" && d.primary && (
            <Row k="vs primary">
              {d.primary.model} · provider {ms(d.primary.provider_ms)} vs {ms(t.provider_ms)} · cost {inr(d.primary.cost_inr ?? 0)} vs {inr(t.cost_inr)}
              {d.similarity != null && <> · similarity {d.similarity.toFixed(3)}</>}
              {d.exact_match && <> <Badge tone="ok">exact match</Badge></>}
              {d.json_match != null && <> <Badge tone={d.json_match ? "ok" : "bad"}>{d.json_match ? "same JSON" : "different JSON"}</Badge></>}
            </Row>
          )}
          <Row k="Routing">{t.policy ?? "—"}{t.route && <> · route <code>{t.route}</code></>}{t.stream && " · streamed (SSE)"}</Row>
          <Row k="Cache">
            {t.cache_hit
              ? <><Badge tone="ok">{t.cache_type} hit</Badge>{d.cache_similarity != null && <> similarity {d.cache_similarity.toFixed(3)}</>}</>
              : <span className="muted">{d.cache ?? "—"}{d.cache_stored ? " · stored" : ""}</span>}
          </Row>
          <Row k="Latency">{ms(t.latency_ms)} <span className="muted">= provider {ms(t.provider_ms)} + gateway {ms(t.overhead_ms)}</span></Row>
          <Row k="Tokens">{num(t.prompt_tokens)} in · {num(t.completion_tokens)} out</Row>
          <Row k="Cost">{inr(t.cost_inr)}{t.cost_saved_inr > 0 && <span className="muted"> · saved {inr(t.cost_saved_inr)}</span>}</Row>
          {pii.length > 0 && <Row k="PII redacted">{pii.map(([k, n]) => `${k} × ${n}`).join(", ")}</Row>}
          {d.blocked_topic && <Row k="Blocked topic"><code>{d.blocked_topic}</code></Row>}
          {d.schema && <Row k="Output schema"><Badge tone={d.schema === "failed" ? "bad" : d.schema === "repaired" ? "warn" : "ok"}>{d.schema}</Badge></Row>}
        </dl>
        {d.schema_errors && d.schema_errors.length > 0 && (
          <ul className="errors">{d.schema_errors.map((e, i) => <li key={i}><code>{e}</code></li>)}</ul>
        )}
      </Card>
      {d.attempts && d.attempts.length > 0 && (
        <Card title={`Failed attempts (${d.attempts.length})`}>
          <div className="table-wrap">
            <table>
              <thead><tr><th>#</th><th>Provider</th><th>Model</th><th>HTTP</th><th>Error</th></tr></thead>
              <tbody>
                {d.attempts.map((a, i) => (
                  <tr key={i}><td>{i + 1}</td><td>{a.provider}</td><td>{a.model}</td><td>{a.status ?? "—"}</td><td><code>{a.error ?? ""}</code></td></tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
      <Card title="Content (PII-redacted previews)">
        <h3 className="sub">Last user message</h3>
        <pre className="preview">{d.input_preview || "—"}</pre>
        <h3 className="sub">Response</h3>
        <pre className="preview">{d.output_preview || "—"}</pre>
      </Card>
    </>
  );
}

export function TraceView({ id }: { id: string }) {
  const t = useAsync<TraceDetail>(() => api.trace(id), [id]);
  const teams = useAsync<Team[]>(api.teams);
  const teamName = teams.data?.find((x) => x.id === t.data?.team_id)?.name ?? null;
  return (
    <>
      <div className="page-head">
        <h1><a href="#/traces">Traces</a> / <code>{id}</code></h1>
      </div>
      <ErrorBanner error={t.error} />
      {t.data && <TraceDetailView t={t.data} teamName={teamName} />}
    </>
  );
}
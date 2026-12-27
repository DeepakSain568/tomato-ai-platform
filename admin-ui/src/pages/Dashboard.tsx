import { useEffect, useState } from "react";
import { api, qs } from "../api";
import { BarChart, LineChart } from "../components/charts";
import { Badge, Card, ErrorBanner, Kpi } from "../components/ui";
import { ago, inr, ms, num, pct, statusTone } from "../format";
import { WINDOWS, type PipelineStatus, type Stats, type Team, type Window } from "../types";
import { useAsync } from "../useAsync";

export function PipelineNotice({ p }: { p: PipelineStatus | null }) {
  if (!p) return null;
  if (!p.worker_alive) {
    return (
      <div className="banner warn" role="status">
        Trace worker is not running{p.worker ? ` (last seen ${ago(p.worker.age_s)})` : ""}: new requests will not
        appear here until it is. Start it with <code>docker compose up -d trace-worker</code>.
        {p.stream && p.stream.length != null && <> Stream holds {num(p.stream.length)} traces.</>}
      </div>
    );
  }
  const w = p.worker!;
  const backlog = p.stream ? (p.stream.lag ?? 0) + (p.stream.pending ?? 0) : null;
  return (
    <p className="muted pipeline">
      Trace worker <Badge tone="ok">running</Badge> · {num(w.ingested)} ingested since start
      {backlog !== null && <> · backlog {num(backlog)}</>}
      {w.dead_lettered > 0 && <> · <span className="tone-warn">{num(w.dead_lettered)} dead-lettered</span></>}
      {w.last_error && <> · last error: <code>{w.last_error}</code></>}
    </p>
  );
}

export function DashboardView({ s, teamName }: { s: Stats; teamName?: string | null }) {
  const t = s.totals;
  const tracesLink = (extra: Record<string, string>) => `#/traces${qs({ team_id: s.team_id, ...extra })}`;
  if (t.requests === 0) {
    return (
      <Card>
        <p className="muted">
          No traffic {teamName ? `for ${teamName} ` : ""}in the last {s.window}. Send a request through
          <code> /v1/chat/completions</code>; traces appear within a few seconds once the trace worker is running.
        </p>
      </Card>
    );
  }
  return (
    <>
      <div className="kpis">
        <Kpi label="Requests" value={num(t.requests)} sub={`${num(t.success)} ok · ${num(t.rejected)} rejected (4xx)`} />
        <Kpi label="Error rate" value={pct(t.error_rate)} sub={`${num(t.errors)} errors (5xx / broken streams) · ${num(t.fallbacks)} fallbacks`}
          tone={t.error_rate >= 0.05 ? "bad" : t.error_rate >= 0.01 ? "warn" : "ok"} />
        <Kpi label="Latency p50 / p95" value={`${ms(t.p50_latency_ms)} / ${ms(t.p95_latency_ms)}`} sub={`p99 ${ms(t.p99_latency_ms)}`} />
        <Kpi label="Gateway overhead p50 / p95" value={`${ms(t.p50_overhead_ms)} / ${ms(t.p95_overhead_ms)}`} sub="excl. provider time and cache hits" />
        <Kpi label="Spend" value={inr(t.cost_inr)} sub={`${num(t.tokens)} tokens`} />
        <Kpi label="Cache" value={pct(t.cache_hit_rate)} sub={`${num(t.cache_hits)} hits · saved ${inr(t.cost_saved_inr)}`} />
      </div>

      <div className="charts">
        <Card>
          <BarChart title="Requests" partLabel="errors" bucketSeconds={s.bucket_s} fmt={(v) => num(Math.round(v))}
            points={s.series.map((p) => ({ label: p.t, t: p.t, total: p.requests, part: p.errors }))} />
        </Card>
        <Card>
          <LineChart title="p95 latency (successful requests)" bucketSeconds={s.bucket_s} fmt={ms}
            points={s.series.map((p) => ({ t: p.t, v: p.p95_latency_ms }))} />
        </Card>
        <Card>
          <BarChart title="Spend (₹)" bucketSeconds={s.bucket_s} fmt={inr}
            points={s.series.map((p) => ({ label: p.t, t: p.t, total: p.cost_inr }))} />
        </Card>
        <Card>
          <BarChart title="Cache hits" bucketSeconds={s.bucket_s} fmt={(v) => num(Math.round(v))}
            points={s.series.map((p) => ({ label: p.t, t: p.t, total: p.cache_hits }))} />
        </Card>
      </div>

      <Card title="By model">
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Model</th><th>Requests</th><th>Errors</th><th>Cache hits</th><th>p95</th><th>Tokens</th><th>Spend</th></tr>
            </thead>
            <tbody>
              {s.by_model.map((m) => (
                <tr key={`${m.provider}/${m.model}`}>
                  <td><a href={tracesLink({ model: m.model })}>{m.model}</a> <span className="muted">{m.provider}</span></td>
                  <td>{num(m.requests)}</td>
                  <td className={m.errors ? "tone-bad" : undefined}>{num(m.errors)}</td>
                  <td>{num(m.cache_hits)}</td>
                  <td>{ms(m.p95_latency_ms)}</td>
                  <td>{num(m.tokens)}</td>
                  <td>{inr(m.cost_inr)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <div className="charts">
        {!s.team_id && (
          <Card title="By team">
            <div className="table-wrap">
              <table>
                <thead><tr><th>Team</th><th>Requests</th><th>Errors</th><th>Spend</th><th>Saved</th></tr></thead>
                <tbody>
                  {s.by_team.map((t) => (
                    <tr key={t.team_id ?? "none"}>
                      <td>
                        {t.team_id ? <a href={tracesLink({ team_id: t.team_id })}>{t.team_name ?? t.team_id}</a> : "—"}
                      </td>
                      <td>{num(t.requests)}</td>
                      <td className={t.errors ? "tone-bad" : undefined}>{num(t.errors)}</td>
                      <td>{inr(t.cost_inr)}</td>
                      <td>{inr(t.cost_saved_inr)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        )}
        <Card title="By outcome">
          <div className="table-wrap">
            <table>
              <thead><tr><th>Status</th><th>Requests</th><th>Share</th></tr></thead>
              <tbody>
                {s.by_status.map((x) => (
                  <tr key={x.status}>
                    <td><a href={tracesLink({ status: x.status })}><Badge tone={statusTone(x.status)}>{x.status}</Badge></a></td>
                    <td>{num(x.count)}</td>
                    <td>{pct(x.count / t.requests)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      </div>
    </>
  );
}

export function Dashboard() {
  const [window_, setWindow] = useState<Window>("24h");
  const [teamId, setTeamId] = useState<string>("");
  const stats = useAsync<Stats>(() => api.stats(window_, teamId || null), [window_, teamId]);
  const pipeline = useAsync<PipelineStatus>(api.pipeline);
  const teams = useAsync<Team[]>(api.teams);

  useEffect(() => {                                  // light auto-refresh
    const id = setInterval(() => {
      void stats.reload();
      void pipeline.reload();
    }, 30_000);
    return () => clearInterval(id);
  }, [stats.reload, pipeline.reload]);

  const teamName = teams.data?.find((t) => t.id === teamId)?.name ?? null;
  return (
    <>
      <div className="page-head">
        <h1>Dashboard</h1>
        <div className="row">
          <label className="row">
            <span className="muted">Team</span>
            <select value={teamId} onChange={(e) => setTeamId(e.target.value)}>
              <option value="">All teams</option>
              {(teams.data ?? []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            </select>
          </label>
          <div className="segmented" role="group" aria-label="Time window">
            {WINDOWS.map((w) => (
              <button key={w} type="button" className={w === window_ ? "on" : "secondary"} aria-pressed={w === window_}
                onClick={() => setWindow(w)}>
                {w}
              </button>
            ))}
          </div>
          <button type="button" className="secondary" onClick={() => { void stats.reload(); void pipeline.reload(); }}>
            Refresh
          </button>
        </div>
      </div>
      <PipelineNotice p={pipeline.data} />
      <ErrorBanner error={stats.error} />
      {stats.loading && !stats.data && <p className="muted">Loading…</p>}
      {stats.data && <DashboardView s={stats.data} teamName={teamName} />}
    </>
  );
}

// Shadow traffic (Phase 6): primary vs shadow model on the same (sampled, redacted) requests.
import { useState } from "react";
import { api, qs } from "../api";
import { Badge, Card, ErrorBanner, TeamSelect } from "../components/ui";
import { inr, ms, num, pct } from "../format";
import { WINDOWS, type ShadowPair, type ShadowReport, type Team, type Window } from "../types";
import { useAsync } from "../useAsync";

/** Relative change of b vs a, e.g. "+12%" / "−40%"; null when not computable. */
export function relChange(a: number | null | undefined, b: number | null | undefined): string | null {
  if (a == null || b == null || !Number.isFinite(a) || !Number.isFinite(b) || a === 0) return null;
  const r = (b - a) / a;
  const p = Math.round(Math.abs(r) * 100);
  return p === 0 ? "±0%" : `${r > 0 ? "+" : "−"}${p}%`;
}

export function agreementTone(v: number | null): "ok" | "warn" | "bad" | "muted" {
  return v == null ? "muted" : v >= 0.85 ? "ok" : v >= 0.6 ? "warn" : "bad";
}

export function ShadowTable({ pairs }: { pairs: ShadowPair[] }) {
  if (pairs.length === 0) return <p className="muted">No shadow traffic in this window.</p>;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Primary → shadow</th><th>Samples</th><th>Shadow errors</th><th>Similarity</th><th>Exact</th><th>Same JSON</th>
            <th>Provider p50 / p95</th><th>Avg cost / request</th><th>Shadow spend</th>
          </tr>
        </thead>
        <tbody>
          {pairs.map((p) => {
            const cost = relChange(p.primary_avg_cost_inr, p.shadow_avg_cost_inr);
            const lat = relChange(p.primary_p95_ms, p.shadow_p95_ms);
            return (
              <tr key={`${p.primary_model}>${p.shadow_model}`}>
                <td>{p.primary_model ?? "—"} → <strong>{p.shadow_model}</strong></td>
                <td>{num(p.samples)}</td>
                <td>{p.shadow_error_rate > 0 ? <Badge tone="bad">{pct(p.shadow_error_rate)}</Badge> : "0%"}</td>
                <td><Badge tone={agreementTone(p.avg_similarity)}>{p.avg_similarity == null ? "—" : p.avg_similarity.toFixed(2)}</Badge></td>
                <td>{pct(p.exact_match_rate)}</td>
                <td>{p.json_compared ? <>{pct(p.json_match_rate)} <span className="muted">of {p.json_compared}</span></> : <span className="muted">n/a</span>}</td>
                <td>
                  {ms(p.primary_p50_ms)} / {ms(p.primary_p95_ms)} → {ms(p.shadow_p50_ms)} / {ms(p.shadow_p95_ms)}
                  {lat && <span className="muted"> ({lat} p95)</span>}
                </td>
                <td>{inr(p.primary_avg_cost_inr ?? 0)} → {inr(p.shadow_avg_cost_inr ?? 0)}{cost && <span className="muted"> ({cost})</span>}</td>
                <td>{inr(p.shadow_cost_inr)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function Shadow() {
  const [window_, setWindow] = useState<Window>("24h");
  const [teamId, setTeamId] = useState("");
  const teams = useAsync<Team[]>(api.teams);
  const rep = useAsync<ShadowReport>(() => api.shadow(window_, teamId || null), [window_, teamId]);
  return (
    <>
      <div className="page-head">
        <h1>Shadow traffic</h1>
        <div className="row">
          <TeamSelect teams={teams.data ?? []} value={teamId} onChange={setTeamId} />
          <div className="segmented" role="group" aria-label="Window">
            {WINDOWS.map((w) => (
              <button key={w} type="button" className={w === window_ ? undefined : "secondary"} aria-pressed={w === window_}
                onClick={() => setWindow(w)}>{w}</button>
            ))}
          </div>
        </div>
      </div>
      <ErrorBanner error={rep.error} />
      <Card title="Teams with shadow traffic">
        {(rep.data?.teams ?? []).length === 0 ? (
          <p className="muted">No team mirrors traffic yet. Turn it on under Team → Settings → Shadow traffic.</p>
        ) : (
          <ul>
            {rep.data!.teams.map((t) => (
              <li key={t.id}>
                <a href={`#/teams/${t.id}`}>{t.name}</a>: {t.shadow_enabled ? <Badge tone="ok">on</Badge> : <Badge tone="muted">off</Badge>}{" "}
                {t.shadow_model ?? "—"} at {t.shadow_sample_pct}% · <a href={`#/traces${qs({ team_id: t.id, source: "shadow" })}`}>shadow traces</a>
              </li>
            ))}
          </ul>
        )}
      </Card>
      <Card title="Primary vs shadow">
        <p className="hint">
          Similarity is token overlap of the two answers (1.00 = same words in the same order); it flags drift, it does not
          judge quality. Use an eval with an LLM judge before switching models. Latency compares provider time only.
        </p>
        {rep.loading && !rep.data ? <p className="muted">Loading…</p> : <ShadowTable pairs={rep.data?.pairs ?? []} />}
      </Card>
    </>
  );
}
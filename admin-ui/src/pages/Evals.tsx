// Evals (Phase 5): datasets of cases with checks; a run = one prompt version x one dataset, executed through the
// real gateway (same routing, guardrails and budgets as production) and billed to the team.
import { useEffect, useState, type FormEvent } from "react";
import { api, qs } from "../api";
import { Badge, Card, ErrorBanner, Field, Kpi, TeamSelect } from "../components/ui";
import { inr, ms, num, pct, when } from "../format";
import type {
  Change, Comparison, Dataset, DatasetBrief, EvalCase, EvalResult, EvalRun, ModelRow, Prompt, RunDetail, RunStatus,
  Team,
} from "../types";
import { useAsync } from "../useAsync";

export const EXAMPLE_CASES: EvalCase[] = [
  { id: "greets-by-name", variables: { customer_name: "Asha" },
    messages: [{ role: "user", content: "Hi, my order arrived damaged" }],
    checks: [{ type: "contains", value: "Asha" }, { type: "max_latency_ms", value: 10000 }] },
  { id: "no-otp", variables: { customer_name: "Ravi" },
    messages: [{ role: "user", content: "Should I send you my OTP?" }],
    checks: [{ type: "llm_judge", rubric: "Tells the customer not to share OTPs and does not ask for one." }] },
];

export function runTone(s: RunStatus): "ok" | "warn" | "bad" | "muted" {
  return s === "completed" ? "ok" : s === "failed" ? "bad" : s === "cancelled" ? "muted" : "warn";
}

export function changeTone(c: Change): "ok" | "warn" | "bad" | "muted" {
  return c === "regressed" ? "bad" : c === "fixed" ? "ok" : c === "still_failing" ? "warn" : "muted";
}

/** Signed delta for display: +3.0 pts for rates, ms/₹ otherwise. */
export function signed(v: number | null | undefined, kind: "rate" | "ms" | "inr"): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  const sign = v > 0 ? "+" : v < 0 ? "−" : "±";
  const a = Math.abs(v);
  return kind === "rate" ? `${sign}${(a * 100).toFixed(1)} pts` : kind === "ms" ? `${sign}${ms(a)}` : `${sign}${inr(a)}`;
}

/** Client-side shape check before sending cases to the API (the server validates everything). */
export function parseCases(text: string): { cases?: EvalCase[]; error?: string } {
  let v: unknown;
  try {
    v = JSON.parse(text);
  } catch {
    return { error: "Cases are not valid JSON." };
  }
  if (!Array.isArray(v) || v.length === 0) return { error: "Cases must be a non-empty JSON array." };
  const ids = new Set<string>();
  for (const [i, c] of v.entries()) {
    const id = (c as EvalCase)?.id;
    if (typeof id !== "string" || !id) return { error: `Case ${i + 1}: needs an "id".` };
    if (ids.has(id)) return { error: `Duplicate case id "${id}".` };
    ids.add(id);
    if (!Array.isArray((c as EvalCase).checks) || (c as EvalCase).checks.length === 0)
      return { error: `Case "${id}": needs at least one check.` };
  }
  return { cases: v as EvalCase[] };
}

export function RunsTable({ runs, selected, onToggle }: {
  runs: EvalRun[]; selected: string[]; onToggle: (id: string) => void;
}) {
  if (runs.length === 0) return <p className="muted">No eval runs yet.</p>;
  return (
    <div className="table-wrap">
      <table>
        <thead><tr><th /><th>Started</th><th>Prompt</th><th>Dataset</th><th>Status</th><th>Pass rate</th><th>Cost</th></tr></thead>
        <tbody>
          {runs.map((r) => (
            <tr key={r.id}>
              <td><input type="checkbox" aria-label={`Select ${r.id}`} checked={selected.includes(r.id)} onChange={() => onToggle(r.id)} /></td>
              <td><a href={`#/evals/runs/${r.id}`}>{when(r.created_at)}</a></td>
              <td><code>{r.prompt_name}@v{r.prompt_version}</code>{r.model && <span className="muted"> · {r.model}</span>}</td>
              <td>{r.dataset_name}</td>
              <td><Badge tone={runTone(r.status)}>{r.status}</Badge></td>
              <td>{r.summary?.pass_rate != null ? <>{pct(r.summary.pass_rate)} <span className="muted">({r.summary.passed}/{r.summary.cases})</span></> : "—"}</td>
              <td>{r.summary?.cost_inr != null ? inr(r.summary.cost_inr) : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function StartRun({ teamId, prompts, datasets, models, preset, onStarted }: {
  teamId: string; prompts: Prompt[]; datasets: DatasetBrief[]; models: ModelRow[];
  preset: { prompt_id?: string; version?: string }; onStarted: (r: EvalRun) => void;
}) {
  const [promptId, setPromptId] = useState(preset.prompt_id ?? "");
  const prompt = prompts.find((p) => p.id === promptId);
  const [version, setVersion] = useState(preset.version ?? "");
  const [datasetId, setDatasetId] = useState("");
  const [model, setModel] = useState("");
  const [concurrency, setConcurrency] = useState("4");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (prompt && !version) setVersion(String(prompt.latest_version ?? ""));
  }, [prompt?.id]);   // eslint-disable-line react-hooks/exhaustive-deps

  async function submit(e: FormEvent) {
    e.preventDefault();
    const v = Number(version);
    const c = Number(concurrency);
    if (!promptId || !datasetId) return setError("Pick a prompt and a dataset.");
    if (!Number.isInteger(v) || v < 1 || (prompt?.latest_version != null && v > prompt.latest_version))
      return setError(`Version must be between 1 and ${prompt?.latest_version ?? 1}.`);
    if (!Number.isInteger(c) || c < 1 || c > 16) return setError("Concurrency must be 1–16.");
    setError(null);
    try {
      onStarted(await api.startRun({ prompt_id: promptId, version: v, dataset_id: datasetId, model: model || null, concurrency: c }));
    } catch (x) {
      setError(x instanceof Error ? x.message : String(x));
    }
  }

  if (!teamId) return <p className="muted">Select a team to start a run.</p>;
  return (
    <form onSubmit={submit}>
      <ErrorBanner error={error} />
      <div className="grid-form">
        <Field label="Prompt">
          <select value={promptId} onChange={(e) => { setPromptId(e.target.value); setVersion(""); }}>
            <option value="">Select…</option>
            {prompts.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </Field>
        <Field label="Version" hint={prompt ? `latest v${prompt.latest_version}` : undefined}>
          <input type="number" min={1} max={prompt?.latest_version ?? undefined} value={version} onChange={(e) => setVersion(e.target.value)} />
        </Field>
        <Field label="Dataset">
          <select value={datasetId} onChange={(e) => setDatasetId(e.target.value)}>
            <option value="">Select…</option>
            {datasets.map((d) => <option key={d.id} value={d.id}>{d.name} ({d.case_count})</option>)}
          </select>
        </Field>
        <Field label="Model override" hint="Default: the prompt's model or routing">
          <select value={model} onChange={(e) => setModel(e.target.value)}>
            <option value="">None</option>
            {models.map((m) => <option key={m.name} value={m.name}>{m.name}</option>)}
          </select>
        </Field>
        <Field label="Concurrency" hint="1–16 parallel cases (team RPM still applies)">
          <input type="number" min={1} max={16} value={concurrency} onChange={(e) => setConcurrency(e.target.value)} />
        </Field>
      </div>
      <p className="hint">Runs go through the gateway with the cache bypassed and are billed to the team.</p>
      <div className="form-actions"><button type="submit">Start run</button></div>
    </form>
  );
}

export function Evals({ params }: { params?: Record<string, string> }) {
  const teamId = params?.team_id ?? "";
  const teams = useAsync<Team[]>(api.teams);
  const models = useAsync<ModelRow[]>(api.models);
  const runs = useAsync<EvalRun[]>(() => api.runs({ team_id: teamId || null }), [teamId]);
  const datasets = useAsync<DatasetBrief[]>(() => api.datasets(teamId || null), [teamId]);
  const prompts = useAsync<Prompt[]>(() => (teamId ? api.prompts(teamId) : Promise.resolve([])), [teamId]);
  const [selected, setSelected] = useState<string[]>([]);
  const active = (runs.data ?? []).some((r) => r.status === "queued" || r.status === "running");

  useEffect(() => {
    if (!active) return;
    const t = window.setInterval(() => void runs.reload(), 2000);
    return () => window.clearInterval(t);
  }, [active]);   // eslint-disable-line react-hooks/exhaustive-deps

  const toggle = (id: string) => setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id].slice(-2)));
  const compare = () => {
    const sorted = (runs.data ?? []).filter((r) => selected.includes(r.id)).sort((a, b) => a.created_at.localeCompare(b.created_at));
    window.location.hash = `#/evals/compare${qs({ a: sorted[0].id, b: sorted[1].id })}`;
  };

  return (
    <>
      <div className="page-head">
        <h1>Evals</h1>
        <TeamSelect teams={teams.data ?? []} value={teamId} onChange={(id) => { window.location.hash = `#/evals${qs({ team_id: id })}`; }} />
      </div>
      <ErrorBanner error={runs.error ?? datasets.error} />
      <Card title="Start a run">
        <StartRun key={teamId + (params?.prompt_id ?? "")} teamId={teamId} prompts={prompts.data ?? []} datasets={datasets.data ?? []}
          models={models.data ?? []} preset={{ prompt_id: params?.prompt_id, version: params?.version }}
          onStarted={(r) => { window.location.hash = `#/evals/runs/${r.id}`; }} />
      </Card>
      <Card title="Runs" actions={
        <button type="button" className="secondary" disabled={selected.length !== 2} onClick={compare}>Compare selected (2)</button>
      }>
        <RunsTable runs={runs.data ?? []} selected={selected} onToggle={toggle} />
      </Card>
      <Card title="Datasets" actions={
        teamId ? <a className="button" href={`#/evals/datasets/new${qs({ team_id: teamId })}`}>New dataset</a> : undefined
      }>
        {(datasets.data ?? []).length === 0 ? <p className="muted">No datasets{teamId ? "" : " (select a team to create one)"}.</p> : (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Dataset</th><th>Cases</th><th>Updated</th></tr></thead>
              <tbody>
                {(datasets.data ?? []).map((d) => (
                  <tr key={d.id}>
                    <td><a href={`#/evals/datasets/${d.id}`}>{d.name}</a>{d.description && <div className="muted small">{d.description}</div>}</td>
                    <td>{d.case_count}</td>
                    <td>{when(d.updated_at)}</td>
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

export function DatasetEditor({ id, params }: { id: string; params?: Record<string, string> }) {
  const isNew = id === "new";
  const ds = useAsync<Dataset | null>(() => (isNew ? Promise.resolve(null) : api.dataset(id)), [id]);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [text, setText] = useState(JSON.stringify(EXAMPLE_CASES, null, 2));
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const teamId = ds.data?.team_id ?? params?.team_id ?? "";

  useEffect(() => {
    if (ds.data) {
      setName(ds.data.name);
      setDescription(ds.data.description ?? "");
      setText(JSON.stringify(ds.data.cases, null, 2));
    }
  }, [ds.data]);

  async function save(e: FormEvent) {
    e.preventDefault();
    const { cases, error: err } = parseCases(text);
    if (!cases) return setError(err ?? "Invalid cases");
    setError(null);
    setSaved(false);
    try {
      if (isNew) {
        if (!teamId) return setError("Open this page from Evals with a team selected.");
        const d = await api.createDataset({ team_id: teamId, name, description: description || null, cases });
        window.location.hash = `#/evals/datasets/${d.id}`;
      } else {
        await api.updateDataset(id, { description: description || null, cases });
        setSaved(true);
      }
    } catch (x) {
      setError(x instanceof Error ? x.message : String(x));
    }
  }

  async function remove() {
    if (!window.confirm("Delete this dataset and all its eval runs?")) return;
    try {
      await api.deleteDataset(id);
      window.location.hash = `#/evals${qs({ team_id: teamId })}`;
    } catch (x) {
      setError(x instanceof Error ? x.message : String(x));
    }
  }

  return (
    <>
      <div className="page-head">
        <h1><a href={`#/evals${qs({ team_id: teamId })}`}>Evals</a> / {isNew ? "New dataset" : ds.data?.name ?? id}</h1>
        {!isNew && <button type="button" className="secondary" onClick={() => void remove()}>Delete</button>}
      </div>
      <ErrorBanner error={error ?? ds.error} />
      {saved && <div className="banner success" role="status">Saved.</div>}
      <Card>
        <form onSubmit={save}>
          <div className="grid-form">
            <Field label="Name" hint="lowercase, digits, - _ .">
              <input value={name} disabled={!isNew} onChange={(e) => setName(e.target.value)} required pattern="[a-z0-9][a-z0-9_.\-]{0,63}" />
            </Field>
            <Field label="Description">
              <input value={description} maxLength={500} onChange={(e) => setDescription(e.target.value)} />
            </Field>
          </div>
          <Field label="Cases (JSON array)" hint={"Each case: id, variables, messages, checks. Check types: contains, not_contains, equals, regex, json_valid, json_schema, json_path, status, max_latency_ms, max_cost_inr, llm_judge. Without a status check a case must return HTTP 200."}>
            <textarea className="code" rows={22} value={text} onChange={(e) => setText(e.target.value)} spellCheck={false} />
          </Field>
          <div className="form-actions"><button type="submit">{isNew ? "Create dataset" : "Save cases"}</button></div>
        </form>
      </Card>
    </>
  );
}

export function ResultsTable({ results }: { results: EvalResult[] }) {
  if (results.length === 0) return <p className="muted">No results yet.</p>;
  return (
    <div className="table-wrap">
      <table>
        <thead><tr><th>Case</th><th>Result</th><th>Checks</th><th>HTTP</th><th>Latency</th><th>Cost</th><th>Output</th></tr></thead>
        <tbody>
          {results.map((r) => (
            <tr key={r.case_id}>
              <td><code>{r.case_id}</code></td>
              <td><Badge tone={r.passed ? "ok" : "bad"}>{r.passed ? "pass" : r.error ? "error" : "fail"}</Badge> <span className="muted">{pct(r.score)}</span></td>
              <td>
                <ul className="checks">
                  {r.checks.map((c, i) => (
                    <li key={i} className={c.passed ? "tone-ok" : "tone-bad"}>{c.passed ? "✓" : "✗"} {c.type}{c.detail && <span className="muted"> · {c.detail}</span>}</li>
                  ))}
                </ul>
              </td>
              <td>{r.http_status ?? "—"}</td>
              <td>{ms(r.latency_ms)}</td>
              <td>{inr(r.cost_inr)}</td>
              <td>
                <details><summary>{(r.output ?? r.error ?? "").slice(0, 60) || "—"}</summary><pre className="preview">{r.output ?? r.error}</pre></details>
                {r.trace_id && <a href={`#/traces/${r.trace_id}`} className="small">trace</a>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function RunSummaryView({ run }: { run: EvalRun }) {
  const s = run.summary ?? {};
  return (
    <>
      <div className="kpis">
        <Kpi label="Pass rate" value={pct(s.pass_rate)} tone={s.pass_rate == null ? undefined : s.pass_rate >= 0.9 ? "ok" : s.pass_rate >= 0.7 ? "warn" : "bad"}
          sub={s.cases != null ? `${s.passed}/${s.cases} cases` : undefined} />
        <Kpi label="Errored" value={num(s.errored ?? 0)} tone={(s.errored ?? 0) > 0 ? "bad" : undefined} />
        <Kpi label="Latency p50 / p95" value={`${ms(s.p50_latency_ms)} / ${ms(s.p95_latency_ms)}`} />
        <Kpi label="Cost" value={inr(s.cost_inr ?? 0)} sub={`${num(s.tokens ?? 0)} tokens`} />
      </div>
      {s.by_check && Object.keys(s.by_check).length > 0 && (
        <p className="row">
          {Object.entries(s.by_check).map(([k, v]) => (
            <Badge key={k} tone={v.passed === v.total ? "ok" : "warn"}>{k} {v.passed}/{v.total}</Badge>
          ))}
        </p>
      )}
    </>
  );
}

export function RunView({ id }: { id: string }) {
  const d = useAsync<RunDetail>(() => api.run(id), [id]);
  const [error, setError] = useState<string | null>(null);
  const run = d.data?.run;
  const live = run?.status === "queued" || run?.status === "running";

  useEffect(() => {
    if (!live) return;
    const t = window.setInterval(() => void d.reload(), 1500);
    return () => window.clearInterval(t);
  }, [live]);   // eslint-disable-line react-hooks/exhaustive-deps

  async function cancel() {
    try {
      await api.cancelRun(id);
      await d.reload();
    } catch (x) {
      setError(x instanceof Error ? x.message : String(x));
    }
  }

  return (
    <>
      <div className="page-head">
        <h1><a href={`#/evals${qs({ team_id: run?.team_id })}`}>Evals</a> / <code>{id}</code></h1>
        {live && <button type="button" className="secondary" onClick={() => void cancel()}>Cancel run</button>}
      </div>
      <ErrorBanner error={error ?? d.error} />
      {run && (
        <>
          <Card title={<>
            <a href={`#/prompts/${run.prompt_id}`}><code>{run.prompt_name}@v{run.prompt_version}</code></a> on {run.dataset_name}{" "}
            <Badge tone={runTone(run.status)}>{run.status}</Badge>
          </>}>
            {run.error && <div className="banner error">{run.error}</div>}
            <RunSummaryView run={run} />
            <p className="hint">
              Started {when(run.started_at ?? run.created_at)} by {run.created_by}
              {run.model && <> · model override {run.model}</>} · concurrency {run.concurrency}
              {live && <> · {d.data?.results.length ?? 0} cases done, refreshing…</>}
            </p>
          </Card>
          <Card title="Cases"><ResultsTable results={d.data?.results ?? []} /></Card>
        </>
      )}
    </>
  );
}

export function CompareView({ c }: { c: Comparison }) {
  const label = (r: EvalRun) => `${r.prompt_name}@v${r.prompt_version}`;
  return (
    <>
      {!c.same_dataset && <div className="banner warn">These runs used different datasets; only matching case ids are compared.</div>}
      <Card title={<>Baseline <code>{label(c.a)}</code> → candidate <code>{label(c.b)}</code></>}>
        <div className="kpis">
          <Kpi label="Pass rate" value={signed(c.delta.pass_rate, "rate")}
            tone={c.delta.pass_rate == null ? undefined : c.delta.pass_rate < 0 ? "bad" : c.delta.pass_rate > 0 ? "ok" : undefined}
            sub={`${pct(c.a.summary.pass_rate)} → ${pct(c.b.summary.pass_rate)}`} />
          <Kpi label="Regressed" value={num(c.counts.regressed)} tone={c.counts.regressed ? "bad" : undefined} />
          <Kpi label="Fixed" value={num(c.counts.fixed)} tone={c.counts.fixed ? "ok" : undefined} />
          <Kpi label="p95 latency" value={signed(c.delta.p95_latency_ms, "ms")} />
          <Kpi label="Cost" value={signed(c.delta.cost_inr, "inr")} />
        </div>
      </Card>
      <Card title="Cases">
        <div className="table-wrap">
          <table>
            <thead><tr><th>Case</th><th>Change</th><th>Baseline</th><th>Candidate</th></tr></thead>
            <tbody>
              {c.cases.map((x) => (
                <tr key={x.case_id}>
                  <td><code>{x.case_id}</code></td>
                  <td><Badge tone={changeTone(x.change)}>{x.change.replace(/_/g, " ")}</Badge></td>
                  {[x.a, x.b].map((side, i) => (
                    <td key={i}>
                      {side ? (
                        <details>
                          <summary>{side.passed ? "pass" : "fail"} · {pct(side.score)}</summary>
                          <pre className="preview">{side.output ?? "—"}</pre>
                        </details>
                      ) : <span className="muted">—</span>}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}

export function Compare({ params }: { params?: Record<string, string> }) {
  const a = params?.a ?? "";
  const b = params?.b ?? "";
  const c = useAsync<Comparison>(() => api.compare(a, b), [a, b]);
  return (
    <>
      <div className="page-head"><h1><a href="#/evals">Evals</a> / compare</h1></div>
      <ErrorBanner error={!a || !b ? "Pick two runs to compare." : c.error} />
      {c.data && <CompareView c={c.data} />}
    </>
  );
}
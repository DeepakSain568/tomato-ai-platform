// Prompt registry (Phase 5): versions are immutable, labels point at versions. Moving a label reaches every
// gateway within seconds. "production" needs a completed eval run of that version (or an explicit override).
import { useEffect, useState, type FormEvent } from "react";
import { ApiError, api, qs } from "../api";
import { Badge, Card, ErrorBanner, Field, TeamSelect } from "../components/ui";
import { pct, when } from "../format";
import type { ModelRow, Prompt, PromptMessage, PromptVersion, PromptVersionInput, Role, Team } from "../types";
import { useAsync } from "../useAsync";

const ROLES: Role[] = ["system", "user", "assistant"];
const VAR = /\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}/g;

/** Variable names used in a set of messages (same rule as the gateway). */
export function variablesOf(messages: PromptMessage[]): string[] {
  const out = new Set<string>();
  for (const m of messages) for (const x of m.content.matchAll(VAR)) out.add(x[1]);
  return [...out].sort();
}

/** Parses an optional JSON object field; "" means null. */
export function parseJsonObject(text: string, field: string): { value: Record<string, unknown> | null; error?: string } {
  if (!text.trim()) return { value: null };
  try {
    const v: unknown = JSON.parse(text);
    if (v === null || typeof v !== "object" || Array.isArray(v)) return { value: null, error: `${field} must be a JSON object` };
    return { value: v as Record<string, unknown> };
  } catch {
    return { value: null, error: `${field} is not valid JSON` };
  }
}

export function labelsByVersion(labels: Record<string, number>): Record<number, string[]> {
  const out: Record<number, string[]> = {};
  for (const [label, v] of Object.entries(labels).sort()) (out[v] ??= []).push(label);
  return out;
}

export interface VersionForm {
  messages: PromptMessage[];
  model: string;
  params: string;
  response_format: string;
  note: string;
}

export function formFrom(v?: PromptVersion | null): VersionForm {
  return {
    messages: v ? v.messages.map((m) => ({ ...m })) : [{ role: "system", content: "" }],
    model: v?.model ?? "",
    params: v && Object.keys(v.params).length ? JSON.stringify(v.params, null, 2) : "",
    response_format: v?.response_format ? JSON.stringify(v.response_format, null, 2) : "",
    note: "",
  };
}

/** Form -> API body, or an error message. */
export function versionInput(f: VersionForm): { input?: PromptVersionInput; error?: string } {
  const messages = f.messages.filter((m) => m.content.trim());
  if (messages.length === 0) return { error: "Add at least one message with content." };
  const params = parseJsonObject(f.params, "Params");
  if (params.error) return { error: params.error };
  const rf = parseJsonObject(f.response_format, "Response format");
  if (rf.error) return { error: rf.error };
  return {
    input: {
      messages, model: f.model || null, params: (params.value ?? {}) as PromptVersionInput["params"],
      response_format: rf.value, note: f.note.trim() || null,
    },
  };
}

export function LabelBadges({ labels }: { labels: string[] }) {
  return <>{labels.map((l) => <Badge key={l} tone={l === "production" ? "ok" : "muted"}>{l}</Badge>)}</>;
}

export function PromptsTable({ rows, teams }: { rows: Prompt[]; teams: Record<string, string> }) {
  if (rows.length === 0) return <p className="muted">No prompts yet.</p>;
  return (
    <div className="table-wrap">
      <table>
        <thead><tr><th>Prompt</th><th>Team</th><th>Labels</th><th>Versions</th><th>Updated</th></tr></thead>
        <tbody>
          {rows.map((p) => (
            <tr key={p.id}>
              <td><a href={`#/prompts/${p.id}`}><code>{p.name}</code></a>{p.description && <div className="muted small">{p.description}</div>}</td>
              <td>{teams[p.team_id] ?? p.team_id}</td>
              <td className="row">
                {Object.entries(p.labels).sort().map(([l, v]) => (
                  <Badge key={l} tone={l === "production" ? "ok" : "muted"}>{l} → v{v}</Badge>
                ))}
                {Object.keys(p.labels).length === 0 && <span className="muted">none</span>}
              </td>
              <td>{p.version_count}</td>
              <td>{when(p.updated_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function MessagesView({ messages }: { messages: PromptMessage[] }) {
  return (
    <div className="messages">
      {messages.map((m, i) => (
        <div key={i} className="message">
          <Badge tone="muted">{m.role}</Badge>
          <pre className="preview">{m.content}</pre>
        </div>
      ))}
    </div>
  );
}

function MessagesEditor({ messages, onChange }: { messages: PromptMessage[]; onChange: (m: PromptMessage[]) => void }) {
  const set = (i: number, patch: Partial<PromptMessage>) =>
    onChange(messages.map((m, j) => (j === i ? { ...m, ...patch } : m)));
  return (
    <div className="messages">
      {messages.map((m, i) => (
        <div key={i} className="message-edit">
          <div className="row">
            <select aria-label={`Message ${i + 1} role`} value={m.role} onChange={(e) => set(i, { role: e.target.value as Role })}>
              {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
            </select>
            <button type="button" className="link" disabled={messages.length === 1}
              onClick={() => onChange(messages.filter((_, j) => j !== i))}>remove</button>
          </div>
          <textarea aria-label={`Message ${i + 1} content`} rows={m.role === "system" ? 8 : 3} value={m.content}
            onChange={(e) => set(i, { content: e.target.value })} />
        </div>
      ))}
      <button type="button" className="secondary" onClick={() => onChange([...messages, { role: "user", content: "" }])}>
        Add message
      </button>
    </div>
  );
}

function VersionEditor({ initial, models, submitLabel, onSubmit }: {
  initial: VersionForm; models: ModelRow[]; submitLabel: string; onSubmit: (v: PromptVersionInput) => Promise<void>;
}) {
  const [f, setF] = useState<VersionForm>(initial);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const vars = variablesOf(f.messages);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const { input, error: err } = versionInput(f);
    if (!input) return setError(err ?? "Invalid version");
    setError(null);
    setBusy(true);
    try {
      await onSubmit(input);
    } catch (x) {
      setError(x instanceof Error ? x.message : String(x));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit}>
      <ErrorBanner error={error} />
      <p className="hint">
        Use <code>{"{{variable}}"}</code> placeholders; callers pass <code>prompt.variables</code>. Values are inserted
        literally (never re-rendered) and PII inside them is redacted by the gateway.
        {vars.length > 0 && <> Variables: {vars.map((v) => <code key={v}>{v} </code>)}</>}
      </p>
      <MessagesEditor messages={f.messages} onChange={(messages) => setF({ ...f, messages })} />
      <div className="grid-form">
        <Field label="Default model" hint="Callers can still send their own model">
          <select value={f.model} onChange={(e) => setF({ ...f, model: e.target.value })}>
            <option value="">Team routing policy</option>
            {models.map((m) => <option key={m.name} value={m.name}>{m.name}</option>)}
          </select>
        </Field>
        <Field label="Params (JSON)" hint='e.g. {"temperature": 0.2, "max_tokens": 400}'>
          <textarea rows={3} value={f.params} onChange={(e) => setF({ ...f, params: e.target.value })} />
        </Field>
        <Field label="Response format (JSON)" hint='{"type": "json_schema", "json_schema": {"name": "x", "schema": {...}}}'>
          <textarea rows={3} value={f.response_format} onChange={(e) => setF({ ...f, response_format: e.target.value })} />
        </Field>
        <Field label="Change note">
          <input value={f.note} maxLength={500} onChange={(e) => setF({ ...f, note: e.target.value })} />
        </Field>
      </div>
      <div className="form-actions">
        <button type="submit" disabled={busy}>{busy ? "Saving…" : submitLabel}</button>
      </div>
    </form>
  );
}

export function Prompts({ params }: { params?: Record<string, string> }) {
  const teamId = params?.team_id ?? "";
  const teams = useAsync<Team[]>(api.teams);
  const models = useAsync<ModelRow[]>(api.models);
  const prompts = useAsync<Prompt[]>(() => api.prompts(teamId || null), [teamId]);
  const [creating, setCreating] = useState(false);
  const [newTeam, setNewTeam] = useState(teamId);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const names = Object.fromEntries((teams.data ?? []).map((t) => [t.id, t.name]));

  return (
    <>
      <div className="page-head">
        <h1>Prompts</h1>
        <div className="row">
          <TeamSelect teams={teams.data ?? []} value={teamId}
            onChange={(id) => { window.location.hash = `#/prompts${qs({ team_id: id })}`; }} />
          <button type="button" onClick={() => setCreating(!creating)}>{creating ? "Close" : "New prompt"}</button>
        </div>
      </div>
      <ErrorBanner error={prompts.error ?? teams.error} />
      {creating && (
        <Card title="New prompt">
          <div className="grid-form">
            <Field label="Team">
              <TeamSelect teams={teams.data ?? []} value={newTeam} onChange={setNewTeam} allLabel="Select a team" />
            </Field>
            <Field label="Name" hint="lowercase, digits, - _ . (callers use it as prompt.name)">
              <input value={name} onChange={(e) => setName(e.target.value)} pattern="[a-z0-9][a-z0-9_.\-]{0,63}" required />
            </Field>
            <Field label="Description">
              <input value={description} maxLength={500} onChange={(e) => setDescription(e.target.value)} />
            </Field>
          </div>
          <VersionEditor initial={formFrom(null)} models={models.data ?? []} submitLabel="Create prompt (v1)"
            onSubmit={async (version) => {
              if (!newTeam) throw new Error("Select a team.");
              if (!/^[a-z0-9][a-z0-9_.-]{0,63}$/.test(name)) throw new Error("Name: lowercase letters, digits, - _ . only.");
              const p = await api.createPrompt({ team_id: newTeam, name, description: description || null, version });
              window.location.hash = `#/prompts/${p.id}`;
            }} />
        </Card>
      )}
      <Card>
        {prompts.loading && !prompts.data ? <p className="muted">Loading…</p> : <PromptsTable rows={prompts.data ?? []} teams={names} />}
      </Card>
    </>
  );
}

export function VersionsTable({ p, selected, onSelect, onLabel, onEval }: {
  p: Prompt; selected: number | null; onSelect: (v: number) => void;
  onLabel: (label: string, v: number) => void; onEval: (v: number) => void;
}) {
  const byVersion = labelsByVersion(p.labels);
  return (
    <div className="table-wrap">
      <table>
        <thead><tr><th>Version</th><th>Labels</th><th>Model</th><th>Note</th><th>Latest eval</th><th>Created</th><th /></tr></thead>
        <tbody>
          {(p.versions ?? []).map((v) => {
            const run = p.latest_runs?.[String(v.version)];
            return (
              <tr key={v.version} className={selected === v.version ? "selected" : undefined}>
                <td><button type="button" className="link" onClick={() => onSelect(v.version)}>v{v.version}</button></td>
                <td className="row"><LabelBadges labels={byVersion[v.version] ?? []} /></td>
                <td>{v.model ?? <span className="muted">routing</span>}</td>
                <td>{v.note ?? <span className="muted">—</span>}</td>
                <td>
                  {run ? (
                    <a href={`#/evals/runs/${run.id}`}>
                      {run.status === "completed" ? `${pct(run.pass_rate)} pass` : run.status}
                    </a>
                  ) : <span className="muted">none</span>}
                </td>
                <td>{when(v.created_at)} <span className="muted">by {v.created_by}</span></td>
                <td className="row">
                  {!(byVersion[v.version] ?? []).includes("production") && (
                    <button type="button" className="secondary" onClick={() => onLabel("production", v.version)}>Promote</button>
                  )}
                  {!(byVersion[v.version] ?? []).includes("staging") && (
                    <button type="button" className="secondary" onClick={() => onLabel("staging", v.version)}>Staging</button>
                  )}
                  <button type="button" className="secondary" onClick={() => onEval(v.version)}>Run eval</button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function PromptDetail({ id }: { id: string }) {
  const prompt = useAsync<Prompt>(() => api.prompt(id), [id]);
  const models = useAsync<ModelRow[]>(api.models);
  const teams = useAsync<Team[]>(api.teams);
  const [selected, setSelected] = useState<number | null>(null);
  const [editing, setEditing] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [vars, setVars] = useState("{}");
  const [preview, setPreview] = useState<PromptMessage[] | null>(null);
  const p = prompt.data;
  const version = p?.versions?.find((v) => v.version === (selected ?? p.latest_version)) ?? null;

  useEffect(() => {
    if (version) setVars(JSON.stringify(Object.fromEntries(version.variables.map((v) => [v, ""])), null, 2));
    setPreview(null);
  }, [version?.version, p?.id]);   // eslint-disable-line react-hooks/exhaustive-deps

  async function label(l: string, v: number) {
    setError(null);
    setMsg(null);
    try {
      await api.setLabel(id, l, v);
      setMsg(`${l} → v${v}. Gateways pick it up within a few seconds.`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 &&
          window.confirm(`${e.message}\n\nPromote v${v} to ${l} anyway?`)) {
        await api.setLabel(id, l, v, true);
        setMsg(`${l} → v${v} (without an eval).`);
      } else {
        setError(e instanceof Error ? e.message : String(e));
      }
    }
    await prompt.reload();
  }

  async function removeLabel(l: string) {
    if (!window.confirm(`Remove label '${l}'? Callers using it will get 404 prompt_label_not_found.`)) return;
    try {
      await api.deleteLabel(id, l);
      await prompt.reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  async function render() {
    const parsed = parseJsonObject(vars, "Variables");
    if (parsed.error || !version) return setError(parsed.error ?? null);
    setError(null);
    try {
      setPreview((await api.renderPrompt(id, version.version, parsed.value ?? {})).messages);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  const teamName = teams.data?.find((t) => t.id === p?.team_id)?.name;
  return (
    <>
      <div className="page-head">
        <h1><a href="#/prompts">Prompts</a> / <code>{p?.name ?? id}</code></h1>
        {p && <span className="muted">team <a href={`#/teams/${p.team_id}`}>{teamName ?? p.team_id}</a></span>}
      </div>
      <ErrorBanner error={error ?? prompt.error} />
      {msg && <div className="banner success" role="status">{msg}</div>}
      {p && (
        <>
          <Card title="Labels">
            <p className="hint">
              Callers send <code>{`{"prompt": {"name": "${p.name}", "label": "production", "variables": {...}}}`}</code>{" "}
              (label defaults to production; <code>version</code> pins a version; <code>latest</code> is implicit).
            </p>
            <div className="row">
              {Object.entries(p.labels).sort().map(([l, v]) => (
                <span key={l} className="row">
                  <Badge tone={l === "production" ? "ok" : "muted"}>{l} → v{v}</Badge>
                  <button type="button" className="link" onClick={() => void removeLabel(l)}>remove</button>
                </span>
              ))}
              {Object.keys(p.labels).length === 0 && <span className="muted">No labels: callers must pin a version.</span>}
            </div>
          </Card>
          <Card title="Versions" actions={<button type="button" onClick={() => setEditing(!editing)}>{editing ? "Close editor" : "New version"}</button>}>
            {editing && (
              <VersionEditor initial={formFrom(p.versions?.[0])} models={models.data ?? []} submitLabel="Save as new version"
                onSubmit={async (v) => {
                  const row = await api.addVersion(id, v);
                  setEditing(false);
                  setSelected(row.version);
                  setMsg(`Saved v${row.version}. Run an eval, then promote it.`);
                  await prompt.reload();
                }} />
            )}
            <VersionsTable p={p} selected={version?.version ?? null} onSelect={setSelected}
              onLabel={(l, v) => void label(l, v)}
              onEval={(v) => { window.location.hash = `#/evals${qs({ team_id: p.team_id, prompt_id: p.id, version: v })}`; }} />
          </Card>
          {version && (
            <Card title={`v${version.version}`}>
              <MessagesView messages={version.messages} />
              <dl className="kv">
                <dt>Model</dt><dd>{version.model ?? "team routing policy"}</dd>
                <dt>Params</dt><dd><code>{JSON.stringify(version.params)}</code></dd>
                <dt>Response format</dt><dd>{version.response_format ? <code>{JSON.stringify(version.response_format)}</code> : "—"}</dd>
                <dt>Variables</dt><dd>{version.variables.length ? version.variables.join(", ") : "—"}</dd>
              </dl>
              <h3 className="sub">Preview with variables</h3>
              <textarea aria-label="Variables JSON" rows={4} value={vars} onChange={(e) => setVars(e.target.value)} />
              <div className="form-actions"><button type="button" className="secondary" onClick={() => void render()}>Render</button></div>
              {preview && <MessagesView messages={preview} />}
            </Card>
          )}
        </>
      )}
    </>
  );
}
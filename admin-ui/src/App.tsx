import { useEffect, useState } from "react";
import { api, auth } from "./api";
import { ApiDocs } from "./pages/ApiDocs";
import { Audit } from "./pages/Audit";
import { Dashboard } from "./pages/Dashboard";
import { Compare, DatasetEditor, Evals, RunView } from "./pages/Evals";
import { Login } from "./pages/Login";
import { Models } from "./pages/Models";
import { Overview } from "./pages/Overview";
import { PromptDetail, Prompts } from "./pages/Prompts";
import { RefundAgent } from "./pages/RefundAgent";
import { Shadow } from "./pages/Shadow";
import { TeamDetail } from "./pages/TeamDetail";
import { TraceView, Traces } from "./pages/Traces";

function useHash() {
  const [hash, setHash] = useState(() => (typeof window === "undefined" ? "#/" : window.location.hash || "#/"));
  useEffect(() => {
    const on = () => setHash(window.location.hash || "#/");
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return hash;
}

export type Page = "overview" | "team" | "models" | "audit" | "dashboard" | "traces" | "trace" | "prompts" | "prompt"
  | "evals" | "run" | "dataset" | "compare" | "shadow" | "agent" | "docs";

export function route(hash: string): { page: Page; id?: string; params?: Record<string, string> } {
  const [path, query = ""] = hash.split("?", 2);
  const m = path.match(/^#\/teams\/([\w-]+)$/);
  if (m) return { page: "team", id: m[1] };
  const t = path.match(/^#\/traces\/([\w-]+)$/);
  if (t) return { page: "trace", id: t[1] };
  if (path === "#/traces") return { page: "traces", params: Object.fromEntries(new URLSearchParams(query)) };
  const params = Object.fromEntries(new URLSearchParams(query));
  const p = path.match(/^#\/prompts\/([\w-]+)$/);
  if (p) return { page: "prompt", id: p[1] };
  if (path === "#/prompts") return { page: "prompts", params };
  const run = path.match(/^#\/evals\/runs\/([\w-]+)$/);
  if (run) return { page: "run", id: run[1] };
  const ds = path.match(/^#\/evals\/datasets\/([\w-]+)$/);
  if (ds) return { page: "dataset", id: ds[1], params };
  if (path === "#/evals/compare") return { page: "compare", params };
  if (path === "#/evals") return { page: "evals", params };
  if (path === "#/shadow") return { page: "shadow" };
  if (path === "#/dashboard") return { page: "dashboard" };
  if (path === "#/models") return { page: "models" };
  if (path === "#/audit") return { page: "audit" };
  if (path === "#/agent") return { page: "agent" };
  if (path === "#/docs") return { page: "docs" };
  return { page: "overview" };
}

export function App() {
  const [authed, setAuthed] = useState(() => typeof window !== "undefined" && !!auth.get());
  const hash = useHash();
  const r = route(hash);
  const [msg, setMsg] = useState<string | null>(null);

  if (!authed) return <Login onLogin={() => setAuthed(true)} />;

  async function resync() {
    try {
      const out = await api.resync();
      setMsg(`Redis projection rebuilt for ${out.teams} teams.`);
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    }
  }

  const link = (href: string, label: string, active: boolean) => (
    <a href={href} className={active ? "active" : undefined} aria-current={active ? "page" : undefined}>
      {label}
    </a>
  );

  return (
    <div className="shell">
      <nav className="nav">
        <span className="brand">🍅 Tomato AI</span>
        {link("#/", "Overview", r.page === "overview" || r.page === "team")}
        {link("#/dashboard", "Dashboard", r.page === "dashboard")}
        {link("#/traces", "Traces", r.page === "traces" || r.page === "trace")}
        {link("#/prompts", "Prompts", r.page === "prompts" || r.page === "prompt")}
        {link("#/evals", "Evals", ["evals", "run", "dataset", "compare"].includes(r.page))}
        {link("#/shadow", "Shadow", r.page === "shadow")}
        {link("#/models", "Models", r.page === "models")}
        {link("#/audit", "Audit log", r.page === "audit")}
        {link("#/agent", "Refund agent", r.page === "agent")}
        {link("#/docs", "API docs", r.page === "docs")}
        <span className="spacer" />
        <button type="button" className="secondary" onClick={() => void resync()} title="Rebuild gateway config in Redis from Postgres">
          Resync
        </button>
        <button type="button" className="secondary" onClick={() => { auth.clear(); setAuthed(false); }}>
          Sign out
        </button>
      </nav>
      <main className="content">
        {msg && (
          <div className="banner success" role="status">
            {msg} <button type="button" className="link" onClick={() => setMsg(null)}>dismiss</button>
          </div>
        )}
        {r.page === "overview" && <Overview />}
        {r.page === "team" && r.id && <TeamDetail key={r.id} teamId={r.id} />}
        {r.page === "models" && <Models />}
        {r.page === "audit" && <Audit />}
        {r.page === "dashboard" && <Dashboard />}
        {r.page === "traces" && <Traces params={r.params} />}
        {r.page === "trace" && r.id && <TraceView key={r.id} id={r.id} />}
        {r.page === "prompts" && <Prompts params={r.params} />}
        {r.page === "prompt" && r.id && <PromptDetail key={r.id} id={r.id} />}
        {r.page === "evals" && <Evals key={JSON.stringify(r.params)} params={r.params} />}
        {r.page === "run" && r.id && <RunView key={r.id} id={r.id} />}
        {r.page === "dataset" && r.id && <DatasetEditor key={r.id} id={r.id} params={r.params} />}
        {r.page === "compare" && <Compare params={r.params} />}
        {r.page === "shadow" && <Shadow />}
        {r.page === "agent" && <RefundAgent />}
        {r.page === "docs" && <ApiDocs />}
      </main>
    </div>
  );
}
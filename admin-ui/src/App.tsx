import { useEffect, useState } from "react";
import { api, auth } from "./api";
import { Audit } from "./pages/Audit";
import { Login } from "./pages/Login";
import { Models } from "./pages/Models";
import { Overview } from "./pages/Overview";
import { TeamDetail } from "./pages/TeamDetail";

function useHash() {
  const [hash, setHash] = useState(() =>
    typeof window === "undefined" ? "#/" : window.location.hash || "#/",
  );
  useEffect(() => {
    const on = () => setHash(window.location.hash || "#/");
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return hash;
}

export function route(hash: string): {
  page: "overview" | "team" | "models" | "audit";
  id?: string;
} {
  const m = hash.match(/^#\/teams\/([\w-]+)$/);
  if (m) return { page: "team", id: m[1] };
  if (hash === "#/models") return { page: "models" };
  if (hash === "#/audit") return { page: "audit" };
  return { page: "overview" };
}

export function App() {
  const [authed, setAuthed] = useState(
    () => typeof window !== "undefined" && !!auth.get(),
  );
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
    <a
      href={href}
      className={active ? "active" : undefined}
      aria-current={active ? "page" : undefined}
    >
      {label}
    </a>
  );

  return (
    <div className="shell">
      <nav className="nav">
        <span className="brand">🍅 Tomato AI</span>
        {link("#/", "Overview", r.page === "overview" || r.page === "team")}
        {link("#/models", "Models", r.page === "models")}
        {link("#/audit", "Audit log", r.page === "audit")}
        <span className="spacer" />
        <button
          type="button"
          className="secondary"
          onClick={() => void resync()}
          title="Rebuild gateway config in Redis from Postgres"
        >
          Resync
        </button>
        <button
          type="button"
          className="secondary"
          onClick={() => {
            auth.clear();
            setAuthed(false);
          }}
        >
          Sign out
        </button>
      </nav>
      <main className="content">
        {msg && (
          <div className="banner success" role="status">
            {msg}{" "}
            <button type="button" className="link" onClick={() => setMsg(null)}>
              dismiss
            </button>
          </div>
        )}
        {r.page === "overview" && <Overview />}
        {r.page === "team" && r.id && <TeamDetail key={r.id} teamId={r.id} />}
        {r.page === "models" && <Models />}
        {r.page === "audit" && <Audit />}
      </main>
    </div>
  );
}

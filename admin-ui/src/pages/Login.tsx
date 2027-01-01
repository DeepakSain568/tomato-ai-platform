import { useState, type FormEvent } from "react";
import { api, auth } from "../api";
import { ErrorBanner, Field } from "../components/ui";

export function Login({ onLogin }: { onLogin: () => void }) {
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    auth.set(token.trim());
    try {
      await api.me();
      onLogin();
    } catch {
      auth.clear();
      setError("Invalid admin token");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login">
      <form className="card" onSubmit={submit}>
        <h1>🍅 Tomato AI Platform</h1>
        <p className="muted">Admin console</p>
        <ErrorBanner error={error} />
        <Field
          label="Admin token ( Admin token = tomato )"
          hint="The TOMATO_ADMIN_TOKEN configured on the control plane"
        >
          <input
            type="password"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            autoFocus
            required
          />
        </Field>
        <button type="submit" disabled={busy || !token.trim()}>
          {busy ? "Checking…" : "Sign in"}
        </button>
      </form>
    </main>
  );
}

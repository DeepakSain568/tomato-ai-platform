// Links to the Swagger UIs, all on this origin through the edge (nginx): /api/* -> control plane, /v1/* -> gateway.
import { useEffect, useState } from "react";
import { api } from "../api";
import { Badge, Card } from "../components/ui";

export interface DocLink {
  name: string; docs: string; spec: string; auth: string; what: string; check: "control-plane" | "gateway" | "agent";
}

export const DOCS: DocLink[] = [
  { name: "Control plane API", docs: "/api/docs", spec: "/api/openapi.json", check: "control-plane",
    auth: "Authorize → admin token (the one you logged in with)",
    what: "Teams, keys, models, audit, traces, stats, prompts, evals, shadow report, refund agent (/api/agent/*)." },
  { name: "Gateway API", docs: "/v1/docs", spec: "/v1/openapi.json", check: "gateway",
    auth: "Authorize → a team API key",
    what: "OpenAI-compatible /v1/chat/completions (JSON or SSE), /v1/models, /healthz. Calls are billed to the team." },
  { name: "Refund agent API", docs: "/api/docs#/refund-agent", spec: "/api/openapi.json", check: "agent",
    auth: "Authorize → admin token",
    what: "Part of the control-plane docs (tag refund-agent): /api/agent/chat, customers, refunds, tickets, healthz." },
];

export type Health = "up" | "down" | "checking";

export function DocsList({ health }: { health: Partial<Record<DocLink["check"], Health>> }) {
  return (
    <div className="docs-grid">
      {DOCS.map((d) => {
        const h = health[d.check] ?? "checking";
        return (
          <Card key={d.name} title={d.name} actions={
            <Badge tone={h === "up" ? "ok" : h === "down" ? "bad" : "muted"}>{h === "up" ? "reachable" : h === "down" ? "unreachable" : "checking…"}</Badge>
          }>
            <p>{d.what}</p>
            <p className="small muted">{d.auth}</p>
            <div className="row">
              <a className="button" href={d.docs} target="_blank" rel="noopener noreferrer">Open Swagger UI ↗</a>
              <a href={d.spec} target="_blank" rel="noopener noreferrer">openapi.json</a>
            </div>
          </Card>
        );
      })}
    </div>
  );
}

export function ApiDocs() {
  const [health, setHealth] = useState<Partial<Record<DocLink["check"], Health>>>({});
  useEffect(() => {
    let live = true;
    const set = (k: DocLink["check"], v: Health) => { if (live) setHealth((h) => ({ ...h, [k]: v })); };
    api.me().then(() => set("control-plane", "up"), () => set("control-plane", "down"));
    fetch("/healthz").then((r) => set("gateway", r.ok ? "up" : "down"), () => set("gateway", "down"));
    api.agentStatus().then((s) => set("agent", s.reachable ? "up" : "down"), () => set("agent", "down"));
    return () => { live = false; };
  }, []);
  return (
    <>
      <div className="page-head"><h1>API docs</h1></div>
      <p className="muted small">
        Everything is served from this address, so these links work wherever the admin UI works. Swagger shows the
        schema to anyone who can reach this address; every call still needs a token. Hide the docs with
        <code> TOMATO_API_DOCS=false</code>. Swagger UI loads its scripts from a CDN, so the browser needs internet access.
      </p>
      <DocsList health={health} />
    </>
  );
}
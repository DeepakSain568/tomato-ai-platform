// Refund agent (Phase 6 reference app) inside the admin UI. Everything goes through the control plane
// (/api/agent/*, admin token): the agent has no public port, so this page is its only front end.
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api } from "../api";
import { Badge, Card, ErrorBanner } from "../components/ui";
import { inr } from "../format";
import type { AgentAction, AgentChatResult, AgentCustomer, AgentRefund, AgentStatus, AgentTicket } from "../types";
import { useAsync } from "../useAsync";

export type Turn =
  | { role: "user"; text: string }
  | { role: "agent"; result: AgentChatResult }
  | { role: "error"; text: string };

const TOOL_LABEL: Record<string, string> = {
  list_orders: "Listed orders",
  get_order: "Looked up order",
  get_refund_policy: "Read refund policy",
  issue_refund: "Refund",
  escalate_to_human: "Escalated to a human",
};

function obj(v: unknown): Record<string, unknown> {
  if (typeof v === "string") {
    try {
      const p: unknown = JSON.parse(v);
      return p && typeof p === "object" ? (p as Record<string, unknown>) : {};
    } catch {
      return {};
    }
  }
  return v && typeof v === "object" ? (v as Record<string, unknown>) : {};
}

/** One line per tool call, e.g. "Refund ORD1001 ₹1,499.00 → refunded". */
export function actionSummary(a: AgentAction): { text: string; tone: "ok" | "warn" | "bad" | "muted" } {
  const args = obj(a.arguments);
  const res = obj(a.result);
  const name = a.tool ?? "unknown tool";
  const label = TOOL_LABEL[name] ?? name;
  const order = typeof args.order_id === "string" ? ` ${args.order_id}` : "";
  const amount = typeof args.amount_inr === "number" ? ` ${inr(args.amount_inr)}` : "";
  const status = typeof res.status === "string" ? res.status : typeof res.error === "string" ? "error" : null;
  const text = `${label}${order}${amount}${status ? ` → ${status.replace(/_/g, " ")}` : ""}`;
  const tone = status === "refunded" ? "ok"
    : status === "rejected" || status === "error" ? "bad"
    : status === "needs_approval" || name === "escalate_to_human" ? "warn" : "muted";
  return { text, tone };
}

export function Transcript({ turns, pending }: { turns: Turn[]; pending: boolean }) {
  if (turns.length === 0 && !pending) {
    return <p className="muted">Start a conversation as this customer. The agent can look up orders, issue refunds
      within the rules, or hand off to a human.</p>;
  }
  return (
    <ol className="chat" aria-live="polite">
      {turns.map((t, i) => {
        if (t.role === "user") return <li key={i} className="bubble user"><span className="who">Customer</span>{t.text}</li>;
        if (t.role === "error") return <li key={i} className="bubble error" role="alert"><span className="who">Error</span>{t.text}</li>;
        const r = t.result;
        return (
          <li key={i} className="bubble agent">
            <span className="who">Agent</span>
            <div className="reply">{r.reply}</div>
            {r.actions.length > 0 && (
              <ul className="actions">
                {r.actions.map((a, j) => {
                  const s = actionSummary(a);
                  return <li key={j}><Badge tone={s.tone}>{s.text}</Badge></li>;
                })}
              </ul>
            )}
            <div className="meta small muted">
              {r.escalated && <Badge tone="warn">handed to a human</Badge>}{" "}
              {`${r.steps} model call${r.steps === 1 ? "" : "s"}`}
              {r.stopped && r.stopped !== "answer" && <> · stopped: {r.stopped.replace(/_/g, " ")}</>}
              {r.trace_ids.length > 0 && <> · traces: {r.trace_ids.map((id, k) => (
                <span key={id}>{k > 0 && ", "}<a href={`#/traces/${id}`}>{id}</a></span>))}</>}
            </div>
          </li>
        );
      })}
      {pending && <li className="bubble agent muted"><span className="who">Agent</span>thinking…</li>}
    </ol>
  );
}

export function OrdersTable({ customer }: { customer: AgentCustomer | undefined }) {
  if (!customer) return null;
  if (customer.orders.length === 0) return <p className="muted">No orders.</p>;
  return (
    <div className="table-wrap">
      <table>
        <thead><tr><th>Order</th><th>Items</th><th>Status</th><th>Delivered</th><th>Total</th><th>Refunded</th></tr></thead>
        <tbody>
          {customer.orders.map((o) => (
            <tr key={o.id}>
              <td><code>{o.id}</code></td>
              <td>{o.items.join(", ")}</td>
              <td><Badge tone={o.status === "delivered" ? "ok" : "muted"}>{o.status.replace(/_/g, " ")}</Badge></td>
              <td>{o.delivered_on ?? "—"}</td>
              <td>{inr(o.total_inr)}</td>
              <td>{o.refunded_inr > 0 ? inr(o.refunded_inr) : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function LedgerView({ refunds, tickets, conversationId }: {
  refunds: AgentRefund[]; tickets: AgentTicket[]; conversationId: string | null;
}) {
  const mine = (c: string) => conversationId !== null && c === conversationId;
  return (
    <>
      <h3>{`Refunds issued (${refunds.length})`}</h3>
      {refunds.length === 0 ? <p className="muted">None yet.</p> : (
        <div className="table-wrap">
          <table>
            <thead><tr><th>ID</th><th>Customer</th><th>Order</th><th>Amount</th><th>Reason</th></tr></thead>
            <tbody>
              {refunds.map((r) => (
                <tr key={r.id} className={mine(r.conversation_id) ? "highlight" : undefined}>
                  <td>{r.id}</td><td>{r.customer_id}</td><td>{r.order_id}</td><td>{inr(r.amount_inr)}</td><td>{r.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <h3>{`Human tickets (${tickets.length})`}</h3>
      {tickets.length === 0 ? <p className="muted">None yet.</p> : (
        <div className="table-wrap">
          <table>
            <thead><tr><th>ID</th><th>Customer</th><th>Order</th><th>Amount</th><th>Reason</th></tr></thead>
            <tbody>
              {tickets.map((t) => (
                <tr key={t.id} className={mine(t.conversation_id) ? "highlight" : undefined}>
                  <td>{t.id}</td><td>{t.customer_id}</td><td>{t.order_id ?? "—"}</td>
                  <td>{typeof t.amount_inr === "number" ? inr(t.amount_inr) : "—"}</td><td>{t.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

export function AgentDown({ status }: { status: AgentStatus }) {
  return (
    <Card title="Refund agent is not available">
      <p>{status.detail ?? "The control plane cannot reach the refund agent."}</p>
      <ol className="small">
        <li><code>python scripts/seed_refund_demo.py --token &lt;admin-token&gt;</code> (add <code>--force</code> with mock providers)</li>
        <li>Put the printed key in <code>.env</code> as <code>TOMATO_REFUND_API_KEY</code></li>
        <li><code>docker compose --profile agent up -d --build refund-agent</code>, then reload this page</li>
      </ol>
    </Card>
  );
}

/** Starter messages built from the customer's own orders. */
export function suggestions(c: AgentCustomer | undefined): string[] {
  if (!c) return [];
  const out = c.orders.slice(0, 3).map((o) =>
    o.status === "delivered" ? `My ${o.items[0] ?? "item"} from ${o.id} arrived damaged, I want a refund`
      : `Where is my order ${o.id}?`);
  return [...out, "What is your refund policy?"];
}

export function RefundAgent() {
  const status = useAsync(() => api.agentStatus(), []);
  const up = status.data?.reachable === true;
  const customers = useAsync(() => (up ? api.agentCustomers() : Promise.resolve([] as AgentCustomer[])), [up]);
  const refunds = useAsync(() => (up ? api.agentRefunds() : Promise.resolve([] as AgentRefund[])), [up]);
  const tickets = useAsync(() => (up ? api.agentTickets() : Promise.resolve([] as AgentTicket[])), [up]);
  const [customerId, setCustomerId] = useState<string>("");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [text, setText] = useState("");
  const [pending, setPending] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!customerId && customers.data && customers.data.length > 0) setCustomerId(customers.data[0].id);
  }, [customers.data, customerId]);
  useEffect(() => { endRef.current?.scrollIntoView?.({ block: "nearest" }); }, [turns, pending]);

  const customer = customers.data?.find((c) => c.id === customerId);

  function newConversation(id = customerId) {
    setCustomerId(id);
    setConversationId(null);
    setTurns([]);
  }

  async function send(message: string) {
    const m = message.trim();
    if (!m || !customerId || pending) return;
    if (m.length > 4000) {
      setTurns((t) => [...t, { role: "error", text: "Message is too long (max 4000 characters)." }]);
      return;
    }
    setText("");
    setTurns((t) => [...t, { role: "user", text: m }]);
    setPending(true);
    try {
      const r = await api.agentChat(customerId, m, conversationId);
      setConversationId(r.conversation_id);
      setTurns((t) => [...t, { role: "agent", result: r }]);
      void refunds.reload(); void tickets.reload(); void customers.reload();
    } catch (e) {
      setTurns((t) => [...t, { role: "error", text: e instanceof Error ? e.message : String(e) }]);
    } finally {
      setPending(false);
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void send(text);
  }

  return (
    <>
      <div className="page-head">
        <h1>Refund agent</h1>
        <div className="row">
          {up && <Badge tone="ok">connected</Badge>}
          <button type="button" className="secondary" onClick={() => void status.reload()}>Check again</button>
        </div>
      </div>
      <p className="muted small">
        Reference app: a tool-using support agent that calls models only through the gateway (team <code>refunds</code>,
        prompt <code>refund-agent@production</code>). Refund rules are enforced in code. Its model calls appear under{" "}
        <a href="#/traces">Traces</a>. With mock providers the agent only replies “mock reply …” and never uses tools.
      </p>
      <ErrorBanner error={status.error} />
      {status.data && !up && <AgentDown status={status.data} />}
      {up && (
        <>
          <ErrorBanner error={customers.error} />
          <Card title="Customer" actions={
            <button type="button" className="secondary" onClick={() => newConversation()} disabled={pending}>New conversation</button>
          }>
            <label className="field">
              <span className="field-label">Chat as</span>
              <select value={customerId} disabled={pending}
                onChange={(e) => newConversation(e.target.value)}>
                {(customers.data ?? []).map((c) => <option key={c.id} value={c.id}>{c.name} ({c.id})</option>)}
              </select>
              <span className="hint">Demo only: in production the customer comes from the logged-in session, never from the request.</span>
            </label>
            <OrdersTable customer={customer} />
          </Card>
          <Card title={conversationId ? <>Conversation <code className="small">{conversationId}</code></> : "Conversation"}>
            <Transcript turns={turns} pending={pending} />
            <div ref={endRef} />
            {turns.length === 0 && (
              <div className="row wrap">
                {suggestions(customer).map((s) => (
                  <button key={s} type="button" className="secondary small" disabled={pending} onClick={() => void send(s)}>{s}</button>
                ))}
              </div>
            )}
            <form className="chat-form" onSubmit={onSubmit}>
              <label className="sr-only" htmlFor="agent-msg">Message</label>
              <input id="agent-msg" value={text} onChange={(e) => setText(e.target.value)} maxLength={4000}
                placeholder="Type as the customer…" disabled={pending || !customerId} autoComplete="off" />
              <button type="submit" disabled={pending || !text.trim() || !customerId}>{pending ? "Sending…" : "Send"}</button>
            </form>
          </Card>
          <Card title="What the agent actually did" actions={
            <button type="button" className="secondary" onClick={() => { void refunds.reload(); void tickets.reload(); }}>Refresh</button>
          }>
            <ErrorBanner error={refunds.error ?? tickets.error} />
            <LedgerView refunds={refunds.data ?? []} tickets={tickets.data ?? []} conversationId={conversationId} />
          </Card>
        </>
      )}
    </>
  );
}
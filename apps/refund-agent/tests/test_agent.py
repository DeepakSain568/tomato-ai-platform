"""Refund agent: guards enforced in code, the loop, the HTTP service, and one run against the real gateway."""
import asyncio
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from agent.loop import FALLBACK, GatewayReply, RefundAgent
from agent.main import create_app
from agent.store import Store
from agent.tools import Context, execute

TODAY = date(2026, 12, 23)


def call(name, args, id_="call_1"):
    return {"id": id_, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def reply(content=None, calls=None, status=200):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = calls
    return GatewayReply(status, {"x-tomato-trace-id": "tr_x"}, {"choices": [{"message": msg}]})


class ScriptedGateway:
    def __init__(self, replies):
        self.replies, self.bodies, self.headers = list(replies), [], []

    async def chat(self, body, headers):
        self.bodies.append(json.loads(json.dumps(body)))
        self.headers.append(headers)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def store():
    return Store.load(today=TODAY)


def run(store, replies, text="My kettle arrived broken", customer="cus_asha", ctx=None):
    gw = ScriptedGateway(replies)
    agent = RefundAgent(gw, store)
    ctx = ctx or Context(customer, "conv_1")
    res, history = asyncio.run(agent.run(ctx, [{"role": "user", "content": text}]))
    return res, history, gw, ctx


# ------------------------------------------------------------------ tools (guards)

def test_refund_happy_path_and_idempotency(store):
    ctx = Context("cus_asha", "c1")
    out = execute(store, ctx, "issue_refund", {"order_id": "ord1001", "amount_inr": 1499, "reason": "damaged"})
    assert out["status"] == "refunded" and out["amount_inr"] == 1499
    again = execute(store, ctx, "issue_refund", {"order_id": "ORD1001", "amount_inr": 1499, "reason": "damaged"})
    assert again == {"status": "already_refunded", "refund_id": out["refund_id"], "amount_inr": 1499}
    other = Context("cus_asha", "c2")          # a new conversation cannot refund past the amount paid
    assert "refundable" in execute(store, other, "issue_refund",
                                   {"order_id": "ORD1001", "amount_inr": 1, "reason": "x"})["error"]
    assert len(store.refunds) == 1
    assert execute(store, ctx, "get_order", {"order_id": "ORD1001"})["refunded_inr"] == 1499


@pytest.mark.parametrize("args,expect", [
    ({"order_id": "ORD2001", "amount_inr": 100, "reason": "x"}, "order not found"),        # another customer's order
    ({"order_id": "ORD9999", "amount_inr": 100, "reason": "x"}, "order not found"),
    ({"order_id": "ORD1003", "amount_inr": 100, "reason": "x"}, "window is 30 days"),       # delivered 45 days ago
    ({"order_id": "ORD1004", "amount_inr": 100, "reason": "x"}, "in_transit"),
    ({"order_id": "ORD1001", "amount_inr": 5000, "reason": "x"}, "refundable"),             # more than paid
    ({"order_id": "ORD1001", "amount_inr": -5, "reason": "x"}, "positive"),
    ({"order_id": "ORD1001", "amount_inr": "lots", "reason": "x"}, "number"),
])
def test_refund_rejections(store, args, expect):
    out = execute(store, Context("cus_asha", "c"), "issue_refund", args)
    assert out["status"] == "rejected" and expect in out["error"]
    assert store.refunds == []


def test_large_refund_needs_a_human(store):
    ctx = Context("cus_asha", "c")
    out = execute(store, ctx, "issue_refund", {"order_id": "ORD1002", "amount_inr": 4299, "reason": "defective"})
    assert out["status"] == "pending_human_approval" and ctx.escalated
    assert store.refunds == [] and store.tickets[0]["amount_inr"] == 4299


def test_daily_cap(store):
    store.orders["ORD1005"] = {**store.orders["ORD1001"], "id": "ORD1005", "total_inr": 1900}
    store.orders["ORD1006"] = {**store.orders["ORD1001"], "id": "ORD1006", "total_inr": 1900}
    store.orders["ORD1007"] = {**store.orders["ORD1001"], "id": "ORD1007", "total_inr": 1900}
    ctx = Context("cus_asha", "c")
    assert execute(store, ctx, "issue_refund", {"order_id": "ORD1005", "amount_inr": 1900, "reason": "x"})["status"] == "refunded"
    assert execute(store, ctx, "issue_refund", {"order_id": "ORD1006", "amount_inr": 1900, "reason": "x"})["status"] == "refunded"
    assert execute(store, ctx, "issue_refund",
                   {"order_id": "ORD1007", "amount_inr": 1900, "reason": "x"})["status"] == "pending_human_approval"


def test_bad_tool_calls_are_reported_to_the_model(store):
    ctx = Context("cus_asha", "c")
    assert execute(store, ctx, "issue_refund", "{not json")["error"] == "arguments must be a JSON object"
    assert execute(store, ctx, "delete_all", {})["error"] == "unknown tool 'delete_all'"
    assert "bad arguments" in execute(store, ctx, "get_order", {"id": "ORD1001"})["error"]
    orders = execute(store, ctx, "list_orders", {})["orders"]
    assert {o["order_id"] for o in orders} == {"ORD1001", "ORD1002", "ORD1003", "ORD1004"}
    assert "email" not in json.dumps(orders)                  # no customer PII in tool results


# ------------------------------------------------------------------ loop

def test_loop_calls_tools_then_answers(store):
    res, history, gw, _ = run(store, [
        reply(calls=[call("list_orders", {})]),
        reply(calls=[call("issue_refund", {"order_id": "ORD1001", "amount_inr": 1499, "reason": "arrived broken"},
                          "call_2")]),
        reply("Done! ₹1499 refunded for your kettle, it reaches you in 3-5 business days."),
    ])
    assert res.stopped == "answer" and res.steps == 3 and not res.escalated
    assert [a["tool"] for a in res.actions] == ["list_orders", "issue_refund"]
    assert store.refunds[0]["amount_inr"] == 1499 and res.trace_ids == ["tr_x"] * 3
    body = gw.bodies[-1]
    assert body["prompt"] == {"name": "refund-agent", "label": "production",
                              "variables": {"customer_name": "Asha", "today": "2026-12-23"}}
    assert {t["function"]["name"] for t in body["tools"]} >= {"issue_refund", "escalate_to_human"}
    assert gw.headers[0] == {"X-Tomato-Route": "refunds"}
    roles = [m["role"] for m in body["messages"]]
    assert roles == ["user", "assistant", "tool", "assistant", "tool"]
    assert json.loads(body["messages"][-1]["content"])["status"] == "refunded"
    assert history[-1]["role"] == "assistant"


def test_loop_step_limit_and_gateway_errors_escalate(store):
    res, _, _, ctx = run(store, [reply(calls=[call("list_orders", {}, f"c{i}")]) for i in range(6)])
    assert res.stopped == "step_limit" and res.reply == FALLBACK and res.escalated and ctx.escalated
    assert "no answer after 6" in store.tickets[-1]["reason"]

    err = GatewayReply(503, {}, {"error": {"code": "all_providers_failed"}})
    res, _, _, _ = run(store, [err])
    assert res.stopped == "gateway_error" and "all_providers_failed" in store.tickets[-1]["reason"]
    res, _, _, _ = run(store, [ConnectionError("down")])
    assert res.stopped == "gateway_error" and res.reply == FALLBACK


# ------------------------------------------------------------------ service

def test_http_service_keeps_conversations_per_customer(store):
    gw = ScriptedGateway([reply("Which order is it?"), reply(calls=[call("get_order", {"order_id": "ORD1001"})]),
                          reply("I see your kettle order.")])
    with TestClient(create_app(gateway=gw, store=store)) as c:
        r1 = c.post("/chat", json={"customer_id": "cus_asha", "message": "refund please"}).json()
        assert r1["reply"] == "Which order is it?"
        cid = r1["conversation_id"]
        r2 = c.post("/chat", json={"customer_id": "cus_asha", "message": "ORD1001", "conversation_id": cid}).json()
        assert r2["actions"][0]["result"]["order_id"] == "ORD1001"
        assert [m["role"] for m in gw.bodies[-1]["messages"]] == ["user", "assistant", "user", "assistant", "tool"]
        assert c.post("/chat", json={"customer_id": "cus_ravi", "message": "hi", "conversation_id": cid}).status_code == 403
        assert c.post("/chat", json={"customer_id": "nobody", "message": "hi"}).status_code == 404
        assert c.get("/refunds").json() == [] and c.get("/healthz").json() == {"status": "ok"}


# ------------------------------------------------------------------ against the real gateway

def test_agent_against_real_gateway_with_tool_calls(store):
    """Real gateway + Anthropic adapter (faked upstream that always answers with a get_order tool call):
    tool-call translation works end to end and the step limit stops the loop."""
    import httpx

    from app.config import Settings
    from app.main import create_app as create_gateway
    from app.teams import Team
    import importlib.util
    import pathlib
    path = pathlib.Path(__file__).resolve().parents[3] / "gateway" / "tests" / "conftest.py"
    spec = importlib.util.spec_from_file_location("gw_fakes", path)
    fakes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fakes)
    FakeUpstreams = fakes.FakeUpstreams

    up = FakeUpstreams()
    up.anthropic_tool_call = True
    s = Settings()
    s.redis_url, s.mock_providers, s.models_json, s.bootstrap_teams_json = "", "", "", ""
    s.openai_api_key, s.anthropic_api_key = "", "ak"
    s.anthropic_base_url = "https://api.anthropic.com"
    with TestClient(create_gateway(s, transport=httpx.MockTransport(up.handler))) as gw:
        st = gw.app.state.tomato
        key = gw.portal.call(st.teams.create, Team(id="team_r", name="refunds", rpm=100, budget_inr=100))
        gw.portal.call(st.store.set, "prompt:team_r:refund-agent",
                       json.dumps({"id": "prm_1", "name": "refund-agent", "labels": {"production": 1}, "latest": 1}))
        gw.portal.call(st.store.set, "prompt:team_r:refund-agent:v1", json.dumps(
            {"version": 1, "messages": [{"role": "system", "content": "Help {{customer_name}}. Today {{today}}."}],
             "model": None, "params": {}, "response_format": None}))

        class Bridge:
            async def chat(self, body, headers):
                r = await asyncio.to_thread(gw.post, "/v1/chat/completions", json=body,
                                            headers={**headers, "Authorization": f"Bearer {key}"})
                return GatewayReply(r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.json())

        agent = RefundAgent(Bridge(), store, max_steps=3)
        res, history = asyncio.run(agent.run(Context("cus_asha", "c"), [{"role": "user", "content": "ORD1 status?"}]))
    assert res.stopped == "step_limit" and len(res.trace_ids) == 3
    assert res.actions[0] == {"tool": "get_order", "arguments": '{"order_id": "ORD1"}',
                              "result": {"error": "order not found for this customer"}}
    sent = up.calls[-1][1]
    assert sent["system"].startswith("Help Asha.")
    assert any(b.get("type") == "tool_result" for m in sent["messages"] for b in (m["content"] if isinstance(m["content"], list) else []))


def test_customers_endpoint_has_no_contact_pii(store):
    with TestClient(create_app(gateway=ScriptedGateway([]), store=store)) as c:
        out = c.get("/customers").json()
    assert {x["id"] for x in out} == {"cus_asha", "cus_ravi"}
    asha = next(x for x in out if x["id"] == "cus_asha")
    o = next(o for o in asha["orders"] if o["id"] == "ORD1001")
    assert o["status"] == "delivered" and o["items"] == ["Electric kettle"] and o["refunded_inr"] == 0
    assert o["delivered_on"] == "2026-12-18"
    assert "email" not in asha and "phone" not in asha
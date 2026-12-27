"""The agent loop. The model is reached only through the Tomato gateway (OpenAI-compatible), using the
`refund-agent` prompt from the registry, so prompt changes ship by moving a label, with no redeploy.

  user message -> gateway(prompt + history + tools) -> tool calls? -> run tools (guards in code) -> repeat
  stops on a plain answer, after MAX_STEPS model calls (then escalates), or on a gateway error (then escalates).
"""
import json
import logging
import os
from dataclasses import dataclass, field
from typing import Optional, Protocol

from .tools import TOOLS, Context, execute

log = logging.getLogger("refund_agent")
MAX_STEPS = int(os.getenv("REFUND_AGENT_MAX_STEPS", "6"))
FALLBACK = ("Sorry, I can't complete this right now. I've passed your request to our support team and "
            "they will get back to you within 24 hours.")


@dataclass
class GatewayReply:
    status: int
    headers: dict
    data: Optional[dict]


class Gateway(Protocol):
    async def chat(self, body: dict, headers: dict) -> GatewayReply: ...


class HttpGateway:
    def __init__(self, base_url: str, api_key: str, timeout_s: float = 60.0):
        import httpx
        self.client = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout_s,
                                        headers={"Authorization": f"Bearer {api_key}"})

    async def chat(self, body, headers):
        r = await self.client.post("/v1/chat/completions", json=body, headers=headers)
        try:
            data = r.json()
        except ValueError:
            data = None
        return GatewayReply(r.status_code, {k.lower(): v for k, v in r.headers.items()}, data)

    async def close(self):
        await self.client.aclose()


@dataclass
class Result:
    reply: str
    actions: list = field(default_factory=list)
    escalated: bool = False
    steps: int = 0
    trace_ids: list = field(default_factory=list)
    stopped: str = "answer"            # answer | step_limit | gateway_error


class RefundAgent:
    def __init__(self, gateway: Gateway, store, prompt_name: str = "refund-agent", prompt_label: str = "production",
                 route: str = "refunds", max_steps: int = MAX_STEPS):
        self.gw, self.store = gateway, store
        self.prompt_name, self.prompt_label, self.route, self.max_steps = prompt_name, prompt_label, route, max_steps

    def _variables(self, customer_id: str) -> dict:
        c = self.store.customers.get(customer_id, {})
        return {"customer_name": c.get("name", "there").split()[0], "today": self.store.today.isoformat()}

    async def run(self, ctx: Context, history: list[dict]) -> tuple[Result, list[dict]]:
        """history: prior user/assistant/tool messages incl. the new user message. Returns the result and
        the updated history (to store for the next turn)."""
        msgs = list(history)
        res = Result(reply="")
        for step in range(1, self.max_steps + 1):
            res.steps = step
            body = {"prompt": {"name": self.prompt_name, "label": self.prompt_label,
                               "variables": self._variables(ctx.customer_id)},
                    "messages": msgs, "tools": TOOLS, "tool_choice": "auto", "temperature": 0}
            try:
                r = await self.gw.chat(body, {"X-Tomato-Route": self.route})
            except Exception as e:  # noqa: BLE001
                log.warning("gateway unreachable: %s", type(e).__name__)
                r = GatewayReply(599, {}, None)
            if r.headers.get("x-tomato-trace-id"):
                res.trace_ids.append(r.headers["x-tomato-trace-id"])
            if r.status != 200 or not isinstance(r.data, dict):
                code = ((r.data or {}).get("error") or {}).get("code") if isinstance(r.data, dict) else None
                return self._give_up(ctx, res, msgs, "gateway_error", f"gateway HTTP {r.status} {code or ''}".strip())
            msg = ((r.data.get("choices") or [{}])[0]).get("message") or {}
            calls = msg.get("tool_calls") or []
            assistant = {"role": "assistant", "content": msg.get("content") or ""}
            if calls:
                assistant["tool_calls"] = calls
            msgs.append(assistant)
            if not calls:
                res.reply, res.escalated = assistant["content"], ctx.escalated
                return res, msgs
            for tc in calls:
                fn = tc.get("function") or {}
                out = execute(self.store, ctx, fn.get("name", ""), fn.get("arguments") or "{}")
                res.actions.append({"tool": fn.get("name"), "arguments": fn.get("arguments"), "result": out})
                msgs.append({"role": "tool", "tool_call_id": tc.get("id"), "content": json.dumps(out, default=str)})
        return self._give_up(ctx, res, msgs, "step_limit", f"no answer after {self.max_steps} model calls")

    def _give_up(self, ctx, res, msgs, why, detail):
        t = self.store.add_ticket(customer_id=ctx.customer_id, order_id=None, conversation_id=ctx.conversation_id,
                                  reason=f"agent stopped: {detail}")
        ctx.escalated = True
        res.actions.append({"tool": "escalate_to_human", "arguments": None,
                            "result": {"status": "escalated", "ticket_id": t["id"], "auto": why}})
        res.reply, res.escalated, res.stopped = FALLBACK, True, why
        msgs.append({"role": "assistant", "content": FALLBACK})
        return res, msgs
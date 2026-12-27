"""Refund agent service: `uvicorn agent.main:app --port 8090`.

  POST /chat {"customer_id", "message", "conversation_id"?}  -> reply, actions, escalation, trace ids
  GET  /refunds, GET /tickets                                 -> demo ledger (what the agent actually did)
  GET  /customers                                             -> demo customers + their orders (for the admin UI)

Reached through the control plane (`/api/agent/*`, admin token) so the admin UI is the single entry point;
compose does not publish this service's port.

Customer identity comes from the request body here for the demo; in production take it from the
authenticated session, never from the model or user text.
"""
import os
import uuid
from collections import OrderedDict
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .loop import HttpGateway, RefundAgent
from .store import Store
from .tools import Context

MAX_CONVERSATIONS = 1000
MAX_HISTORY = 40


class ChatIn(BaseModel):
    customer_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(None, max_length=64)


def create_app(gateway=None, store: Store | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        gw = gateway
        if gw is None:
            key = os.getenv("TOMATO_API_KEY", "")
            if not key:
                raise RuntimeError("Set TOMATO_API_KEY (a key for the 'refunds' team) and TOMATO_GATEWAY_URL")
            gw = HttpGateway(os.getenv("TOMATO_GATEWAY_URL", "http://gateway:8080"), key)
        app.state.store = store or Store.load()
        app.state.agent = RefundAgent(gw, app.state.store,
                                      prompt_label=os.getenv("REFUND_AGENT_PROMPT_LABEL", "production"))
        app.state.convs = OrderedDict()
        yield
        if gateway is None:
            await gw.close()

    app = FastAPI(title="Tomato refund agent", lifespan=lifespan)

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.post("/chat")
    async def chat(body: ChatIn):
        st = app.state.store
        if body.customer_id not in st.customers:
            raise HTTPException(404, "Unknown customer")
        convs: OrderedDict = app.state.convs
        cid = body.conversation_id or "conv_" + uuid.uuid4().hex[:12]
        conv = convs.get(cid)
        if conv is None:
            conv = {"customer_id": body.customer_id, "ctx": Context(body.customer_id, cid), "history": []}
        elif conv["customer_id"] != body.customer_id:
            raise HTTPException(403, "Conversation belongs to another customer")
        history = conv["history"] + [{"role": "user", "content": body.message}]
        result, history = await app.state.agent.run(conv["ctx"], history)
        conv["history"] = history[-MAX_HISTORY:]
        convs[cid] = conv
        convs.move_to_end(cid)
        while len(convs) > MAX_CONVERSATIONS:
            convs.popitem(last=False)
        return {"conversation_id": cid, "reply": result.reply, "actions": result.actions,
                "escalated": result.escalated, "steps": result.steps, "stopped": result.stopped,
                "trace_ids": result.trace_ids}

    @app.get("/customers")
    async def customers():
        """Demo picker for the admin UI: names and order summaries only (no email/phone)."""
        st = app.state.store
        out = []
        for cid, c in st.customers.items():
            orders = [{"id": o["id"], "status": o["status"], "total_inr": o["total_inr"],
                       "delivered_on": o["delivered_on"].isoformat() if o.get("delivered_on") else None,
                       "items": [i["name"] for i in o.get("items", [])],
                       "refunded_inr": st.refunded(o["id"])}
                      for o in st.orders.values() if o["customer_id"] == cid]
            out.append({"id": cid, "name": c.get("name", cid), "orders": orders})
        return out

    @app.get("/refunds")
    async def refunds():
        return app.state.store.refunds

    @app.get("/tickets")
    async def tickets():
        return app.state.store.tickets

    return app


app = create_app()
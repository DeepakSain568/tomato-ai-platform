"""Refund agent behind the control plane: `/api/agent/*`, admin token required.

The admin UI is the single entry point: the browser never talks to the refund agent directly and compose does
not publish its port. Only these five calls are forwarded (no generic proxy).
"""
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .deps import admin

router = APIRouter(prefix="/api/agent", tags=["refund-agent"], dependencies=[Depends(admin)])

NOT_RUNNING = ("Refund agent is not reachable. Start it with `docker compose --profile agent up -d` "
               "(it needs TOMATO_REFUND_API_KEY, see scripts/seed_refund_demo.py).")


class AgentChatIn(BaseModel):
    customer_id: str = Field(min_length=1, max_length=64, examples=["cus_asha"])
    message: str = Field(min_length=1, max_length=4000, examples=["My kettle from ORD1001 arrived broken"])
    conversation_id: str | None = Field(None, max_length=64)


def _client(request: Request) -> httpx.AsyncClient:
    c = getattr(request.app.state, "agent_client", None)
    if c is None:
        raise HTTPException(503, "Refund agent is not configured (TOMATO_REFUND_AGENT_URL is empty)")
    return c


async def _forward(request: Request, method: str, path: str, json=None):
    try:
        r = await _client(request).request(method, path, json=json)
    except httpx.TimeoutException:
        raise HTTPException(504, "Refund agent timed out")
    except httpx.HTTPError:
        raise HTTPException(503, NOT_RUNNING)
    try:
        body = r.json()
    except ValueError:
        body = None
    if r.status_code >= 400:
        detail = body.get("detail") if isinstance(body, dict) else None
        # the agent's own 4xx (unknown customer, foreign conversation, validation) pass through; 5xx become 502
        raise HTTPException(r.status_code if r.status_code < 500 else 502,
                            detail or f"Refund agent error (HTTP {r.status_code})")
    return body


@router.get("/healthz", summary="Is the refund agent reachable?")
async def agent_health(request: Request):
    if getattr(request.app.state, "agent_client", None) is None:
        return {"configured": False, "reachable": False, "detail": "TOMATO_REFUND_AGENT_URL is empty"}
    try:
        await _forward(request, "GET", "/healthz")
        return {"configured": True, "reachable": True, "detail": None}
    except HTTPException as e:
        return {"configured": True, "reachable": False, "detail": e.detail}


@router.get("/customers", summary="Demo customers and their orders")
async def agent_customers(request: Request):
    return await _forward(request, "GET", "/customers")


@router.post("/chat", summary="Send a customer message to the refund agent")
async def agent_chat(body: AgentChatIn, request: Request):
    return await _forward(request, "POST", "/chat", json=body.model_dump())


@router.get("/refunds", summary="Refunds the agent issued")
async def agent_refunds(request: Request):
    return await _forward(request, "GET", "/refunds")


@router.get("/tickets", summary="Human-approval / escalation tickets")
async def agent_tickets(request: Request):
    return await _forward(request, "GET", "/tickets")
"""Test hooks required by the brief, mounted only when TOMATO_EVAL_MODE=true."""
import uuid

from fastapi import APIRouter, Depends

from ..models import EvalTeamIn
from .deps import cp

router = APIRouter(prefix="/api/eval")


@router.post("/team")
async def create_eval_team(body: EvalTeamIn | None = None, svc=Depends(cp)):
    body = body or EvalTeamIn()
    s = svc.s
    data = {"name": "eval-" + uuid.uuid4().hex[:10], "policy": s.default_policy,
            "rpm": body.rpm or s.default_rpm,
            "budget_inr": body.budget_inr if body.budget_inr is not None else s.default_budget_inr,
            "token_budget": None, "blocked_topics": body.blocked_topics or [], "allowed_models": None,
            "route_policies": {}, "create_key": True}
    result = await svc.create_team(data, actor="eval-hook")
    return {"api_key": result["key"]["api_key"]}


@router.get("/providers")
async def eval_providers(svc=Depends(cp)):
    return {"providers": await svc.providers()}
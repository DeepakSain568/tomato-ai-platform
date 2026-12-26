"""Per-team monthly ₹ and token budgets.

Reserve-then-reconcile so concurrent requests cannot all slip under the limit:
  1. reserve an estimated cost atomically (INCRBYFLOAT); if that pushes spend over budget, undo and reject
  2. after the call, adjust by (actual - estimate) using the provider's real token counts
"""
import json
import time

from ..catalog import ModelSpec

DEFAULT_OUTPUT_ESTIMATE = 512


def month_key() -> str:
    return time.strftime("%Y%m", time.gmtime())


def estimate_prompt_tokens(req: dict) -> int:
    chars = len(json.dumps(req.get("messages", []))) + len(json.dumps(req.get("tools", [])))
    return chars // 4 + 4 * len(req.get("messages", []))


def estimate_cost(spec: ModelSpec, req: dict) -> float:
    out = req.get("max_tokens") or req.get("max_completion_tokens") or DEFAULT_OUTPUT_ESTIMATE
    return spec.cost_inr(estimate_prompt_tokens(req), int(out))


class Budget:
    TTL = 40 * 24 * 3600

    def __init__(self, store):
        self.store = store

    def _spend_key(self, team_id): return f"spend:{team_id}:{month_key()}"
    def _tok_key(self, team_id): return f"tokens:{team_id}:{month_key()}"

    async def reserve(self, team, amount: float) -> bool:
        new = await self.store.incrbyfloat(self._spend_key(team.id), amount, ttl=self.TTL)
        if new > team.budget_inr:
            await self.store.incrbyfloat(self._spend_key(team.id), -amount)
            return False
        return True

    async def tokens_exhausted(self, team) -> bool:
        if team.token_budget is None:
            return False
        used = await self.store.get(self._tok_key(team.id))
        return used is not None and float(used) >= team.token_budget

    async def reconcile(self, team, reserved: float, actual: float, tokens: int = 0) -> None:
        if actual != reserved:
            await self.store.incrbyfloat(self._spend_key(team.id), actual - reserved, ttl=self.TTL)
        if tokens:
            await self.store.incrbyfloat(self._tok_key(team.id), tokens, ttl=self.TTL)

    async def spent(self, team_id: str) -> float:
        v = await self.store.get(self._spend_key(team_id))
        return float(v) if v else 0.0
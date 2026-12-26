"""Turns (requested model, team policy) into an ordered list of candidate models.
Known model -> that model first, then policy order as fallbacks.
Unknown model (e.g. "auto") -> purely policy order."""
from ..catalog import ModelSpec
from ..teams import Team

POLICIES = {"cheapest", "fastest", "best_quality"}


def normalize_policy(p: str | None) -> str:
    p = (p or "cheapest").lower().replace("-", "_")
    return "best_quality" if p == "quality" else (p if p in POLICIES else "cheapest")


class Router:
    def __init__(self, catalog: list[ModelSpec], latency_stats):
        self.catalog = catalog
        self.latency = latency_stats

    def policy_for(self, team: Team, route: str | None) -> str:
        return normalize_policy(team.route_policies.get(route) if route and route in team.route_policies
                                else team.policy)

    async def candidates(self, requested: str | None, team: Team, route: str | None = None) -> tuple[str, list[ModelSpec]]:
        pool = [m for m in self.catalog if team.allowed_models is None or m.name in team.allowed_models]
        policy = self.policy_for(team, route)
        if policy == "cheapest":
            ordered = sorted(pool, key=lambda m: (m.inr_per_1m_input + m.inr_per_1m_output, -m.quality))
        elif policy == "best_quality":
            ordered = sorted(pool, key=lambda m: (-m.quality, m.inr_per_1m_input + m.inr_per_1m_output))
        else:
            lat = {m.name: await self.latency.get(m) for m in pool}
            ordered = sorted(pool, key=lambda m: lat[m.name])
        exact = next((m for m in pool if m.name == requested), None)
        if exact:
            ordered = [exact] + [m for m in ordered if m is not exact]
        return policy, ordered
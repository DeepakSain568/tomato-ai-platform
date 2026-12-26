"""Projects control-plane state into Redis in exactly the shape the gateway reads.

  team:{id}            JSON team config (absent when the team is disabled)
  apikey:{sha256}      JSON {"team_id","key_id","rpm"} (absent when revoked or team disabled)
  catalog:models       JSON list of enabled models
  config:version       bumped on every change -> gateways drop caches and reload within seconds
"""
import json

GATEWAY_TEAM_FIELDS = ("id", "name", "rpm", "budget_inr", "policy", "token_budget",
                       "blocked_topics", "allowed_models", "route_policies")
GATEWAY_MODEL_FIELDS = ("name", "provider", "inr_per_1m_input", "inr_per_1m_output",
                        "quality", "default_latency_ms")


class Projector:
    def __init__(self, kv):
        self.kv = kv

    async def team(self, team: dict, keys: list[dict]) -> None:
        if team.get("disabled"):
            await self.kv.delete(f"team:{team['id']}", *[f"apikey:{k['key_hash']}" for k in keys])
        else:
            await self.kv.set(f"team:{team['id']}", json.dumps({f: team.get(f) for f in GATEWAY_TEAM_FIELDS}))
            for k in keys:
                await self.key(k)
        await self.bump()

    async def key(self, key: dict, bump: bool = False) -> None:
        if key.get("revoked_at"):
            await self.kv.delete(f"apikey:{key['key_hash']}")
        else:
            await self.kv.set(f"apikey:{key['key_hash']}",
                              json.dumps({"team_id": key["team_id"], "key_id": key["id"], "rpm": key.get("rpm")}))
        if bump:
            await self.bump()

    async def catalog(self, models: list[dict]) -> None:
        enabled = [{f: m[f] for f in GATEWAY_MODEL_FIELDS} for m in models if m.get("enabled", True)]
        await self.kv.set("catalog:models", json.dumps(enabled))
        await self.bump()

    async def bump(self) -> None:
        await self.kv.incr("config:version", 10 * 365 * 86400)

    async def resync(self, repo) -> dict:
        """Rebuild every projection from Postgres (startup, or after a Redis flush)."""
        teams = await repo.list_teams()
        for t in teams:
            keys = await repo.list_keys(t["id"])
            if t.get("disabled"):
                await self.kv.delete(f"team:{t['id']}", *[f"apikey:{k['key_hash']}" for k in keys])
                continue
            await self.kv.set(f"team:{t['id']}", json.dumps({f: t.get(f) for f in GATEWAY_TEAM_FIELDS}))
            for k in keys:
                await self.key(k)
        await self.catalog(await repo.list_models())
        return {"teams": len(teams)}
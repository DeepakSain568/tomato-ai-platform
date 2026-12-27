"""Projects control-plane state into Redis in exactly the shape the gateway reads.

  team:{id}            JSON team config (absent when the team is disabled)
  apikey:{sha256}      JSON {"team_id","key_id","rpm"} (absent when revoked or team disabled)
  catalog:models       JSON list of enabled models
  prompt:{team}:{name}        JSON {"id", "name", "labels": {label: version}, "latest"}     (Phase 5)
  prompt:{team}:{name}:v{n}   JSON {"version", "messages", "model", "params", "response_format"}
  config:version       bumped on every change -> gateways drop caches and reload within seconds
"""
import json

from .prompts import gateway_head, gateway_version
from .repo.base import TEAM_DEFAULTS

GATEWAY_TEAM_FIELDS = ("id", "name", "rpm", "budget_inr", "policy", "token_budget",
                       "blocked_topics", "allowed_models", "route_policies",
                       "cache_enabled", "cache_ttl_s", "cache_threshold", "cache_epoch",
                       "shadow_enabled", "shadow_model", "shadow_sample_pct")
GATEWAY_MODEL_FIELDS = ("name", "provider", "inr_per_1m_input", "inr_per_1m_output",
                        "quality", "default_latency_ms")


def _gateway_team(team: dict) -> str:
    """Team JSON for the gateway; cache_* default for rows created before Phase 4."""
    return json.dumps({f: team.get(f, TEAM_DEFAULTS.get(f)) for f in GATEWAY_TEAM_FIELDS})


class Projector:
    def __init__(self, kv):
        self.kv = kv

    async def team(self, team: dict, keys: list[dict]) -> None:
        if team.get("disabled"):
            await self.kv.delete(f"team:{team['id']}", *[f"apikey:{k['key_hash']}" for k in keys])
        else:
            await self.kv.set(f"team:{team['id']}", _gateway_team(team))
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

    async def prompt(self, prompt: dict, versions: list[dict], labels: dict, bump: bool = True) -> None:
        """Versions are immutable, so re-writing them is idempotent; the head (labels/latest) changes."""
        base = f"prompt:{prompt['team_id']}:{prompt['name']}"
        for v in versions:
            await self.kv.set(f"{base}:v{v['version']}", json.dumps(gateway_version(v)))
        latest = max((v["version"] for v in versions), default=None)
        await self.kv.set(base, json.dumps(gateway_head(prompt, labels, latest)))
        if bump:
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
            await self.kv.set(f"team:{t['id']}", _gateway_team(t))
            for k in keys:
                await self.key(k)
        prompts = await repo.list_prompts()
        for pr in prompts:
            await self.prompt(pr, await repo.list_versions(pr["id"]), await repo.get_labels(pr["id"]), bump=False)
        await self.catalog(await repo.list_models())
        return {"teams": len(teams), "prompts": len(prompts)}

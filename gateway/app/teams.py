"""Teams and API keys as seen by the gateway.

The control plane (Postgres = source of truth) projects every team and key into Redis:
  team:{team_id}        -> JSON team config
  apikey:{sha256(key)}  -> JSON {"team_id", "key_id", "rpm"}   (plaintext keys are never stored)
The gateway reads only Redis, with a short in-process cache that is cleared whenever
`config:version` changes, so the hot path never touches Postgres.
"""
import dataclasses
import hashlib
import json
import secrets
import time
import uuid
from dataclasses import dataclass, field, asdict
from typing import Optional


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


@dataclass
class Team:
    id: str
    name: str
    rpm: int
    budget_inr: float
    policy: str = "cheapest"                      # cheapest | fastest | best_quality
    token_budget: Optional[int] = None            # monthly tokens; None = unlimited
    blocked_topics: list[str] = field(default_factory=list)
    allowed_models: Optional[list[str]] = None    # None = all catalog models
    route_policies: dict[str, str] = field(default_factory=dict)  # X-Tomato-Route -> policy
    cache_enabled: bool = False                   # response cache (exact + semantic), opt-in per team
    cache_ttl_s: int = 3600
    cache_threshold: float = 0.92                 # minimum cosine similarity for a semantic hit
    cache_epoch: int = 0                          # bumped by "Purge cache": old entries stop matching
    shadow_enabled: bool = False                  # Phase 6: mirror a sample of traffic to shadow_model
    shadow_model: Optional[str] = None
    shadow_sample_pct: float = 0.0                # 0-100

    @classmethod
    def from_json(cls, raw: str) -> "Team":
        data = json.loads(raw)
        known = {f.name for f in dataclasses.fields(cls)}
        defaults = {f.name: f.default for f in dataclasses.fields(cls)
                    if f.name.startswith(("cache_", "shadow_")) and f.name != "shadow_model"}
        # cache_*/shadow_* may be missing/null in older projections: fall back to defaults
        return cls(**{k: (defaults[k] if v is None and k in defaults else v)
                      for k, v in data.items() if k in known})


class TeamRegistry:
    def __init__(self, store, cache_ttl_s: float = 5.0):
        self.store = store
        self.cache_ttl_s = cache_ttl_s
        self._cache: dict[str, tuple[Optional[Team], float]] = {}

    def invalidate(self) -> None:
        self._cache.clear()

    async def create(self, team: Team, api_key: Optional[str] = None) -> str:
        """Dev/test helper (bootstrap teams). In deployment the control plane writes these keys."""
        api_key = api_key or "tmt_" + secrets.token_urlsafe(32)
        await self.store.set(f"team:{team.id}", json.dumps(asdict(team)))
        await self.store.set(f"apikey:{hash_key(api_key)}", json.dumps({"team_id": team.id, "key_id": None, "rpm": None}))
        return api_key

    async def resolve(self, api_key: str) -> Optional[Team]:
        h = hash_key(api_key)
        cached = self._cache.get(h)
        if cached and cached[1] > time.monotonic():
            return cached[0]
        team = await self._load(h)
        self._cache[h] = (team, time.monotonic() + self.cache_ttl_s)   # negative results cached too
        return team

    async def _load(self, h: str) -> Optional[Team]:
        raw_key = await self.store.get(f"apikey:{h}")
        if not raw_key:
            return None
        try:
            meta = json.loads(raw_key)
        except json.JSONDecodeError:
            meta = {"team_id": raw_key}
        if isinstance(meta, str):
            meta = {"team_id": meta}
        raw_team = await self.store.get(f"team:{meta['team_id']}")
        if not raw_team:
            return None
        team = Team.from_json(raw_team)
        if meta.get("rpm"):                       # per-key RPM override
            team = dataclasses.replace(team, rpm=int(meta["rpm"]))
        return team

    @staticmethod
    def new_id() -> str:
        return "team_" + uuid.uuid4().hex[:12]
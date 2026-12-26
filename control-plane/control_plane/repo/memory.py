import copy
import itertools
from datetime import datetime, timezone

from .base import SEED_MODELS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MemoryRepo:
    def __init__(self):
        self.teams: dict[str, dict] = {}
        self.keys: dict[str, dict] = {}
        self.models: dict[str, dict] = {}
        self.audit: list[dict] = []
        self._ids = itertools.count(1)

    async def init(self):
        if not self.models:
            for m in SEED_MODELS:
                self.models[m["name"]] = {**m, "updated_at": _now()}

    async def close(self):
        pass

    async def list_teams(self):
        return [copy.deepcopy(t) for t in sorted(self.teams.values(), key=lambda t: t["name"].lower())]

    async def get_team(self, team_id):
        return copy.deepcopy(self.teams.get(team_id))

    async def get_team_by_name(self, name):
        return next((copy.deepcopy(t) for t in self.teams.values() if t["name"].lower() == name.lower()), None)

    async def insert_team(self, team):
        row = {"disabled": False, "created_at": _now(), "updated_at": _now(), **copy.deepcopy(team)}
        self.teams[row["id"]] = row
        return copy.deepcopy(row)

    async def update_team(self, team_id, fields):
        if team_id not in self.teams:
            return None
        self.teams[team_id].update(copy.deepcopy(fields), updated_at=_now())
        return copy.deepcopy(self.teams[team_id])

    async def list_keys(self, team_id=None, active_only=False):
        rows = [k for k in self.keys.values()
                if (team_id is None or k["team_id"] == team_id) and (not active_only or k["revoked_at"] is None)]
        return [copy.deepcopy(k) for k in sorted(rows, key=lambda k: k["created_at"])]

    async def get_key(self, key_id):
        return copy.deepcopy(self.keys.get(key_id))

    async def insert_key(self, key):
        row = {"created_at": _now(), "revoked_at": None, **key}
        self.keys[row["id"]] = row
        return copy.deepcopy(row)

    async def revoke_key(self, key_id):
        k = self.keys.get(key_id)
        if k is None:
            return None
        if k["revoked_at"] is None:
            k["revoked_at"] = _now()
        return copy.deepcopy(k)

    async def list_models(self):
        return [copy.deepcopy(m) for m in sorted(self.models.values(), key=lambda m: m["name"])]

    async def upsert_model(self, model):
        self.models[model["name"]] = {**model, "updated_at": _now()}
        return copy.deepcopy(self.models[model["name"]])

    async def delete_model(self, name):
        return self.models.pop(name, None) is not None

    async def add_audit(self, actor, action, entity, entity_id, detail):
        self.audit.append({"id": next(self._ids), "at": _now(), "actor": actor, "action": action,
                           "entity": entity, "entity_id": entity_id, "detail": detail})

    async def list_audit(self, limit=100):
        return copy.deepcopy(list(reversed(self.audit))[:limit])
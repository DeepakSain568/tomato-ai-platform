"""Business logic: every write goes Postgres -> audit log -> Redis projection."""
import hashlib
import json
import secrets
import time
import uuid

from fastapi import HTTPException


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def month_key() -> str:
    return time.strftime("%Y%m", time.gmtime())


class ControlPlane:
    def __init__(self, repo, projector, kv, settings):
        self.repo, self.proj, self.kv, self.s = repo, projector, kv, settings

    # ---------- teams
    async def _check_models(self, names):
        if names is None:
            return
        known = {m["name"] for m in await self.repo.list_models()}
        unknown = sorted(set(names) - known)
        if unknown:
            raise HTTPException(422, f"Unknown models: {', '.join(unknown)}")

    async def create_team(self, data: dict, actor: str) -> dict:
        create_key = data.pop("create_key", True)
        if await self.repo.get_team_by_name(data["name"]):
            raise HTTPException(409, f"Team '{data['name']}' already exists")
        await self._check_models(data.get("allowed_models"))
        team = await self.repo.insert_team({"id": "team_" + uuid.uuid4().hex[:12], **data})
        await self.repo.add_audit(actor, "create", "team", team["id"], data)
        result = {"team": team}
        if create_key:
            result["key"] = await self.create_key(team["id"], {"label": "default"}, actor, project=False)
        await self.proj.team(team, await self.repo.list_keys(team["id"]))
        return result

    async def update_team(self, team_id: str, changes: dict, actor: str) -> dict:
        before = await self.get_team(team_id)
        if "name" in changes:
            other = await self.repo.get_team_by_name(changes["name"])
            if other and other["id"] != team_id:
                raise HTTPException(409, f"Team '{changes['name']}' already exists")
        await self._check_models(changes.get("allowed_models"))
        team = await self.repo.update_team(team_id, changes)
        diff = {k: {"from": before.get(k), "to": v} for k, v in changes.items() if before.get(k) != v}
        await self.repo.add_audit(actor, "update", "team", team_id, diff)
        await self.proj.team(team, await self.repo.list_keys(team_id))
        return team

    async def get_team(self, team_id: str) -> dict:
        team = await self.repo.get_team(team_id)
        if team is None:
            raise HTTPException(404, "Team not found")
        return team

    async def usage(self, team: dict) -> dict:
        spent = await self.kv.get(f"spend:{team['id']}:{month_key()}")
        tokens = await self.kv.get(f"tokens:{team['id']}:{month_key()}")
        spent = max(float(spent), 0.0) if spent else 0.0
        return {"month": month_key(), "spent_inr": round(spent, 4), "tokens": int(float(tokens)) if tokens else 0,
                "budget_inr": team["budget_inr"], "token_budget": team.get("token_budget"),
                "budget_used_pct": round(100 * spent / team["budget_inr"], 2) if team["budget_inr"] else None}

    # ---------- keys
    async def create_key(self, team_id: str, data: dict, actor: str, project: bool = True) -> dict:
        team = await self.get_team(team_id)
        plaintext = "tmt_" + secrets.token_urlsafe(32)
        row = await self.repo.insert_key({"id": "key_" + uuid.uuid4().hex[:12], "team_id": team_id,
                                          "key_hash": hash_key(plaintext), "prefix": plaintext[:10],
                                          "label": data.get("label"), "rpm": data.get("rpm")})
        await self.repo.add_audit(actor, "create", "api_key", row["id"], {"team_id": team_id, **data})
        if project and not team.get("disabled"):
            await self.proj.key(row, bump=True)
        return {**public_key(row), "api_key": plaintext}   # plaintext returned exactly once

    async def revoke_key(self, key_id: str, actor: str) -> dict:
        row = await self.repo.revoke_key(key_id)
        if row is None:
            raise HTTPException(404, "Key not found")
        await self.repo.add_audit(actor, "revoke", "api_key", key_id, {"team_id": row["team_id"]})
        await self.proj.key(row, bump=True)
        return public_key(row)

    # ---------- models
    async def upsert_model(self, name: str, data: dict, actor: str) -> dict:
        row = await self.repo.upsert_model({"name": name, **data})
        await self.repo.add_audit(actor, "upsert", "model", name, data)
        await self.proj.catalog(await self.repo.list_models())
        return row

    async def delete_model(self, name: str, actor: str) -> None:
        if not await self.repo.delete_model(name):
            raise HTTPException(404, "Model not found")
        await self.repo.add_audit(actor, "delete", "model", name, {})
        await self.proj.catalog(await self.repo.list_models())

    # ---------- providers (published by the gateway; circuit state from shared Redis)
    async def providers(self) -> list[str]:
        raw = await self.kv.get("tomato:providers")
        if raw:
            return json.loads(raw)
        return sorted(p.strip() for p in self.s.fallback_providers.split(",") if p.strip())

    async def provider_status(self) -> list[dict]:
        out = []
        for p in await self.providers():
            open_until = await self.kv.get(f"cb:{p}:open_until")
            state = "closed" if open_until is None else ("open" if time.time() < float(open_until) else "half_open")
            out.append({"provider": p, "circuit": state,
                        "open_until": float(open_until) if open_until else None})
        return out


def public_key(row: dict) -> dict:
    return {k: row.get(k) for k in ("id", "team_id", "prefix", "label", "rpm", "created_at", "revoked_at")}
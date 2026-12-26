"""Postgres repository (asyncpg, plain SQL). JSONB columns are passed as JSON text."""
import json
from decimal import Decimal
from pathlib import Path
from typing import Optional

import asyncpg

from .base import SEED_MODELS

SCHEMA = (Path(__file__).resolve().parent.parent / "schema.sql").read_text()
TEAM_JSON = ("blocked_topics", "allowed_models", "route_policies")
TEAM_COLS = ("name", "policy", "rpm", "budget_inr", "token_budget", "blocked_topics",
             "allowed_models", "route_policies", "disabled")


def _row(r: Optional[asyncpg.Record]) -> Optional[dict]:
    if r is None:
        return None
    d = dict(r)
    for k, v in d.items():
        if isinstance(v, Decimal):
            d[k] = float(v)
        elif hasattr(v, "isoformat"):
            d[k] = v.isoformat()
        elif k in TEAM_JSON + ("detail",) and isinstance(v, str):
            d[k] = json.loads(v)
    return d


def _param(col: str, value):
    return json.dumps(value) if col in TEAM_JSON and value is not None else value


class PostgresRepo:
    def __init__(self, dsn: str):
        self.dsn = dsn
        self.pool: Optional[asyncpg.Pool] = None

    async def init(self):
        self.pool = await asyncpg.create_pool(self.dsn, min_size=1, max_size=10)
        async with self.pool.acquire() as c:
            async with c.transaction():
                await c.execute("SELECT pg_advisory_xact_lock(424242)")   # one migrator at a time
                await c.execute(SCHEMA)
                if await c.fetchval("SELECT count(*) FROM models") == 0:
                    for m in SEED_MODELS:
                        await c.execute(
                            "INSERT INTO models (name, provider, inr_per_1m_input, inr_per_1m_output, quality,"
                            " default_latency_ms, enabled) VALUES ($1,$2,$3,$4,$5,$6,$7)",
                            m["name"], m["provider"], m["inr_per_1m_input"], m["inr_per_1m_output"],
                            m["quality"], m["default_latency_ms"], m["enabled"])

    async def close(self):
        if self.pool:
            await self.pool.close()

    # ---- teams
    async def list_teams(self):
        return [_row(r) for r in await self.pool.fetch("SELECT * FROM teams ORDER BY lower(name)")]

    async def get_team(self, team_id):
        return _row(await self.pool.fetchrow("SELECT * FROM teams WHERE id=$1", team_id))

    async def get_team_by_name(self, name):
        return _row(await self.pool.fetchrow("SELECT * FROM teams WHERE lower(name)=lower($1)", name))

    async def insert_team(self, team):
        cols = ["id"] + [c for c in TEAM_COLS if c in team]
        vals = [team["id"]] + [_param(c, team[c]) for c in cols[1:]]
        ph = ", ".join(f"${i}::jsonb" if c in TEAM_JSON else f"${i}" for i, c in enumerate(cols, 1))
        sql = f"INSERT INTO teams ({', '.join(cols)}) VALUES ({ph}) RETURNING *"
        return _row(await self.pool.fetchrow(sql, *vals))

    async def update_team(self, team_id, fields):
        cols = [c for c in TEAM_COLS if c in fields]
        if not cols:
            return await self.get_team(team_id)
        sets = ", ".join(f"{c} = ${i}::jsonb" if c in TEAM_JSON else f"{c} = ${i}" for i, c in enumerate(cols, 2))
        sql = f"UPDATE teams SET {sets}, updated_at = now() WHERE id = $1 RETURNING *"
        return _row(await self.pool.fetchrow(sql, team_id, *[_param(c, fields[c]) for c in cols]))

    # ---- keys
    async def list_keys(self, team_id=None, active_only=False):
        sql = "SELECT * FROM api_keys WHERE ($1::text IS NULL OR team_id = $1)"
        if active_only:
            sql += " AND revoked_at IS NULL"
        return [_row(r) for r in await self.pool.fetch(sql + " ORDER BY created_at", team_id)]

    async def get_key(self, key_id):
        return _row(await self.pool.fetchrow("SELECT * FROM api_keys WHERE id=$1", key_id))

    async def insert_key(self, key):
        return _row(await self.pool.fetchrow(
            "INSERT INTO api_keys (id, team_id, key_hash, prefix, label, rpm) VALUES ($1,$2,$3,$4,$5,$6) RETURNING *",
            key["id"], key["team_id"], key["key_hash"], key["prefix"], key.get("label"), key.get("rpm")))

    async def revoke_key(self, key_id):
        return _row(await self.pool.fetchrow(
            "UPDATE api_keys SET revoked_at = COALESCE(revoked_at, now()) WHERE id=$1 RETURNING *", key_id))

    # ---- models
    async def list_models(self):
        return [_row(r) for r in await self.pool.fetch("SELECT * FROM models ORDER BY name")]

    async def upsert_model(self, m):
        return _row(await self.pool.fetchrow(
            """INSERT INTO models (name, provider, inr_per_1m_input, inr_per_1m_output, quality, default_latency_ms, enabled)
               VALUES ($1,$2,$3,$4,$5,$6,$7)
               ON CONFLICT (name) DO UPDATE SET provider=EXCLUDED.provider,
                 inr_per_1m_input=EXCLUDED.inr_per_1m_input, inr_per_1m_output=EXCLUDED.inr_per_1m_output,
                 quality=EXCLUDED.quality, default_latency_ms=EXCLUDED.default_latency_ms,
                 enabled=EXCLUDED.enabled, updated_at=now()
               RETURNING *""",
            m["name"], m["provider"], m["inr_per_1m_input"], m["inr_per_1m_output"], m["quality"],
            m["default_latency_ms"], m["enabled"]))

    async def delete_model(self, name):
        return (await self.pool.execute("DELETE FROM models WHERE name=$1", name)) == "DELETE 1"

    # ---- audit
    async def add_audit(self, actor, action, entity, entity_id, detail):
        await self.pool.execute(
            "INSERT INTO audit_log (actor, action, entity, entity_id, detail) VALUES ($1,$2,$3,$4,$5::jsonb)",
            actor, action, entity, entity_id, json.dumps(detail, default=str))

    async def list_audit(self, limit=100):
        return [_row(r) for r in await self.pool.fetch("SELECT * FROM audit_log ORDER BY at DESC LIMIT $1", limit)]

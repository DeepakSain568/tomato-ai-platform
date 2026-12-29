"""Postgres repository (asyncpg, plain SQL). JSONB columns are passed as JSON text."""
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

import asyncpg

from .. import traces as tr
from .base import SEED_MODELS

SCHEMA = (Path(__file__).resolve().parent.parent / "schema.sql").read_text()
TEAM_JSON = ("blocked_topics", "allowed_models", "route_policies")
TEAM_COLS = ("name", "policy", "rpm", "budget_inr", "token_budget", "blocked_topics",
             "allowed_models", "route_policies", "disabled",
             "cache_enabled", "cache_ttl_s", "cache_threshold", "cache_epoch",
             "shadow_enabled", "shadow_model", "shadow_sample_pct")
JSON_COLS = set(TEAM_JSON) | {"detail", "messages", "params", "response_format", "variables", "cases", "summary",
                              "checks"}
RUN_UPDATE_COLS = ("status", "summary", "error", "started_at", "finished_at")


def _row(r: Optional[asyncpg.Record]) -> Optional[dict]:
    if r is None:
        return None
    d = dict(r)
    for k, v in d.items():
        if isinstance(v, Decimal):
            d[k] = float(v)
        elif hasattr(v, "isoformat"):
            d[k] = v.isoformat()
        elif k in JSON_COLS and isinstance(v, str):
            d[k] = json.loads(v)
    return d


def _param(col: str, value):
    return json.dumps(value) if col in TEAM_JSON and value is not None else value


def _j(v):
    """Python value -> JSONB parameter text (None stays SQL NULL)."""
    return None if v is None else json.dumps(v, default=str)


def _dt(v):
    return datetime.fromisoformat(v) if isinstance(v, str) else v


class _PromptsMixin:
    # ---- prompts (Phase 5)
    async def list_prompts(self, team_id=None):
        return [_row(r) for r in await self.pool.fetch(
            "SELECT * FROM prompts WHERE ($1::text IS NULL OR team_id = $1) ORDER BY team_id, name", team_id)]

    async def get_prompt(self, prompt_id):
        return _row(await self.pool.fetchrow("SELECT * FROM prompts WHERE id = $1", prompt_id))

    async def get_prompt_by_name(self, team_id, name):
        return _row(await self.pool.fetchrow("SELECT * FROM prompts WHERE team_id = $1 AND name = $2", team_id, name))

    async def insert_prompt(self, row):
        return _row(await self.pool.fetchrow(
            "INSERT INTO prompts (id, team_id, name, description) VALUES ($1,$2,$3,$4) RETURNING *",
            row["id"], row["team_id"], row["name"], row.get("description")))

    async def update_prompt(self, prompt_id, fields):
        if "description" not in fields:
            return await self.get_prompt(prompt_id)
        return _row(await self.pool.fetchrow(
            "UPDATE prompts SET description = $2, updated_at = now() WHERE id = $1 RETURNING *",
            prompt_id, fields["description"]))

    async def list_versions(self, prompt_id):
        return [_row(r) for r in await self.pool.fetch(
            "SELECT * FROM prompt_versions WHERE prompt_id = $1 ORDER BY version DESC", prompt_id)]

    async def get_version(self, prompt_id, version):
        return _row(await self.pool.fetchrow(
            "SELECT * FROM prompt_versions WHERE prompt_id = $1 AND version = $2", prompt_id, version))

    async def add_version(self, prompt_id, data):
        async with self.pool.acquire() as c:
            async with c.transaction():
                await c.execute("SELECT 1 FROM prompts WHERE id = $1 FOR UPDATE", prompt_id)   # serialise numbering
                n = await c.fetchval(
                    "SELECT COALESCE(max(version), 0) + 1 FROM prompt_versions WHERE prompt_id = $1", prompt_id)
                row = await c.fetchrow(
                    """INSERT INTO prompt_versions (prompt_id, version, messages, model, params, response_format,
                                                    variables, note, created_by)
                       VALUES ($1, $2, $3::jsonb, $4, $5::jsonb, $6::jsonb, $7::jsonb, $8, $9) RETURNING *""",
                    prompt_id, n, _j(data["messages"]), data.get("model"), _j(data.get("params") or {}),
                    _j(data.get("response_format")), _j(data.get("variables") or []), data.get("note"),
                    data["created_by"])
                await c.execute("UPDATE prompts SET updated_at = now() WHERE id = $1", prompt_id)
        return _row(row)

    async def get_labels(self, prompt_id):
        rows = await self.pool.fetch("SELECT label, version FROM prompt_labels WHERE prompt_id = $1", prompt_id)
        return {r["label"]: r["version"] for r in rows}

    async def set_label(self, prompt_id, label, version):
        await self.pool.execute(
            """INSERT INTO prompt_labels (prompt_id, label, version) VALUES ($1, $2, $3)
               ON CONFLICT (prompt_id, label) DO UPDATE SET version = EXCLUDED.version, updated_at = now()""",
            prompt_id, label, version)

    async def delete_label(self, prompt_id, label):
        res = await self.pool.execute("DELETE FROM prompt_labels WHERE prompt_id = $1 AND label = $2", prompt_id, label)
        return res == "DELETE 1"

    # ---- eval datasets / runs (Phase 5)
    async def list_datasets(self, team_id=None):
        return [_row(r) for r in await self.pool.fetch(
            "SELECT * FROM eval_datasets WHERE ($1::text IS NULL OR team_id = $1) ORDER BY team_id, name", team_id)]

    async def get_dataset(self, dataset_id):
        return _row(await self.pool.fetchrow("SELECT * FROM eval_datasets WHERE id = $1", dataset_id))

    async def get_dataset_by_name(self, team_id, name):
        return _row(await self.pool.fetchrow(
            "SELECT * FROM eval_datasets WHERE team_id = $1 AND name = $2", team_id, name))

    async def insert_dataset(self, row):
        return _row(await self.pool.fetchrow(
            "INSERT INTO eval_datasets (id, team_id, name, description, cases) VALUES ($1,$2,$3,$4,$5::jsonb) RETURNING *",
            row["id"], row["team_id"], row["name"], row.get("description"), _j(row["cases"])))

    async def update_dataset(self, dataset_id, fields):
        cur = await self.get_dataset(dataset_id)
        if cur is None:
            return None
        return _row(await self.pool.fetchrow(
            "UPDATE eval_datasets SET description = $2, cases = $3::jsonb, updated_at = now() WHERE id = $1 RETURNING *",
            dataset_id, fields.get("description", cur["description"]), _j(fields.get("cases", cur["cases"]))))

    async def delete_dataset(self, dataset_id):
        return (await self.pool.execute("DELETE FROM eval_datasets WHERE id = $1", dataset_id)) == "DELETE 1"

    async def insert_run(self, row):
        return _row(await self.pool.fetchrow(
            """INSERT INTO eval_runs (id, team_id, prompt_id, prompt_name, prompt_version, dataset_id, dataset_name,
                                      model, concurrency, status, created_by)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) RETURNING *""",
            row["id"], row["team_id"], row["prompt_id"], row["prompt_name"], row["prompt_version"], row["dataset_id"],
            row["dataset_name"], row.get("model"), row["concurrency"], row["status"], row["created_by"]))

    async def update_run(self, run_id, fields):
        cols = [c for c in RUN_UPDATE_COLS if c in fields]
        if not cols:
            return await self.get_run(run_id)
        sets = ", ".join(f"{c} = ${i}::jsonb" if c == "summary" else f"{c} = ${i}" for i, c in enumerate(cols, 2))
        vals = [_j(fields[c]) if c == "summary" else( _dt(fields[c])  if c.endswith("_at") else fields[c]) for c in cols]
        return _row(await self.pool.fetchrow(f"UPDATE eval_runs SET {sets} WHERE id = $1 RETURNING *", run_id, *vals))

    async def get_run(self, run_id):
        return _row(await self.pool.fetchrow("SELECT * FROM eval_runs WHERE id = $1", run_id))

    async def list_runs(self, f, limit=50):
        args, cond = [], []
        for col in ("team_id", "prompt_id", "dataset_id", "status", "prompt_version"):
            if f.get(col) is not None:
                args.append(f[col])
                cond.append(f"{col} = ${len(args)}")
        args.append(limit)
        where = (" WHERE " + " AND ".join(cond)) if cond else ""
        return [_row(r) for r in await self.pool.fetch(
            f"SELECT * FROM eval_runs{where} ORDER BY created_at DESC LIMIT ${len(args)}", *args)]

    async def insert_result(self, row):
        await self.pool.execute(
            """INSERT INTO eval_results (run_id, case_id, idx, passed, score, http_status, output, checks, latency_ms,
                                         cost_inr, tokens, trace_id, error)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9,$10,$11,$12,$13)
               ON CONFLICT (run_id, case_id) DO UPDATE SET passed = EXCLUDED.passed, score = EXCLUDED.score,
                 http_status = EXCLUDED.http_status, output = EXCLUDED.output, checks = EXCLUDED.checks,
                 latency_ms = EXCLUDED.latency_ms, cost_inr = EXCLUDED.cost_inr, tokens = EXCLUDED.tokens,
                 trace_id = EXCLUDED.trace_id, error = EXCLUDED.error""",
            row["run_id"], row["case_id"], row["idx"], row["passed"], float(row["score"]), row.get("http_status"),
            row.get("output"), _j(row.get("checks") or []), row.get("latency_ms"), float(row.get("cost_inr") or 0),
            int(row.get("tokens") or 0), row.get("trace_id"), row.get("error"))

    async def list_results(self, run_id):
        return [_row(r) for r in await self.pool.fetch(
            "SELECT * FROM eval_results WHERE run_id = $1 ORDER BY idx", run_id)]

    async def fail_interrupted_runs(self):
        res = await self.pool.execute(
            """UPDATE eval_runs SET status = 'failed', error = 'interrupted: control plane restarted',
                      finished_at = now() WHERE status IN ('queued', 'running')""")
        return int(res.split()[-1])


class PostgresRepo(_PromptsMixin):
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

    # ---- traces (Phase 4)
    async def insert_traces(self, rows):
        if not rows:
            return
        cols = tr.COLUMNS
        ph = ", ".join(f"${i}::jsonb" if c == "detail" else f"${i}" for i, c in enumerate(cols, 1))
        sql = f"INSERT INTO traces ({', '.join(cols)}) VALUES ({ph}) ON CONFLICT (trace_id) DO NOTHING"
        args = [[_ts(r["ts"]) if c == "ts" else json.dumps(r["detail"], default=str) if c == "detail" else r[c]
                 for c in cols] for r in rows]
        async with self.pool.acquire() as c:
            async with c.transaction():
                await c.executemany(sql, args)

    @staticmethod
    def _where(f: dict, args: list) -> str:
        cond = []
        for col in ("team_id", "status", "provider", "model", "cache_hit", "source", "shadow_of", "prompt_name"):
            if f.get(col) is not None:
                args.append(f[col])
                cond.append(f"{col} = ${len(args)}")
        if f.get("since") is not None:
            args.append(_ts(f["since"]))
            cond.append(f"ts >= ${len(args)}")
        if f.get("before") is not None:
            args.append(_ts(f["before"]))
            cond.append(f"ts < ${len(args)}")
        return (" WHERE " + " AND ".join(cond)) if cond else ""

    async def list_traces(self, f, limit=50):
        args: list = []
        where = self._where(f, args)
        args.append(limit)
        sql = f"SELECT {', '.join(tr.SUMMARY_COLUMNS)} FROM traces{where} ORDER BY ts DESC LIMIT ${len(args)}"
        return [_trace(r) for r in await self.pool.fetch(sql, *args)]

    async def get_trace(self, trace_id):
        r = await self.pool.fetchrow("SELECT * FROM traces WHERE trace_id = $1", trace_id)
        return _trace(r) if r else None

    async def trace_stats(self, since, until, bucket_s, team_id):
        # $1 since, $2 until, $3 team (nullable). Definitions: see control_plane/traces.py
        base = ("FROM traces WHERE ts >= $1 AND ts < $2 AND ($3::text IS NULL OR team_id = $3)"
                " AND source <> 'shadow'")
        a = (_ts(since), _ts(until), team_id)
        err = "(http_status >= 500 OR status = 'stream_error')"
        agg = f"""count(*) AS requests,
                  count(*) FILTER (WHERE status = 'success') AS success,
                  count(*) FILTER (WHERE {err}) AS errors,
                  count(*) FILTER (WHERE http_status BETWEEN 400 AND 499) AS rejected,
                  count(*) FILTER (WHERE cache_hit) AS cache_hits,
                  count(*) FILTER (WHERE fallback) AS fallbacks,
                  COALESCE(sum(prompt_tokens + completion_tokens), 0) AS tokens,
                  COALESCE(sum(cost_inr), 0) AS cost_inr,
                  COALESCE(sum(cost_saved_inr), 0) AS cost_saved_inr"""
        p95 = "percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'success')"
        totals = await self.pool.fetchrow(f"""
            SELECT {agg},
              percentile_cont(0.5)  WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'success') AS p50_latency_ms,
              {p95} AS p95_latency_ms,
              percentile_cont(0.99) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'success') AS p99_latency_ms,
              percentile_cont(0.5)  WITHIN GROUP (ORDER BY overhead_ms)
                  FILTER (WHERE status = 'success' AND NOT cache_hit) AS p50_overhead_ms,
              percentile_cont(0.95) WITHIN GROUP (ORDER BY overhead_ms)
                  FILTER (WHERE status = 'success' AND NOT cache_hit) AS p95_overhead_ms
            {base}""", *a)
        series = await self.pool.fetch(f"""
            SELECT (floor(extract(epoch FROM ts) / $4::int)::bigint * $4::int) AS bucket, {agg},
                   {p95} AS p95_latency_ms
            {base} GROUP BY 1 ORDER BY 1""", *a, int(bucket_s))
        by_model = await self.pool.fetch(f"""
            SELECT provider, model, {agg}, {p95} AS p95_latency_ms
            {base} AND model IS NOT NULL GROUP BY provider, model""", *a)
        by_team = await self.pool.fetch(f"SELECT team_id, {agg} {base} GROUP BY team_id", *a)
        by_status = await self.pool.fetch(f"SELECT status, count(*) AS count {base} GROUP BY status", *a)
        return {"totals": _plain(totals), "series": [_plain(r) for r in series],
                "by_model": [_plain(r) for r in by_model], "by_team": [_plain(r) for r in by_team],
                "by_status": [_plain(r) for r in by_status]}

    async def shadow_report(self, since, until, team_id):
        ok = "FILTER (WHERE status = 'success')"
        jm = "FILTER (WHERE status = 'success' AND jsonb_typeof(detail->'json_match') = 'boolean')"
        rows = await self.pool.fetch(f"""
            SELECT detail->'primary'->>'model' AS primary_model, model AS shadow_model,
              count(*) AS samples,
              count(*) {ok} AS shadow_success,
              avg((detail->>'similarity')::float8) {ok} AS avg_similarity,
              avg(CASE WHEN (detail->>'exact_match')::boolean THEN 1.0 ELSE 0.0 END) {ok} AS exact_match_rate,
              avg(CASE WHEN (detail->>'json_match')::boolean THEN 1.0 ELSE 0.0 END) {jm} AS json_match_rate,
              count(*) {jm} AS json_compared,
              percentile_cont(0.5)  WITHIN GROUP (ORDER BY provider_ms) {ok} AS shadow_p50_ms,
              percentile_cont(0.95) WITHIN GROUP (ORDER BY provider_ms) {ok} AS shadow_p95_ms,
              percentile_cont(0.5)  WITHIN GROUP (ORDER BY (detail->'primary'->>'provider_ms')::float8) AS primary_p50_ms,
              percentile_cont(0.95) WITHIN GROUP (ORDER BY (detail->'primary'->>'provider_ms')::float8) AS primary_p95_ms,
              avg(cost_inr) {ok} AS shadow_avg_cost_inr,
              avg((detail->'primary'->>'cost_inr')::float8) AS primary_avg_cost_inr,
              COALESCE(sum(cost_inr), 0) AS shadow_cost_inr
            FROM traces
            WHERE source = 'shadow' AND ts >= $1 AND ts < $2 AND ($3::text IS NULL OR team_id = $3)
            GROUP BY 1, 2""", _ts(since), _ts(until), team_id)
        return [_plain(r) for r in rows]

    async def prune_traces(self, before):
        res = await self.pool.execute("DELETE FROM traces WHERE ts < $1", _ts(before))
        return int(res.split()[-1])


def _ts(epoch: float) -> datetime:
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc)


def _plain(r) -> dict:
    return {k: (float(v) if isinstance(v, Decimal) else v) for k, v in dict(r).items()}


def _trace(r) -> dict:
    d = dict(r)
    d["ts"] = d["ts"].isoformat()
    if isinstance(d.get("detail"), str):
        d["detail"] = json.loads(d["detail"])
    return d

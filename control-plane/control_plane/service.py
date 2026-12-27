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
        self.runner = None                     # EvalRunner, attached by main.create_app

    # ---------- teams
    async def _check_models(self, names):
        if names is None:
            return
        known = {m["name"] for m in await self.repo.list_models()}
        unknown = sorted(set(names) - known)
        if unknown:
            raise HTTPException(422, f"Unknown models: {', '.join(unknown)}")

    async def _check_shadow(self, t: dict):
        if t.get("shadow_model"):
            await self._check_models([t["shadow_model"]])
        if t.get("shadow_enabled") and not t.get("shadow_model"):
            raise HTTPException(422, "Shadow traffic needs a shadow model")

    async def create_team(self, data: dict, actor: str) -> dict:
        create_key = data.pop("create_key", True)
        if await self.repo.get_team_by_name(data["name"]):
            raise HTTPException(409, f"Team '{data['name']}' already exists")
        await self._check_models(data.get("allowed_models"))
        await self._check_shadow(data)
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
        await self._check_shadow({**before, **changes})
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

    async def purge_cache(self, team_id: str, actor: str) -> dict:
        """Bumps the team's cache epoch: every existing cache entry stops matching immediately
        (it is part of the cache scope); old entries then expire by TTL."""
        team = await self.get_team(team_id)
        epoch = int(team.get("cache_epoch") or 0) + 1
        team = await self.repo.update_team(team_id, {"cache_epoch": epoch})
        await self.repo.add_audit(actor, "purge_cache", "team", team_id, {"cache_epoch": epoch})
        await self.proj.team(team, await self.repo.list_keys(team_id))
        return {"team_id": team_id, "cache_epoch": epoch}

    # ---------- observability
    async def stats(self, window: str, team_id: str | None) -> dict:
        from .traces import WINDOWS, shape_stats
        if window not in WINDOWS:
            raise HTTPException(422, f"window must be one of {', '.join(WINDOWS)}")
        span, bucket = WINDOWS[window]
        until = time.time()
        since = until - span
        out = shape_stats(await self.repo.trace_stats(since, until + 1, bucket, team_id), since, until, bucket)
        names = {t["id"]: t["name"] for t in await self.repo.list_teams()}
        for t in out["by_team"]:
            t["team_name"] = names.get(t["team_id"])
        out["window"], out["team_id"] = window, team_id
        return out

    async def pipeline(self) -> dict:
        beat = await self.kv.get("tomato:trace_worker:heartbeat")
        worker = json.loads(beat) if beat else None
        if worker:
            worker["age_s"] = round(time.time() - worker["ts"], 1)
        stream = None
        if hasattr(self.kv, "stream_info"):
            try:
                stream = await self.kv.stream_info(self.s.trace_stream, self.s.trace_group)
            except Exception as e:  # noqa: BLE001
                stream = {"error": type(e).__name__}
        return {"worker": worker, "worker_alive": bool(worker and worker["age_s"] < 30), "stream": stream}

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

    # ---------- prompt registry (Phase 5)
    async def get_prompt(self, prompt_id: str) -> dict:
        p = await self.repo.get_prompt(prompt_id)
        if p is None:
            raise HTTPException(404, "Prompt not found")
        return p

    async def prompt_view(self, p: dict, with_versions: bool = False) -> dict:
        versions = await self.repo.list_versions(p["id"])
        out = {**p, "labels": await self.repo.get_labels(p["id"]),
               "latest_version": versions[0]["version"] if versions else None, "version_count": len(versions)}
        if with_versions:
            out["versions"] = versions
            latest_runs = {}
            for r in await self.repo.list_runs({"prompt_id": p["id"]}, limit=200):
                latest_runs.setdefault(r["prompt_version"], r)          # newest first
            out["latest_runs"] = {str(k): _run_brief(v) for k, v in latest_runs.items()}
        return out

    async def _project_prompt(self, p: dict) -> None:
        await self.proj.prompt(p, await self.repo.list_versions(p["id"]), await self.repo.get_labels(p["id"]))

    async def create_prompt(self, data: dict, actor: str) -> dict:
        await self.get_team(data["team_id"])
        if await self.repo.get_prompt_by_name(data["team_id"], data["name"]):
            raise HTTPException(409, f"Prompt '{data['name']}' already exists for this team")
        first = data.pop("version", None)
        p = await self.repo.insert_prompt({"id": "prm_" + uuid.uuid4().hex[:12], **data})
        await self.repo.add_audit(actor, "create", "prompt", p["id"], data)
        if first:
            await self._add_version(p, first, actor)
        await self._project_prompt(p)
        return await self.prompt_view(p, with_versions=True)

    async def update_prompt(self, prompt_id: str, changes: dict, actor: str) -> dict:
        await self.get_prompt(prompt_id)
        p = await self.repo.update_prompt(prompt_id, changes)
        await self.repo.add_audit(actor, "update", "prompt", prompt_id, changes)
        return await self.prompt_view(p, with_versions=True)

    async def _add_version(self, p: dict, data: dict, actor: str) -> dict:
        from .prompts import variable_names
        if data.get("model"):
            await self._check_models([data["model"]])
        row = await self.repo.add_version(p["id"], {**data, "variables": variable_names(data["messages"]),
                                                     "created_by": actor})
        await self.repo.add_audit(actor, "create", "prompt_version", p["id"],
                                  {"version": row["version"], "note": data.get("note")})
        return row

    async def add_prompt_version(self, prompt_id: str, data: dict, actor: str) -> dict:
        p = await self.get_prompt(prompt_id)
        row = await self._add_version(p, data, actor)
        await self._project_prompt(p)
        return row

    async def set_label(self, prompt_id: str, label: str, version: int, force: bool, actor: str) -> dict:
        p = await self.get_prompt(prompt_id)
        if label == "latest":
            raise HTTPException(422, "'latest' is implicit and cannot be set")
        if await self.repo.get_version(prompt_id, version) is None:
            raise HTTPException(404, f"Version {version} not found")
        if label == "production" and not force:
            runs = await self.repo.list_runs({"prompt_id": prompt_id, "prompt_version": version,
                                              "status": "completed"}, limit=1)
            if not runs:
                raise HTTPException(409, f"Version {version} has no completed eval run. Run an eval first, "
                                         "or promote with force=true.")
        before = (await self.repo.get_labels(prompt_id)).get(label)
        await self.repo.set_label(prompt_id, label, version)
        await self.repo.add_audit(actor, "set_label", "prompt", prompt_id,
                                  {"label": label, "from": before, "to": version, "forced": force})
        await self._project_prompt(p)
        return await self.prompt_view(p, with_versions=True)

    async def delete_label(self, prompt_id: str, label: str, actor: str) -> dict:
        p = await self.get_prompt(prompt_id)
        if not await self.repo.delete_label(prompt_id, label):
            raise HTTPException(404, f"Label '{label}' not found")
        await self.repo.add_audit(actor, "delete_label", "prompt", prompt_id, {"label": label})
        await self._project_prompt(p)
        return await self.prompt_view(p, with_versions=True)

    async def render_prompt(self, prompt_id: str, version: int, variables: dict) -> dict:
        from .prompts import render
        await self.get_prompt(prompt_id)
        v = await self.repo.get_version(prompt_id, version)
        if v is None:
            raise HTTPException(404, f"Version {version} not found")
        try:
            return {"messages": render(v["messages"], variables)}
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    # ---------- evals (Phase 5)
    async def get_dataset(self, dataset_id: str) -> dict:
        d = await self.repo.get_dataset(dataset_id)
        if d is None:
            raise HTTPException(404, "Dataset not found")
        return d

    async def create_dataset(self, data: dict, actor: str) -> dict:
        await self.get_team(data["team_id"])
        if await self.repo.get_dataset_by_name(data["team_id"], data["name"]):
            raise HTTPException(409, f"Dataset '{data['name']}' already exists for this team")
        d = await self.repo.insert_dataset({"id": "ds_" + uuid.uuid4().hex[:12], **data})
        await self.repo.add_audit(actor, "create", "eval_dataset", d["id"],
                                  {"name": d["name"], "cases": len(d["cases"])})
        return d

    async def update_dataset(self, dataset_id: str, changes: dict, actor: str) -> dict:
        await self.get_dataset(dataset_id)
        d = await self.repo.update_dataset(dataset_id, changes)
        await self.repo.add_audit(actor, "update", "eval_dataset", dataset_id,
                                  {k: (len(v) if k == "cases" else v) for k, v in changes.items()})
        return d

    async def delete_dataset(self, dataset_id: str, actor: str) -> None:
        await self.get_dataset(dataset_id)
        if await self.repo.list_runs({"dataset_id": dataset_id, "status": "running"}, limit=1):
            raise HTTPException(409, "An eval run is using this dataset")
        await self.repo.delete_dataset(dataset_id)
        await self.repo.add_audit(actor, "delete", "eval_dataset", dataset_id, {})

    async def start_run(self, data: dict, actor: str) -> dict:
        if self.runner is None:
            raise HTTPException(503, "Eval runner is not configured")
        p = await self.get_prompt(data["prompt_id"])
        ds = await self.get_dataset(data["dataset_id"])
        if ds["team_id"] != p["team_id"]:
            raise HTTPException(422, "Prompt and dataset belong to different teams")
        team = await self.get_team(p["team_id"])
        if team.get("disabled"):
            raise HTTPException(409, "Team is disabled")
        version = data.get("version")
        if version is None:
            label = data.get("label") or "production"
            version = (await self.repo.get_labels(p["id"])).get(label)
            if version is None:
                raise HTTPException(422, f"Prompt has no '{label}' label; pass a version")
        elif await self.repo.get_version(p["id"], version) is None:
            raise HTTPException(404, f"Version {version} not found")
        if data.get("model"):
            await self._check_models([data["model"]])
        run = await self.repo.insert_run({
            "id": "run_" + uuid.uuid4().hex[:12], "team_id": p["team_id"], "prompt_id": p["id"],
            "prompt_name": p["name"], "prompt_version": version, "dataset_id": ds["id"], "dataset_name": ds["name"],
            "model": data.get("model"), "concurrency": data.get("concurrency", 4), "status": "queued",
            "created_by": actor})
        await self.repo.add_audit(actor, "start", "eval_run", run["id"],
                                  {"prompt": p["name"], "version": version, "dataset": ds["name"]})
        self.runner.start(run)
        return run

    async def get_run(self, run_id: str) -> dict:
        r = await self.repo.get_run(run_id)
        if r is None:
            raise HTTPException(404, "Eval run not found")
        return r

    async def run_detail(self, run_id: str) -> dict:
        run = await self.get_run(run_id)
        return {"run": run, "results": await self.repo.list_results(run_id)}

    async def cancel_run(self, run_id: str, actor: str) -> dict:
        run = await self.get_run(run_id)
        if run["status"] not in ("queued", "running"):
            raise HTTPException(409, f"Run is already {run['status']}")
        if not (self.runner and self.runner.cancel(run_id)):
            run = await self.repo.update_run(run_id, {"status": "cancelled", "error": "cancelled"})
        await self.repo.add_audit(actor, "cancel", "eval_run", run_id, {})
        return run

    async def compare_runs(self, a: str, b: str) -> dict:
        from .evals import compare_runs
        ra, rb = await self.get_run(a), await self.get_run(b)
        if ra["team_id"] != rb["team_id"]:
            raise HTTPException(422, "Runs belong to different teams")
        return compare_runs(ra, await self.repo.list_results(a), rb, await self.repo.list_results(b))

    # ---------- shadow report (Phase 6)
    async def shadow(self, window: str, team_id: str | None) -> dict:
        from .traces import WINDOWS, iso, shape_shadow
        if window not in WINDOWS:
            raise HTTPException(422, f"window must be one of {', '.join(WINDOWS)}")
        until = time.time()
        since = until - WINDOWS[window][0]
        rows = shape_shadow(await self.repo.shadow_report(since, until + 1, team_id))
        teams = [t for t in await self.repo.list_teams() if t.get("shadow_enabled") or t.get("shadow_model")]
        return {"window": window, "team_id": team_id, "since": iso(since), "until": iso(until), "pairs": rows,
                "teams": [{k: t.get(k) for k in ("id", "name", "shadow_enabled", "shadow_model", "shadow_sample_pct")}
                          for t in teams]}


def _run_brief(r: dict) -> dict:
    s = r.get("summary") or {}
    return {"id": r["id"], "status": r["status"], "dataset_name": r["dataset_name"], "created_at": r["created_at"],
            "pass_rate": s.get("pass_rate"), "cases": s.get("cases")}


def public_key(row: dict) -> dict:
    return {k: row.get(k) for k in ("id", "team_id", "prefix", "label", "rpm", "created_at", "revoked_at")}
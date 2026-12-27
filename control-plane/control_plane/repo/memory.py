import copy
import itertools
from datetime import datetime, timezone

from .. import traces as tr
from .base import SEED_MODELS, TEAM_DEFAULTS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MemoryRepo:
    def __init__(self):
        self.teams: dict[str, dict] = {}
        self.keys: dict[str, dict] = {}
        self.models: dict[str, dict] = {}
        self.audit: list[dict] = []
        self.traces: dict[str, dict] = {}
        self.prompts: dict[str, dict] = {}
        self.versions: dict[str, list[dict]] = {}
        self.labels: dict[str, dict[str, dict]] = {}
        self.datasets: dict[str, dict] = {}
        self.runs: dict[str, dict] = {}
        self.results: dict[str, dict[str, dict]] = {}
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
        row = {"disabled": False, **TEAM_DEFAULTS, "created_at": _now(), "updated_at": _now(), **copy.deepcopy(team)}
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

    # ---- traces
    async def insert_traces(self, rows):
        for r in rows:
            # microsecond precision like TIMESTAMPTZ, so ISO cursors round-trip exactly
            row = {**copy.deepcopy(r), "ts": tr.parse_ts(tr.iso(r["ts"]))}
            self.traces.setdefault(r["trace_id"], row)                  # idempotent, like ON CONFLICT DO NOTHING

    def _match(self, r, f):
        return ((f.get("team_id") is None or r["team_id"] == f["team_id"])
                and (f.get("status") is None or r["status"] == f["status"])
                and (f.get("provider") is None or r["provider"] == f["provider"])
                and (f.get("model") is None or r["model"] == f["model"])
                and (f.get("cache_hit") is None or r["cache_hit"] == f["cache_hit"])
                and all(f.get(k) is None or r.get(k) == f[k] for k in ("source", "shadow_of", "prompt_name"))
                and (f.get("since") is None or r["ts"] >= f["since"])
                and (f.get("before") is None or r["ts"] < f["before"]))

    async def list_traces(self, f, limit=50):
        rows = sorted((r for r in self.traces.values() if self._match(r, f)), key=lambda r: -r["ts"])
        return [tr.public(r, False) for r in rows[:limit]]

    async def get_trace(self, trace_id):
        r = self.traces.get(trace_id)
        return tr.public(copy.deepcopy(r), True) if r else None

    async def trace_stats(self, since, until, bucket_s, team_id):
        rows = [r for r in self.traces.values() if since <= r["ts"] < until and r.get("source") != "shadow"
                and (team_id is None or r["team_id"] == team_id)]
        return tr.memory_stats(rows, since, until, bucket_s)

    async def shadow_report(self, since, until, team_id):
        rows = [r for r in self.traces.values() if since <= r["ts"] < until and r.get("source") == "shadow"
                and (team_id is None or r["team_id"] == team_id)]
        return tr.memory_shadow(rows)

    async def prune_traces(self, before):
        dead = [k for k, r in self.traces.items() if r["ts"] < before]
        for k in dead:
            del self.traces[k]
        return len(dead)

    # ---- prompts (Phase 5)
    async def list_prompts(self, team_id=None):
        rows = [p for p in self.prompts.values() if team_id is None or p["team_id"] == team_id]
        return [copy.deepcopy(p) for p in sorted(rows, key=lambda p: (p["team_id"], p["name"]))]

    async def get_prompt(self, prompt_id):
        return copy.deepcopy(self.prompts.get(prompt_id))

    async def get_prompt_by_name(self, team_id, name):
        return next((copy.deepcopy(p) for p in self.prompts.values()
                     if p["team_id"] == team_id and p["name"] == name), None)

    async def insert_prompt(self, row):
        row = {"description": None, "created_at": _now(), "updated_at": _now(), **copy.deepcopy(row)}
        self.prompts[row["id"]] = row
        self.versions[row["id"]] = []
        self.labels[row["id"]] = {}
        return copy.deepcopy(row)

    async def update_prompt(self, prompt_id, fields):
        if prompt_id not in self.prompts:
            return None
        self.prompts[prompt_id].update(copy.deepcopy(fields), updated_at=_now())
        return copy.deepcopy(self.prompts[prompt_id])

    async def list_versions(self, prompt_id):
        return copy.deepcopy(sorted(self.versions.get(prompt_id, []), key=lambda v: -v["version"]))

    async def get_version(self, prompt_id, version):
        return next((copy.deepcopy(v) for v in self.versions.get(prompt_id, []) if v["version"] == version), None)

    async def add_version(self, prompt_id, data):
        vs = self.versions[prompt_id]
        row = {**copy.deepcopy(data), "prompt_id": prompt_id, "version": len(vs) + 1, "created_at": _now()}
        vs.append(row)
        self.prompts[prompt_id]["updated_at"] = _now()
        return copy.deepcopy(row)

    async def get_labels(self, prompt_id):
        return {k: v["version"] for k, v in self.labels.get(prompt_id, {}).items()}

    async def set_label(self, prompt_id, label, version):
        self.labels[prompt_id][label] = {"version": version, "updated_at": _now()}

    async def delete_label(self, prompt_id, label):
        return self.labels.get(prompt_id, {}).pop(label, None) is not None

    # ---- eval datasets / runs (Phase 5)
    async def list_datasets(self, team_id=None):
        rows = [d for d in self.datasets.values() if team_id is None or d["team_id"] == team_id]
        return [copy.deepcopy(d) for d in sorted(rows, key=lambda d: (d["team_id"], d["name"]))]

    async def get_dataset(self, dataset_id):
        return copy.deepcopy(self.datasets.get(dataset_id))

    async def get_dataset_by_name(self, team_id, name):
        return next((copy.deepcopy(d) for d in self.datasets.values()
                     if d["team_id"] == team_id and d["name"] == name), None)

    async def insert_dataset(self, row):
        row = {"description": None, "created_at": _now(), "updated_at": _now(), **copy.deepcopy(row)}
        self.datasets[row["id"]] = row
        return copy.deepcopy(row)

    async def update_dataset(self, dataset_id, fields):
        if dataset_id not in self.datasets:
            return None
        self.datasets[dataset_id].update(copy.deepcopy(fields), updated_at=_now())
        return copy.deepcopy(self.datasets[dataset_id])

    async def delete_dataset(self, dataset_id):
        if self.datasets.pop(dataset_id, None) is None:
            return False
        for rid in [r for r, run in self.runs.items() if run["dataset_id"] == dataset_id]:
            self.runs.pop(rid)
            self.results.pop(rid, None)
        return True

    async def insert_run(self, row):
        row = {"summary": {}, "error": None, "created_at": _now(), "started_at": None, "finished_at": None,
               **copy.deepcopy(row)}
        self.runs[row["id"]] = row
        self.results[row["id"]] = {}
        return copy.deepcopy(row)

    async def update_run(self, run_id, fields):
        if run_id not in self.runs:
            return None
        self.runs[run_id].update(copy.deepcopy(fields))
        return copy.deepcopy(self.runs[run_id])

    async def get_run(self, run_id):
        return copy.deepcopy(self.runs.get(run_id))

    async def list_runs(self, f, limit=50):
        rows = [r for r in self.runs.values()
                if all(f.get(k) is None or r[k] == f[k] for k in ("team_id", "prompt_id", "dataset_id", "status",
                                                                  "prompt_version"))]
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        return copy.deepcopy(rows[:limit])

    async def insert_result(self, row):
        self.results[row["run_id"]][row["case_id"]] = copy.deepcopy(row)

    async def list_results(self, run_id):
        return copy.deepcopy(sorted(self.results.get(run_id, {}).values(), key=lambda r: r["idx"]))

    async def fail_interrupted_runs(self):
        n = 0
        for r in self.runs.values():
            if r["status"] in ("queued", "running"):
                r.update(status="failed", error="interrupted: control plane restarted", finished_at=_now())
                n += 1
        return n
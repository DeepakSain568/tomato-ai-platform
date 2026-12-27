#!/usr/bin/env python3
"""Seeds the refund-agent demo through the admin API (idempotent):

  team "refunds" (blocked topic: gambling, route "refunds" -> best_quality)
  prompt "refund-agent" v1 + dataset "refund-golden" (apps/refund-agent/registry/)
  an eval run of v1 on the dataset; promotes v1 to production if pass rate >= --min-pass-rate
  (or always with --force, e.g. with mock providers where judged checks cannot pass)

Usage: python scripts/seed_refund_demo.py [--base http://localhost:8080] [--token $TOMATO_ADMIN_TOKEN] [--force]
Prints an API key for the agent (TOMATO_API_KEY) when it creates the team.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REG = Path(__file__).resolve().parent.parent / "apps" / "refund-agent" / "registry"


def api(base, token, method, path, body=None):
    req = urllib.request.Request(base.rstrip("/") + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}","User-Agent": "Mozilla/5.0","Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, (json.loads(raw) if raw else None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8080")
    ap.add_argument("--token", default=os.getenv("TOMATO_ADMIN_TOKEN"))
    ap.add_argument("--min-pass-rate", type=float, default=0.8)
    ap.add_argument("--force", action="store_true", help="promote to production even if the eval gate fails")
    a = ap.parse_args()
    if not a.token:
        sys.exit("pass --token or set TOMATO_ADMIN_TOKEN")
    call = lambda m, p, b=None: api(a.base, a.token, m, p, b)  # noqa: E731

    _, teams = call("GET", "/api/teams")
    team = next((t for t in teams if t["name"] == "refunds"), None)
    if team is None:
        st, out = call("POST", "/api/teams", {"name": "refunds", "policy": "cheapest", "rpm": 600, "budget_inr": 2000,
                                              "blocked_topics": ["gambling"], "route_policies": {"refunds": "best_quality"}})
        if st != 201:
            sys.exit(f"create team failed: {st} {out}")
        team = out["team"]
        print(f"created team 'refunds' ({team['id']})\n  TOMATO_API_KEY={out['key']['api_key']}   <- shown once")
    else:
        print(f"team 'refunds' exists ({team['id']}); create a key for the agent in the admin UI if needed")
    tid = team["id"]

    spec = json.loads((REG / "refund-agent.prompt.json").read_text())
    _, prompts = call("GET", f"/api/prompts?team_id={tid}")
    prompt = next((p for p in prompts if p["name"] == spec["name"]), None)
    if prompt is None:
        st, prompt = call("POST", "/api/prompts", {"team_id": tid, **spec})
        if st != 201:
            sys.exit(f"create prompt failed: {st} {prompt}")
        print(f"created prompt '{spec['name']}' v1")
    pid, version = prompt["id"], prompt["latest_version"]

    ds_spec = json.loads((REG / "refund-golden.dataset.json").read_text())
    _, datasets = call("GET", f"/api/evals/datasets?team_id={tid}")
    ds = next((d for d in datasets if d["name"] == ds_spec["name"]), None)
    if ds is None:
        st, ds = call("POST", "/api/evals/datasets", {"team_id": tid, **ds_spec})
        if st != 201:
            sys.exit(f"create dataset failed: {st} {ds}")
        print(f"created dataset '{ds_spec['name']}' ({len(ds_spec['cases'])} cases)")

    st, run = call("POST", "/api/evals/runs", {"prompt_id": pid, "version": version, "dataset_id": ds["id"],
                                               "concurrency": 2})
    if st != 202:
        sys.exit(f"start eval failed: {st} {run}")
    print(f"eval {run['id']} on v{version} ...", end="", flush=True)
    for _ in range(600):
        _, d = call("GET", f"/api/evals/runs/{run['id']}")
        if d["run"]["status"] not in ("queued", "running"):
            break
        time.sleep(1)
        print(".", end="", flush=True)
    s = d["run"]["summary"] or {}
    print(f" {d['run']['status']}: {s.get('passed')}/{s.get('cases')} passed (pass rate {s.get('pass_rate')})")

    ok = d["run"]["status"] == "completed" and (s.get("pass_rate") or 0) >= a.min_pass_rate
    if ok or a.force:
        st, out = call("PUT", f"/api/prompts/{pid}/labels/production", {"version": version, "force": not ok})
        print(f"production -> v{version}" + ("" if ok else " (forced)") if st == 200 else f"promote failed: {st} {out}")
    else:
        print(f"not promoted: pass rate below {a.min_pass_rate}. Fix the prompt, or re-run with --force.")


if __name__ == "__main__":
    main()

"""End-to-end: admin changes in the control plane take effect on the gateway without a restart."""
import time

from conftest import ADMIN


def wait_for(cond, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def chat(gw, key, **extra):
    return gw.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}", **extra},
                   json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]})


def test_eval_hook_key_works_immediately_on_gateway(cp, gateway):
    key = cp.post("/api/eval/team", json={"rpm": 10}).json()["api_key"]
    r = chat(gateway, key, **{"X-Tomato-Chaos": "fail-provider=openai"})
    assert r.status_code == 200 and r.headers["x-tomato-provider"] == "anthropic"


def test_eval_providers_come_from_gateway(cp, gateway):
    assert cp.get("/api/eval/providers").json()["providers"] == ["anthropic", "openai"]


def test_revoked_key_rejected(cp, gateway):
    out = cp.post("/api/teams", json={"name": "support"}, headers=ADMIN).json()
    key = out["key"]["api_key"]
    assert chat(gateway, key).status_code == 200
    cp.post(f"/api/keys/{out['key']['id']}/revoke", headers=ADMIN)
    assert wait_for(lambda: chat(gateway, key).status_code == 401)


def test_disabled_team_rejected_and_reenabled(cp, gateway):
    out = cp.post("/api/teams", json={"name": "mkt"}, headers=ADMIN).json()
    key, tid = out["key"]["api_key"], out["team"]["id"]
    cp.patch(f"/api/teams/{tid}", json={"disabled": True}, headers=ADMIN)
    assert wait_for(lambda: chat(gateway, key).status_code == 401)
    cp.patch(f"/api/teams/{tid}", json={"disabled": False}, headers=ADMIN)
    assert wait_for(lambda: chat(gateway, key).status_code == 200)


def test_rpm_change_applies_without_restart(cp, gateway):
    out = cp.post("/api/teams", json={"name": "ops", "rpm": 100}, headers=ADMIN).json()
    key, tid = out["key"]["api_key"], out["team"]["id"]
    cp.patch(f"/api/teams/{tid}", json={"rpm": 1}, headers=ADMIN)
    v = gateway.app.state.tomato.store
    assert wait_for(lambda: gateway.app.state.tomato.sync.version == v._kv["config:version"][0])
    assert chat(gateway, key).status_code == 200
    assert chat(gateway, key).status_code == 429


def test_per_key_rpm(cp, gateway):
    tid = cp.post("/api/teams", json={"name": "keys", "rpm": 100, "create_key": False}, headers=ADMIN).json()["team"]["id"]
    key = cp.post(f"/api/teams/{tid}/keys", json={"label": "batch", "rpm": 1}, headers=ADMIN).json()["api_key"]
    assert chat(gateway, key).status_code == 200
    assert chat(gateway, key).status_code == 429


def test_policy_and_allowed_models_drive_routing(cp, gateway):
    out = cp.post("/api/teams", json={"name": "quality", "policy": "best_quality"}, headers=ADMIN).json()
    key, tid = out["key"]["api_key"], out["team"]["id"]
    assert chat(gateway, key).headers["x-tomato-model"] == "claude-sonnet-4-5"
    cp.patch(f"/api/teams/{tid}", json={"allowed_models": ["gpt-4o-mini"]}, headers=ADMIN)
    assert wait_for(lambda: chat(gateway, key).headers.get("x-tomato-model") == "gpt-4o-mini")


def test_price_change_reroutes_cheapest(cp, gateway):
    key = cp.post("/api/teams", json={"name": "cheap"}, headers=ADMIN).json()["key"]["api_key"]
    assert chat(gateway, key).headers["x-tomato-model"] == "gpt-4o-mini"
    cp.put("/api/models/claude-haiku-4-5", headers=ADMIN, json={
        "provider": "anthropic", "inr_per_1m_input": 1, "inr_per_1m_output": 1, "quality": 78,
        "default_latency_ms": 800})
    assert wait_for(lambda: chat(gateway, key).headers.get("x-tomato-model") == "claude-haiku-4-5")


def test_usage_and_budget_visible_in_control_plane(cp, gateway):
    out = cp.post("/api/teams", json={"name": "spend", "budget_inr": 100}, headers=ADMIN).json()
    chat(gateway, out["key"]["api_key"])
    usage = cp.get(f"/api/teams/{out['team']['id']}", headers=ADMIN).json()["usage"]
    assert usage["spent_inr"] > 0 and usage["tokens"] == 16
    assert cp.get("/api/overview", headers=ADMIN).json()["total_spent_inr"] > 0


def test_budget_lowered_blocks_requests(cp, gateway):
    out = cp.post("/api/teams", json={"name": "tight", "budget_inr": 100}, headers=ADMIN).json()
    key, tid = out["key"]["api_key"], out["team"]["id"]
    assert chat(gateway, key).status_code == 200
    cp.patch(f"/api/teams/{tid}", json={"budget_inr": 0}, headers=ADMIN)
    assert wait_for(lambda: chat(gateway, key).status_code == 429)


def test_circuit_state_visible(cp, gateway):
    gateway.upstream.openai_status = 503
    key = cp.post("/api/teams", json={"name": "cb", "rpm": 1000}, headers=ADMIN).json()["key"]["api_key"]
    for _ in range(6):
        chat(gateway, key)
    states = {p["provider"]: p["circuit"] for p in cp.get("/api/providers", headers=ADMIN).json()}
    assert states == {"anthropic": "closed", "openai": "open"}


def test_resync_rebuilds_projection(cp, gateway, store):
    key = cp.post("/api/teams", json={"name": "resync"}, headers=ADMIN).json()["key"]["api_key"]
    for k in [k for k in list(store._kv) if k.startswith(("team:", "apikey:"))]:
        del store._kv[k]                                     # simulate a Redis flush
    gateway.app.state.tomato.teams.invalidate()
    assert chat(gateway, key).status_code == 401
    assert cp.post("/api/admin/resync", headers=ADMIN).json()["teams"] >= 1
    assert wait_for(lambda: chat(gateway, key).status_code == 200)

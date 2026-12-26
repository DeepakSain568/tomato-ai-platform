from conftest import ADMIN


def make_team(cp, **kw):
    body = {"name": "refund", "rpm": 30, "budget_inr": 500, **kw}
    r = cp.post("/api/teams", json=body, headers=ADMIN)
    assert r.status_code == 201, r.text
    return r.json()


def test_admin_token_required(cp):
    assert cp.get("/api/teams").status_code == 401
    assert cp.get("/api/teams", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert cp.get("/api/teams", headers=ADMIN).status_code == 200


def test_create_team_returns_key_once(cp):
    out = make_team(cp, blocked_topics=["Gambling ", "weapons", "gambling"])
    assert out["key"]["api_key"].startswith("tmt_")
    assert out["team"]["blocked_topics"] == ["gambling", "weapons"]       # normalised + deduped
    detail = cp.get(f"/api/teams/{out['team']['id']}", headers=ADMIN).json()
    assert len(detail["keys"]) == 1 and "api_key" not in detail["keys"][0]
    assert "key_hash" not in detail["keys"][0]


def test_validation(cp):
    assert cp.post("/api/teams", json={"name": "x1", "rpm": 0, "budget_inr": 1}, headers=ADMIN).status_code == 422
    assert cp.post("/api/teams", json={"name": "x1", "policy": "random"}, headers=ADMIN).status_code == 422
    r = cp.post("/api/teams", json={"name": "x1", "allowed_models": ["nope"]}, headers=ADMIN)
    assert r.status_code == 422 and "nope" in r.text
    make_team(cp)
    assert cp.post("/api/teams", json={"name": "REFUND"}, headers=ADMIN).status_code == 409


def test_update_team_is_audited_with_diff(cp):
    team = make_team(cp)["team"]
    r = cp.patch(f"/api/teams/{team['id']}", json={"rpm": 99, "policy": "fastest"}, headers=ADMIN)
    assert r.json()["rpm"] == 99 and r.json()["policy"] == "fastest"
    last = cp.get("/api/audit", headers=ADMIN).json()[0]
    assert last["action"] == "update" and last["detail"]["rpm"] == {"from": 30, "to": 99}


def test_models_crud(cp):
    models = cp.get("/api/models", headers=ADMIN).json()
    assert {m["name"] for m in models} >= {"gpt-4o-mini", "claude-haiku-4-5"}
    body = {"provider": "openai", "inr_per_1m_input": 10, "inr_per_1m_output": 40, "quality": 72,
            "default_latency_ms": 600}
    assert cp.put("/api/models/gpt-new", json=body, headers=ADMIN).status_code == 200
    assert cp.put("/api/models/bad", json={**body, "quality": 101}, headers=ADMIN).status_code == 422
    assert cp.delete("/api/models/gpt-new", headers=ADMIN).status_code == 204
    assert cp.delete("/api/models/gpt-new", headers=ADMIN).status_code == 404


def test_eval_hooks(cp):
    r = cp.post("/api/eval/team", json={"rpm": 5, "budget_inr": 10, "blocked_topics": ["gambling"]})
    assert r.status_code == 200 and set(r.json()) == {"api_key"}
    assert cp.post("/api/eval/team").status_code == 200                   # body optional
    assert cp.get("/api/eval/providers").json() == {"providers": ["anthropic", "openai"]}


def test_eval_hooks_hidden_without_eval_mode(store):
    from fastapi.testclient import TestClient
    from conftest import StoreKV
    from control_plane.config import Settings
    from control_plane.main import create_app
    from control_plane.repo.memory import MemoryRepo
    s = Settings()
    s.admin_token, s.eval_mode = "x", False
    with TestClient(create_app(s, repo=MemoryRepo(), kv=StoreKV(store))) as c:
        assert c.post("/api/eval/team").status_code == 404

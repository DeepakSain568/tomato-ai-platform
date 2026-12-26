from conftest import chat, new_key


def test_rpm_limit_returns_clear_429(make_client):
    c = make_client()
    h = new_key(c, rpm=2)
    assert chat(c, h).status_code == 200
    assert chat(c, h).status_code == 200
    r = chat(c, h)
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rpm_limit_exceeded" and int(r.headers["retry-after"]) >= 1


def test_rpm_window_resets(make_client, clock):
    c = make_client()
    h = new_key(c, rpm=1)
    assert chat(c, h).status_code == 200
    assert chat(c, h).status_code == 429
    clock.t += 60
    assert chat(c, h).status_code == 200


def test_budget_exhausted_returns_429(make_client):
    c = make_client()
    h = new_key(c, budget_inr=0.0001)
    r = chat(c, h)
    assert r.status_code == 429 and r.json()["error"]["code"] == "budget_exceeded"


def test_spend_matches_provider_token_counts(make_client):
    c = make_client()
    h = new_key(c, budget_inr=100)
    assert chat(c, h).status_code == 200
    st = c.app.state.tomato
    import json as _j
    team_id = _j.loads(next(v for k, v in c.store._kv.items() if k.startswith("apikey:"))[0])["team_id"]
    spec = next(m for m in st.catalog if m.name == "gpt-4o-mini")
    expected = spec.cost_inr(12, 4)                   # usage returned by fake openai
    import asyncio
    spent = asyncio.run(st.budget.spent(team_id))
    assert abs(spent - expected) < 1e-9


def test_circuit_breaker_opens_half_opens_and_closes(make_client, upstream, clock):
    c = make_client(cb_failure_threshold=3, cb_cooldown_s=30, max_retries_per_model=0)
    h = new_key(c, rpm=1000)
    st = c.app.state.tomato
    upstream.openai_status = 503
    for _ in range(3):                                 # each request: openai fails once, anthropic serves
        assert chat(c, h).status_code == 200
    assert c.get("/healthz").json()["providers"]["openai"] == "open"

    n = len(upstream.calls)
    assert chat(c, h).headers["x-tomato-provider"] == "anthropic"
    assert all(host != "api.openai.com" for host, _ in upstream.calls[n:])   # open circuit: openai skipped

    clock.t += 31                                      # cooldown over -> half-open, one probe allowed
    upstream.openai_status = 200
    r = chat(c, h)
    assert r.headers["x-tomato-provider"] == "openai"  # probe succeeded
    assert c.get("/healthz").json()["providers"]["openai"] == "closed"


def test_failed_probe_reopens(make_client, upstream, clock):
    c = make_client(cb_failure_threshold=2, cb_cooldown_s=30, max_retries_per_model=0)
    h = new_key(c, rpm=1000)
    upstream.openai_status = 503
    chat(c, h)
    chat(c, h)
    assert c.get("/healthz").json()["providers"]["openai"] == "open"
    clock.t += 31
    assert c.get("/healthz").json()["providers"]["openai"] == "half_open"
    assert chat(c, h).status_code == 200               # probe fails, anthropic serves
    assert c.get("/healthz").json()["providers"]["openai"] == "open"


def test_chaos_does_not_trip_breaker(make_client):
    c = make_client(cb_failure_threshold=1)
    h = {**new_key(c, rpm=1000), "X-Tomato-Chaos": "fail-provider=openai"}
    for _ in range(3):
        assert chat(c, h).status_code == 200
    assert c.get("/healthz").json()["providers"]["openai"] == "closed"


def test_retry_then_success_same_provider(make_client, upstream):
    c = make_client(max_retries_per_model=1)
    h = new_key(c)
    calls = {"n": 0}
    orig = upstream.handler

    def flaky(req):
        if req.url.host == "api.openai.com" and calls["n"] == 0:
            calls["n"] += 1
            import httpx
            return httpx.Response(429, headers={"retry-after": "0"}, json={"error": {"message": "slow down"}})
        return orig(req)

    upstream.handler = flaky
    c.app.state.tomato.providers["openai"].client._transport.handler = flaky
    r = chat(c, h)
    assert r.headers["x-tomato-provider"] == "openai" and r.headers["x-tomato-fallback"] == "true"


def test_traces_are_published_async(make_client):
    c = make_client()
    chat(c, {**new_key(c), "X-Tomato-Chaos": "fail-provider=openai"})
    import time
    time.sleep(0.05)
    events = list(c.store.streams["tomato:traces"])
    ev = events[-1]
    assert ev["provider"] == "anthropic" and ev["fallback"] is True and ev["status"] == "success"
    assert ev["cost_inr"] > 0 and ev["prompt_tokens"] == 20 and "overhead_ms" in ev
from conftest import chat, new_key, read_sse

TOOLS = [{"type": "function", "function": {"name": "get_order", "description": "Look up an order",
          "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}},
                         "required": ["order_id"]}}}]


def test_providers_published_for_control_plane(make_client):
    c = make_client()
    assert c.store._kv["tomato:providers"][0] == '["anthropic", "openai"]'


def test_auth_required(make_client):
    c = make_client()
    assert chat(c, {}).status_code == 401
    assert chat(c, {"Authorization": "Bearer nope"}).json()["error"]["code"] == "invalid_api_key"


def test_auto_routes_by_cheapest_policy(make_client):
    c = make_client()
    r = chat(c, new_key(c))
    assert r.status_code == 200
    body = r.json()
    assert body["model"] == "gpt-4o-mini" and r.headers["x-tomato-provider"] == "openai"
    assert body["choices"][0]["message"]["content"] == "Hello from openai"
    assert body["usage"]["total_tokens"] == 16
    assert r.headers["x-tomato-fallback"] == "false"


def test_explicit_model_is_respected(make_client):
    c = make_client()
    r = chat(c, new_key(c), model="claude-sonnet-4-5")
    assert r.json()["model"] == "claude-sonnet-4-5"
    assert r.json()["choices"][0]["message"]["content"] == "Hello from anthropic"


def test_chaos_header_forces_fallback(make_client, upstream):
    c = make_client()
    h = {**new_key(c), "X-Tomato-Chaos": "fail-provider=openai"}
    r = chat(c, h)
    assert r.status_code == 200
    assert r.headers["x-tomato-provider"] == "anthropic" and r.headers["x-tomato-fallback"] == "true"
    assert all(host != "api.openai.com" for host, _ in upstream.calls)   # openai never called


def test_chaos_streaming_fallback(make_client):
    c = make_client()
    h = {**new_key(c), "X-Tomato-Chaos": "fail-provider=openai"}
    r = chat(c, h, stream=True)
    events = read_sse(r)
    assert r.headers["x-tomato-provider"] == "anthropic"
    text = "".join(e["choices"][0]["delta"].get("content", "") for e in events[:-1] if e.get("choices"))
    assert text == "Hi" and events[-1] == "[DONE]"


def test_chaos_ignored_without_eval_mode(make_client, upstream):
    c = make_client()
    h = new_key(c)
    c.app.state.tomato.settings.eval_mode = False
    r = chat(c, {**h, "X-Tomato-Chaos": "fail-provider=openai"})
    assert r.headers["x-tomato-provider"] == "openai"


def test_real_5xx_falls_back(make_client, upstream):
    c = make_client()
    upstream.openai_status = 503
    r = chat(c, new_key(c))
    assert r.status_code == 200 and r.headers["x-tomato-provider"] == "anthropic"


def test_all_providers_down_returns_503(make_client, upstream):
    c = make_client()
    upstream.openai_status = upstream.anthropic_status = 503
    r = chat(c, new_key(c))
    assert r.status_code == 503 and r.json()["error"]["code"] == "all_providers_failed"


def test_bad_request_is_not_retried_elsewhere(make_client, upstream):
    c = make_client()
    upstream.openai_status = 400
    r = chat(c, new_key(c))
    assert r.status_code == 400
    assert not any(host == "api.anthropic.com" for host, _ in upstream.calls)


def test_streaming_openai_format_and_usage(make_client):
    c = make_client()
    r = chat(c, new_key(c), stream=True, stream_options={"include_usage": True})
    assert r.headers["content-type"].startswith("text/event-stream")
    events = read_sse(r)
    assert events[-1] == "[DONE]"
    assert events[-2]["usage"]["total_tokens"] == 10 and events[-2]["choices"] == []


def test_tool_calls_translated_from_anthropic(make_client, upstream):
    c = make_client()
    upstream.anthropic_tool_call = True
    msgs = [{"role": "system", "content": "You are a refund agent"},
            {"role": "user", "content": "where is ORD1?"}]
    r = c.post("/v1/chat/completions", headers=new_key(c),
               json={"model": "claude-haiku-4-5", "messages": msgs, "tools": TOOLS})
    msg = r.json()["choices"][0]
    assert msg["finish_reason"] == "tool_calls"
    call = msg["message"]["tool_calls"][0]
    assert call["function"]["name"] == "get_order" and '"ORD1"' in call["function"]["arguments"]
    sent = upstream.calls[-1][1]
    assert sent["system"] == "You are a refund agent" and sent["tools"][0]["input_schema"]["required"] == ["order_id"]


def test_tool_call_streaming_deltas(make_client, upstream):
    c = make_client()
    upstream.anthropic_tool_call = True
    r = chat(c, new_key(c), stream=True, model="claude-haiku-4-5", tools=TOOLS)
    events = [e for e in read_sse(r) if e != "[DONE]"]
    deltas = [e["choices"][0]["delta"]["tool_calls"][0] for e in events
              if e.get("choices") and "tool_calls" in e["choices"][0]["delta"]]
    assert deltas[0]["id"] == "toolu_1" and deltas[0]["function"]["name"] == "get_order"
    assert "".join(d["function"]["arguments"] for d in deltas) == '{"order_id": "ORD1"}'
    assert any(e["choices"] and e["choices"][0]["finish_reason"] == "tool_calls" for e in events)


def test_tool_result_roundtrip_to_anthropic(make_client, upstream):
    c = make_client()
    msgs = [{"role": "user", "content": "where is ORD1?"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "toolu_1", "type": "function", "function": {"name": "get_order", "arguments": '{"order_id":"ORD1"}'}}]},
            {"role": "tool", "tool_call_id": "toolu_1", "content": '{"status":"cancelled"}'}]
    r = c.post("/v1/chat/completions", headers=new_key(c),
               json={"model": "claude-haiku-4-5", "messages": msgs, "tools": TOOLS})
    assert r.status_code == 200
    sent = upstream.calls[-1][1]["messages"]
    assert sent[1]["content"][0] == {"type": "tool_use", "id": "toolu_1", "name": "get_order",
                                     "input": {"order_id": "ORD1"}}
    assert sent[2]["content"][0]["type"] == "tool_result" and sent[2]["role"] == "user"


def test_blocked_topic(make_client, upstream):
    c = make_client()
    h = new_key(c, blocked_topics=["gambling"])
    r = c.post("/v1/chat/completions", headers=h,
               json={"model": "auto", "messages": [{"role": "user", "content": "best gambling sites?"}]})
    assert r.status_code == 400 and r.json()["error"]["code"] == "blocked_topic"
    assert upstream.calls == []


def test_per_key_rpm_override_and_config_reload(make_client):
    import asyncio
    import json
    import time
    c = make_client(config_poll_s=0.02)
    h = new_key(c, rpm=100)
    st = c.app.state.tomato
    key_rec = next(k for k in c.store._kv if k.startswith("apikey:"))
    meta = json.loads(c.store._kv[key_rec][0])
    meta["rpm"] = 1                                           # control plane sets a per-key limit
    asyncio.run(c.store.set(key_rec, json.dumps(meta)))
    asyncio.run(c.store.set("config:version", "2"))           # and bumps the version
    deadline = time.time() + 2
    while st.sync.version != "2" and time.time() < deadline:
        time.sleep(0.02)
    assert chat(c, h).status_code == 200
    assert chat(c, h).status_code == 429


def test_catalog_reloaded_from_control_plane(make_client):
    import asyncio
    import json
    import time
    c = make_client(config_poll_s=0.02)
    h = new_key(c)
    st = c.app.state.tomato
    models = [m.to_dict() for m in st.catalog]
    for m in models:                                          # make haiku the cheapest model
        if m["name"] == "claude-haiku-4-5":
            m["inr_per_1m_input"], m["inr_per_1m_output"] = 1, 1
    asyncio.run(c.store.set("catalog:models", json.dumps(models)))
    asyncio.run(c.store.set("config:version", "7"))
    deadline = time.time() + 2
    while st.sync.version != "7" and time.time() < deadline:
        time.sleep(0.02)
    assert chat(c, h).headers["x-tomato-model"] == "claude-haiku-4-5"


def test_swagger_under_v1_with_team_key_scheme():
    from fastapi.testclient import TestClient
    from app.config import Settings
    from app.main import create_app
    s = Settings()
    s.redis_url, s.mock_providers, s.models_json, s.bootstrap_teams_json = "", "openai,anthropic", "", ""
    with TestClient(create_app(s)) as c:
        assert c.get("/v1/docs").status_code == 200 and c.get("/docs").status_code == 404
        spec = c.get("/v1/openapi.json").json()
        op = spec["paths"]["/v1/chat/completions"]["post"]
        assert op["security"] == [{"TeamKey": []}] and spec["components"]["securitySchemes"]["TeamKey"]["scheme"] == "bearer"
        assert op["requestBody"]["content"]["application/json"]["example"]["model"] == "auto"
    s.api_docs = False
    with TestClient(create_app(s)) as c:
        assert c.get("/v1/docs").status_code == 404 and c.get("/v1/openapi.json").status_code == 404
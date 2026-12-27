"""Phase 4: response cache (exact in the store, semantic in the in-memory vector index)."""
import json

from app.cache.embedder import HashingEmbedder, cosine, normalize
from app.cache.response_cache import number_signature, plan_for
from app.teams import Team
from conftest import chat, new_key, read_sse


def cached_key(client, **extra):
    return new_key(client, cache_enabled=True, **extra)


def settle(client):
    """Wait for fire-and-forget cache writes and trace publishes."""
    st = client.app.state.tomato
    client.portal.call(st.cache.drain)
    client.portal.call(st.tracer.drain)


def ask(client, h, text, **kw):
    r = chat(client, h, messages=[{"role": "user", "content": text}], **kw)
    settle(client)
    return r


def traces(client):
    return list(client.store.streams["tomato:traces"])


def openai_calls(up):
    return sum(1 for host, _ in up.calls if host == "api.openai.com")


# ---------- embedder / planning units

def test_hashing_embedder_separates_rephrasing_from_different_intent():
    e = HashingEmbedder(384)
    v = e.embed_sync("What is your refund policy?")
    assert abs(sum(x * x for x in v) - 1) < 1e-9
    assert cosine(v, e.embed_sync("what's the refund policy")) >= 0.92
    assert cosine(v, e.embed_sync("What is your return policy?")) < 0.8
    assert cosine(v, e.embed_sync("How do I reset my password?")) < 0.3
    assert normalize("  What’s   UP ") == "what is up"


def test_number_signature():
    assert number_signature("Cancel order ORD123 and 456") == "456 ord123"
    assert number_signature("no numbers") == ""
    assert number_signature("ऑर्डर १२३") == "१२३"          # Devanagari digits count as numbers


def _team(**kw):
    return Team(id="team_x", name="x", rpm=60, budget_inr=10, cache_enabled=True, **kw)


def test_plan_skips_uncacheable_requests():
    msgs = [{"role": "user", "content": "hi"}]
    assert plan_for(Team(id="t", name="t", rpm=1, budget_inr=1), {"messages": msgs}, None, None).status == "off"
    assert plan_for(_team(), {"messages": msgs}, None, "bypass").status == "bypass"
    assert plan_for(_team(), {"messages": msgs, "tools": [{"type": "function"}]}, None, None).status == "skip:tools"
    assert plan_for(_team(), {"messages": msgs, "n": 3}, None, None).status == "skip:n"
    assert plan_for(_team(), {"messages": [{"role": "assistant", "content": "x"}]}, None, None).status == \
        "skip:last_message"
    img = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x"}}]}]
    assert plan_for(_team(), {"messages": img}, None, None).status == "skip:last_message"
    p = plan_for(_team(), {"messages": msgs}, None, "refresh")
    assert (p.status, p.read, p.write) == ("refresh", False, True)


def test_scope_covers_context_params_and_epoch():
    q = {"role": "user", "content": "hi"}
    base = plan_for(_team(), {"messages": [q]}, None, None)
    assert base.scope == plan_for(_team(), {"messages": [q]}, None, None).scope
    variants = [
        plan_for(_team(), {"messages": [{"role": "system", "content": "be brief"}, q]}, None, None),
        plan_for(_team(), {"messages": [q], "temperature": 0.9}, None, None),
        plan_for(_team(), {"messages": [q], "model": "gpt-4o"}, None, None),
        plan_for(_team(cache_epoch=1), {"messages": [q]}, None, None),
        plan_for(_team(policy="fastest"), {"messages": [q]}, None, None),
        plan_for(_team(allowed_models=["gpt-4o-mini"]), {"messages": [q]}, None, None),
        plan_for(_team(), {"messages": [q]}, "checkout", None),
    ]
    assert len({v.scope for v in variants} | {base.scope}) == len(variants) + 1


# ---------- end to end through the gateway

def test_exact_hit_skips_provider_and_budget(make_client, upstream):
    c = make_client()
    h = cached_key(c)
    r1 = ask(c, h, "What is your refund policy?")
    assert r1.status_code == 200 and r1.headers["x-tomato-cache"] == "miss"
    spend_before = dict(c.store._kv)
    calls = len(upstream.calls)

    r2 = ask(c, h, "what is your   REFUND policy?")
    assert r2.status_code == 200
    assert r2.headers["x-tomato-cache"] == "hit" and r2.headers["x-tomato-cache-type"] == "exact"
    assert len(upstream.calls) == calls                                   # no provider call
    assert r2.json()["choices"][0]["message"]["content"] == r1.json()["choices"][0]["message"]["content"]
    assert r2.json()["usage"]["total_tokens"] == 0
    spend_keys = [k for k in c.store._kv if k.startswith(("spend:", "tokens:"))]
    assert all(c.store._kv[k] == spend_before[k] for k in spend_keys)     # nothing charged

    t = traces(c)[-1]
    assert t["cache_hit"] and t["cache_type"] == "exact" and t["cost_inr"] == 0
    assert t["cost_saved_inr"] > 0 and t["provider"] and t["model"]


def test_semantic_hit_on_rephrasing(make_client, upstream):
    c = make_client()
    h = cached_key(c)
    ask(c, h, "What is your refund policy?")
    calls = len(upstream.calls)
    r = ask(c, h, "what's the refund policy")
    assert r.headers["x-tomato-cache"] == "hit" and r.headers["x-tomato-cache-type"] == "semantic"
    assert float(r.headers["x-tomato-cache-similarity"]) >= 0.92
    assert len(upstream.calls) == calls
    r = ask(c, h, "What is your return policy?")                         # different intent
    assert r.headers["x-tomato-cache"] == "miss"


def test_different_numbers_never_hit(make_client):
    c = make_client()
    h = cached_key(c)
    ask(c, h, "Cancel order 123")
    assert ask(c, h, "cancel order 456").headers["x-tomato-cache"] == "miss"
    assert ask(c, h, "cancel order 123").headers["x-tomato-cache"] == "hit"


def test_entries_are_team_scoped(make_client):
    c = make_client()
    a, b = cached_key(c), cached_key(c)
    ask(c, a, "What is your refund policy?")
    assert ask(c, b, "What is your refund policy?").headers["x-tomato-cache"] == "miss"


def test_cache_off_by_default_and_bypass_and_refresh(make_client, upstream):
    c = make_client()
    plain = new_key(c)
    ask(c, plain, "hello there")
    assert ask(c, plain, "hello there").headers["x-tomato-cache"] == "off"

    h = cached_key(c)
    ask(c, h, "hello there")
    r = c.post("/v1/chat/completions", headers={**h, "X-Tomato-Cache": "bypass"},
               json={"model": "auto", "messages": [{"role": "user", "content": "hello there"}]})
    assert r.headers["x-tomato-cache"] == "bypass"

    upstream.openai_replies = ["fresh answer"]
    r = c.post("/v1/chat/completions", headers={**h, "X-Tomato-Cache": "refresh"},
               json={"model": "auto", "messages": [{"role": "user", "content": "hello there"}]})
    settle(c)
    assert r.headers["x-tomato-cache"] == "refresh"
    hit = ask(c, h, "hello there")
    assert hit.headers["x-tomato-cache"] == "hit"
    assert hit.json()["choices"][0]["message"]["content"] == "fresh answer"


def test_purge_by_epoch(make_client):
    import asyncio
    c = make_client()
    h = cached_key(c)
    ask(c, h, "What is your refund policy?")
    st = c.app.state.tomato
    key = next(k for k in c.store._kv if k.startswith("team:"))
    team = json.loads(c.store._kv[key][0])
    team["cache_epoch"] = 1
    asyncio.run(c.store.set(key, json.dumps(team)))
    st.teams.invalidate()
    assert ask(c, h, "What is your refund policy?").headers["x-tomato-cache"] == "miss"


def test_stream_miss_is_stored_and_hit_replays_as_sse(make_client, upstream):
    c = make_client()
    h = cached_key(c)
    r1 = chat(c, h, stream=True, messages=[{"role": "user", "content": "say hello"}])
    settle(c)
    assert r1.headers["x-tomato-cache"] == "miss"
    assert any(t.get("cache_stored") for t in traces(c))
    calls = len(upstream.calls)

    r2 = chat(c, h, stream=True, messages=[{"role": "user", "content": "say hello"}],
              stream_options={"include_usage": True})
    assert r2.headers["x-tomato-cache"] == "hit" and len(upstream.calls) == calls
    events = read_sse(r2)
    assert events[-1] == "[DONE]"
    text = "".join((e["choices"][0]["delta"].get("content") or "") for e in events[:-1] if e.get("choices"))
    assert text == "Hello"
    assert ask(c, h, "say hello").json()["choices"][0]["message"]["content"] == "Hello"   # JSON from stream


def test_tool_calls_are_not_cached(make_client, upstream):
    c = make_client()
    h = cached_key(c, policy="best_quality")
    upstream.anthropic_tool_call = True
    tools = [{"type": "function", "function": {"name": "get_order", "parameters": {"type": "object"}}}]
    for _ in range(2):
        r = chat(c, h, tools=tools)
        settle(c)
        assert r.headers["x-tomato-cache"] == "skip:tools"


def test_schema_response_cached_as_clean_json(make_client, upstream):
    c = make_client()
    h = cached_key(c)
    fmt = {"type": "json_schema", "json_schema": {"name": "r", "schema": {
        "type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}}}
    upstream.openai_replies = ['```json\n{"ok": true}\n```']
    r1 = ask(c, h, "is it ok?", response_format=fmt)
    assert r1.status_code == 200 and r1.headers["x-tomato-cache"] == "miss"
    r2 = ask(c, h, "is it ok?", response_format=fmt)
    assert r2.headers["x-tomato-cache"] == "hit"
    assert json.loads(r2.json()["choices"][0]["message"]["content"]) == {"ok": True}
    assert ask(c, h, "is it ok?").headers["x-tomato-cache"] == "miss"     # no response_format: other scope


def test_cache_hit_served_when_budget_exhausted(make_client):
    c = make_client()
    h = cached_key(c, token_budget=10)          # first answer uses 16 tokens
    assert ask(c, h, "What is your refund policy?").status_code == 200
    blocked = ask(c, h, "something new entirely")
    assert blocked.status_code == 429                                      # budget gone...
    assert ask(c, h, "What is your refund policy?").status_code == 200     # ...but hits are free


def test_cache_failures_are_fail_open(make_client, upstream):
    c = make_client()
    h = cached_key(c)
    st = c.app.state.tomato

    class Boom:
        name = "boom"

        async def embed(self, text):
            raise RuntimeError("embedding service down")

    st.cache.embedder = Boom()
    r = ask(c, h, "What is your refund policy?")
    assert r.status_code == 200 and r.headers["x-tomato-cache"] == "miss"
    assert st.cache.stats["errors"] >= 1


def test_slow_index_times_out_to_miss(make_client):
    import asyncio
    c = make_client(cache_lookup_timeout_ms=20.0)
    h = cached_key(c)
    st = c.app.state.tomato

    async def slow(*a, **k):
        await asyncio.sleep(1)

    st.cache.index.search = slow
    r = ask(c, h, "brand new question")
    assert r.status_code == 200 and r.headers["x-tomato-cache"] == "miss"


def test_healthz_reports_cache(make_client):
    c = make_client()
    info = c.get("/healthz").json()["cache"]
    assert info["semantic"] is True and info["index"] == "MemoryVectorIndex" and info["embedder"] == "hashing"


def test_pgvector_index_sql_and_parsing():
    """No Postgres here: checks the SQL we send and how rows are parsed, with a fake pool."""
    import asyncio
    from app.cache.index import PgVectorIndex

    class FakePool:
        def __init__(self):
            self.sql = []

        async def fetchrow(self, sql, *args):
            self.sql.append((sql, args))
            return {"entry": json.dumps({"model": "m"}), "sim": 0.97}

        async def execute(self, sql, *args):
            self.sql.append((sql, args))
            return "DELETE 3"

    idx = PgVectorIndex("postgresql://x", "Hashing", 4)
    assert idx.table == "semantic_cache_hashing_4"
    idx.pool = FakePool()
    entry, sim = asyncio.run(idx.search("t", "s", "123", [0.5, 0.5, 0.5, 0.5]))
    assert entry == {"model": "m"} and sim == 0.97
    sql, args = idx.pool.sql[0]
    assert "team_id = $2 AND scope_hash = $3 AND numsig = $4 AND expires_at > now()" in sql
    assert args[0] == "[0.500000,0.500000,0.500000,0.500000]"
    asyncio.run(idx.add("t", "s", "", [1, 0, 0, 0], {"a": 1}, 60))
    assert idx.pool.sql[1][1][3] == "[1.000000,0.000000,0.000000,0.000000]" and idx.pool.sql[1][1][5] == 60.0
    assert asyncio.run(idx.prune()) == 3
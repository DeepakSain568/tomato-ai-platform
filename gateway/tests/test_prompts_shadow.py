"""Phase 5 prompt registry (gateway side) and Phase 6 shadow traffic, Server-Timing, eval source labels."""
import asyncio
import json
import time

import pytest

from app.shadow import compare, sampled
from conftest import chat, new_key, read_sse

PROMPT = {"id": "prm_1", "name": "refund-agent", "labels": {"production": 1, "staging": 2}, "latest": 2}
V1 = {"version": 1, "messages": [{"role": "system", "content": "You help {{ customer }} with refunds. Be brief."}],
      "model": "gpt-4o-mini", "params": {"temperature": 0.1, "max_tokens": 200}, "response_format": None}
V2 = {"version": 2, "messages": [{"role": "system", "content": "v2 for {{customer}} on {{channel}}"}],
      "model": None, "params": {}, "response_format": None}


def team_id(client, headers):
    st = client.app.state.tomato
    return asyncio.run(st.teams.resolve(headers["Authorization"][7:])).id


def project(client, tid, head=PROMPT, versions=(V1, V2)):
    s = client.store
    asyncio.run(s.set(f"prompt:{tid}:{head['name']}", json.dumps(head)))
    for v in versions:
        asyncio.run(s.set(f"prompt:{tid}:{head['name']}:v{v['version']}", json.dumps(v)))


def traces(client, wait_for=None, timeout=2.0):
    end = time.time() + timeout
    while True:
        rows = list(client.store.streams["tomato:traces"])
        if wait_for is None or wait_for(rows) or time.time() > end:
            return rows
        time.sleep(0.02)


def post(client, headers, body, **h):
    return client.post("/v1/chat/completions", json=body, headers={**headers, **h})


# ------------------------------------------------------------------ prompt registry

def test_prompt_label_renders_messages_and_applies_defaults(make_client, upstream):
    c = make_client()
    h = new_key(c)
    project(c, team_id(c, h))
    r = post(c, h, {"prompt": {"name": "refund-agent", "variables": {"customer": "Asha"}},
                    "messages": [{"role": "user", "content": "where is my refund?"}]})
    assert r.status_code == 200, r.text
    assert r.headers["x-tomato-prompt"] == "refund-agent@v1"
    assert r.headers["x-tomato-model"] == "gpt-4o-mini"            # prompt's model used when caller sets none
    sent = upstream.calls[-1][1]
    assert sent["messages"][0] == {"role": "system", "content": "You help Asha with refunds. Be brief."}
    assert sent["messages"][1]["content"] == "where is my refund?"
    assert sent["temperature"] == 0.1 and sent["max_tokens"] == 200
    t = traces(c, lambda rows: rows)[-1]
    assert t["prompt"] == {"name": "refund-agent", "version": 1, "label": "production", "id": "prm_1"}


def test_caller_settings_win_and_prompt_alone_is_enough(make_client, upstream):
    c = make_client()
    h = new_key(c)
    project(c, team_id(c, h))
    r = post(c, h, {"model": "claude-haiku-4-5", "temperature": 0.9,
                    "prompt": {"name": "refund-agent", "variables": {"customer": "Ravi"}}})
    assert r.status_code == 200, r.text
    assert r.headers["x-tomato-model"] == "claude-haiku-4-5"
    sent = upstream.calls[-1][1]
    assert sent["temperature"] == 0.9


def test_version_label_and_errors(make_client):
    c = make_client()
    h = new_key(c)
    project(c, team_id(c, h))
    ok = post(c, h, {"prompt": {"name": "refund-agent", "version": 2, "variables": {"customer": "A", "channel": "app"}}})
    assert ok.status_code == 200 and ok.headers["x-tomato-prompt"] == "refund-agent@v2"
    latest = post(c, h, {"prompt": {"name": "refund-agent", "label": "latest", "variables": {"customer": "A", "channel": "x"}}})
    assert latest.headers["x-tomato-prompt"] == "refund-agent@v2"
    cases = [
        ({"name": "refund-agent", "label": "staging", "variables": {"customer": "A"}}, 400, "missing_prompt_variables"),
        ({"name": "nope"}, 404, "prompt_not_found"),
        ({"name": "refund-agent", "label": "canary", "variables": {"customer": "A"}}, 404, "prompt_label_not_found"),
        ({"name": "refund-agent", "version": 9}, 404, "prompt_version_not_found"),
        ({"name": "refund-agent", "version": 1, "label": "production"}, 400, "invalid_prompt"),
        ({"name": "Bad Name!"}, 400, "invalid_prompt"),
        ("refund-agent", 400, "invalid_prompt"),
        ({"name": "refund-agent", "variables": {"customer": "x" * 40_000}}, 413, "prompt_variables_too_large"),
    ]
    for ref, status, code in cases:
        r = post(c, h, {"prompt": ref})
        assert (r.status_code, r.json()["error"]["code"]) == (status, code), ref


def test_prompts_are_team_scoped(make_client):
    c = make_client()
    h1, h2 = new_key(c), new_key(c)
    project(c, team_id(c, h1))
    assert post(c, h2, {"prompt": {"name": "refund-agent", "variables": {"customer": "A"}}}).status_code == 404


def test_variables_are_inserted_literally_and_redacted(make_client, upstream):
    c = make_client()
    h = new_key(c)
    project(c, team_id(c, h))
    r = post(c, h, {"prompt": {"name": "refund-agent", "version": 2,
                               "variables": {"customer": "{{channel}} call 9876543210", "channel": "app"}}})
    assert r.status_code == 200
    content = upstream.calls[-1][1]["messages"][0]["content"]
    assert "{{channel}}" in content                       # not re-rendered
    assert "9876543210" not in content and "phone=1" in r.headers["x-tomato-pii-redacted"]


def test_label_move_applies_after_config_change(make_client):
    c = make_client(config_poll_s=0.02)
    h = new_key(c)
    tid = team_id(c, h)
    project(c, tid)
    body = {"prompt": {"name": "refund-agent", "variables": {"customer": "A", "channel": "web"}}}
    assert post(c, h, body).headers["x-tomato-prompt"] == "refund-agent@v1"
    project(c, tid, head={**PROMPT, "labels": {"production": 2}})
    asyncio.run(c.store.incr("config:version", 1000))
    for _ in range(100):
        if post(c, h, body).headers["x-tomato-prompt"] == "refund-agent@v2":
            break
        time.sleep(0.02)
    assert post(c, h, body).headers["x-tomato-prompt"] == "refund-agent@v2"


# ------------------------------------------------------------------ timing / cost / source headers

def test_server_timing_cost_and_eval_source(make_client):
    c = make_client()
    h = new_key(c)
    r = chat(c, {**h, "X-Tomato-Source": "eval", "X-Tomato-Eval-Run": "run_abc123"}, model="gpt-4o-mini")
    timing = dict(part.strip().split(";dur=") for part in r.headers["server-timing"].split(","))
    assert set(timing) == {"provider", "gateway"} and float(timing["gateway"]) >= 0
    assert float(r.headers["x-tomato-cost-inr"]) > 0
    t = traces(c, lambda rows: rows)[-1]
    assert t["source"] == "eval" and t["eval_run"] == "run_abc123"
    chat(c, {**h, "X-Tomato-Source": "whatever", "X-Tomato-Eval-Run": "x; drop"})
    t = traces(c, lambda rows: len(rows) >= 2)[-1]
    assert "source" not in t and "eval_run" not in t


# ------------------------------------------------------------------ shadow traffic

def shadow_rows(rows):
    return [r for r in rows if r.get("source") == "shadow"]


def test_shadow_mirrors_request_without_touching_response(make_client, upstream):
    c = make_client()
    h = new_key(c, shadow_enabled=True, shadow_model="claude-haiku-4-5", shadow_sample_pct=100)
    r = chat(c, h, model="gpt-4o-mini")
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "Hello from openai"
    rows = traces(c, lambda rows: shadow_rows(rows))
    sh = shadow_rows(rows)[0]
    prim = next(x for x in rows if x["trace_id"] == r.headers["x-tomato-trace-id"])
    assert prim["shadowed"] is True and "source" not in prim
    assert sh["shadow_of"] == prim["trace_id"] and sh["model"] == "claude-haiku-4-5" and sh["status"] == "success"
    assert sh["primary"]["model"] == "gpt-4o-mini" and sh["primary"]["cost_inr"] > 0
    assert sh["similarity"] == pytest.approx(0.6667, abs=1e-3) and sh["exact_match"] is False
    assert sh["cost_inr"] > 0 and sh["output_preview"] == "Hello from anthropic"
    hosts = [host for host, body in upstream.calls]
    assert hosts.count("api.anthropic.com") == 1
    assert upstream.calls[-1][1].get("stream") in (None, False)
    # spend includes both calls
    tid = team_id(c, h)
    spent = float(asyncio.run(c.store.get(f"spend:{tid}:{time.strftime('%Y%m', time.gmtime())}")))
    assert spent == pytest.approx(prim["cost_inr"] + sh["cost_inr"], rel=1e-6)


def test_shadow_for_streaming_primary(make_client, upstream):
    c = make_client()
    h = new_key(c, shadow_enabled=True, shadow_model="claude-haiku-4-5", shadow_sample_pct=100)
    r = chat(c, h, stream=True, model="gpt-4o-mini")
    assert read_sse(r)[-1] == "[DONE]"
    sh = shadow_rows(traces(c, lambda rows: shadow_rows(rows)))[0]
    assert sh["status"] == "success" and sh["primary"]["model"] == "gpt-4o-mini"
    assert sh["similarity"] == 0.5                          # [hello] vs [hello, from, anthropic]


def test_shadow_not_used_when_ineligible(make_client, upstream):
    c = make_client()
    h = new_key(c, shadow_enabled=True, shadow_model="claude-haiku-4-5", shadow_sample_pct=100)
    tools = [{"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}}]
    chat(c, h, model="gpt-4o-mini", tools=tools)                       # tools are never shadowed
    chat(c, h, model="claude-haiku-4-5")                                # shadow model == primary
    h0 = new_key(c, shadow_enabled=True, shadow_model="claude-haiku-4-5", shadow_sample_pct=0)
    chat(c, h0, model="gpt-4o-mini")
    hoff = new_key(c, shadow_enabled=False, shadow_model="claude-haiku-4-5", shadow_sample_pct=100)
    chat(c, hoff, model="gpt-4o-mini")
    hbad = new_key(c, shadow_enabled=True, shadow_model="not-in-catalog", shadow_sample_pct=100)
    chat(c, hbad, model="gpt-4o-mini")
    rows = traces(c, lambda rows: len(rows) >= 5)
    time.sleep(0.1)
    assert shadow_rows(list(c.store.streams["tomato:traces"])) == []
    assert c.get("/healthz").json()["shadow"]["started"] == 0
    assert len(rows) >= 5


def test_shadow_failure_is_recorded_but_invisible_to_client(make_client, upstream):
    c = make_client()
    upstream.anthropic_status = 500
    h = new_key(c, shadow_enabled=True, shadow_model="claude-haiku-4-5", shadow_sample_pct=100)
    r = chat(c, h, model="gpt-4o-mini")
    assert r.status_code == 200
    sh = shadow_rows(traces(c, lambda rows: shadow_rows(rows)))[0]
    assert sh["status"] == "all_providers_failed" and sh["http_status"] == 503
    assert "similarity" not in sh and sh["cost_inr"] == 0
    assert c.get("/healthz").json()["shadow"]["failed"] == 1


def test_shadow_capacity_cap_drops_samples(make_client):
    c = make_client(shadow_max_inflight=0)
    h = new_key(c, shadow_enabled=True, shadow_model="claude-haiku-4-5", shadow_sample_pct=100)
    assert chat(c, h, model="gpt-4o-mini").status_code == 200
    info = c.get("/healthz").json()["shadow"]
    assert info["dropped_capacity"] == 1 and info["started"] == 0


def test_shadow_budget_skip(make_client):
    c = make_client()
    h = new_key(c, budget_inr=0.02, shadow_enabled=True, shadow_model="claude-sonnet-4-5", shadow_sample_pct=100)
    # primary reserves ~₹0.006 on gpt-4o-mini; the shadow would reserve ~₹0.13 on sonnet > ₹0.02 budget
    r = chat(c, h, model="gpt-4o-mini", max_tokens=100)
    assert r.status_code == 200
    end = time.time() + 1
    while time.time() < end and c.get("/healthz").json()["shadow"]["inflight"]:
        time.sleep(0.02)
    assert c.get("/healthz").json()["shadow"]["skipped_budget"] == 1
    assert shadow_rows(list(c.store.streams["tomato:traces"])) == []


def test_compare_and_sampling():
    assert compare("Refund approved.", "refund   APPROVED.") == {"similarity": 1.0, "exact_match": True,
                                                                 "json_match": None}
    j = compare('{"decision": "approve", "amount": 10}', '```json\n{"amount": 10, "decision": "approve"}\n```')
    assert j["json_match"] is True and j["exact_match"] is False
    assert compare('{"a": 1}', '{"a": 2}')["json_match"] is False
    assert compare("", "") == {"similarity": 1.0, "exact_match": True, "json_match": None}
    assert sampled("tr_x", 100) and not sampled("tr_x", 0)
    hits = sum(sampled(f"tr_{i}", 10) for i in range(5000))
    assert 400 < hits < 600
    assert sampled("tr_42", 37.5) == sampled("tr_42", 37.5)
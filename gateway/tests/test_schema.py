import json

from conftest import chat, new_key, read_sse

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["refund_approved", "refund_amount"],
          "properties": {"refund_approved": {"type": "boolean"}, "refund_amount": {"type": "number", "minimum": 0}}}
RF = {"type": "json_schema", "json_schema": {"name": "refund_decision", "schema": SCHEMA}}
GOOD = '{"refund_approved": true, "refund_amount": 450}'


def openai_calls(up):
    return [b for h, b in up.calls if h == "api.openai.com"]


def test_valid_output_passes_and_fences_are_cleaned(make_client, upstream):
    c = make_client()
    upstream.openai_replies = ["```json\n" + GOOD + "\n```"]
    r = chat(c, new_key(c), response_format=RF)
    assert r.status_code == 200 and r.headers["x-tomato-schema"] == "valid"
    assert json.loads(r.json()["choices"][0]["message"]["content"]) == {"refund_approved": True, "refund_amount": 450}
    assert len(openai_calls(upstream)) == 1
    assert openai_calls(upstream)[0]["response_format"] == RF           # passed through natively to OpenAI


def test_invalid_output_repaired_once(make_client, upstream):
    c = make_client()
    upstream.openai_replies = ["Yes, the refund is approved.", GOOD]
    r = chat(c, new_key(c), response_format=RF)
    assert r.status_code == 200 and r.headers["x-tomato-schema"] == "repaired"
    calls = openai_calls(upstream)
    assert len(calls) == 2
    repair_turns = calls[1]["messages"][-2:]
    assert repair_turns[0] == {"role": "assistant", "content": "Yes, the refund is approved."}
    assert "not valid JSON" in repair_turns[1]["content"] and "refund_amount" in repair_turns[1]["content"]
    assert r.json()["usage"]["total_tokens"] == 32                    # both calls billed (16 + 16)


def test_schema_violation_errors_are_sent_to_model(make_client, upstream):
    c = make_client()
    upstream.openai_replies = ['{"refund_approved": "yes", "refund_amount": -5}', GOOD]
    r = chat(c, new_key(c), response_format=RF)
    assert r.headers["x-tomato-schema"] == "repaired"
    fix = openai_calls(upstream)[1]["messages"][-1]["content"]
    assert "refund_approved: 'yes' is not of type 'boolean'" in fix
    assert "refund_amount: -5 is less than the minimum of 0" in fix


def test_only_one_repair_then_422(make_client, upstream):
    c = make_client()
    upstream.openai_replies = ["nope", "still nope", GOOD]
    r = chat(c, new_key(c), response_format=RF)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "output_schema_validation_failed"
    assert len(openai_calls(upstream)) == 2                           # exactly one retry


def test_repair_cost_is_charged(make_client, upstream):
    c = make_client()
    h = new_key(c, budget_inr=100)
    upstream.openai_replies = ["bad", GOOD]
    chat(c, h, response_format=RF)
    st = c.app.state.tomato
    import asyncio
    team_id = json.loads(next(v for k, v in c.store._kv.items() if k.startswith("apikey:"))[0])["team_id"]
    spec = next(m for m in st.catalog if m.name == "gpt-4o-mini")
    assert abs(asyncio.run(st.budget.spent(team_id)) - spec.cost_inr(24, 8)) < 1e-9


def test_json_object_mode(make_client, upstream):
    c = make_client()
    upstream.openai_replies = ["[1, 2]", '{"ok": true}']
    r = chat(c, new_key(c), response_format={"type": "json_object"})
    assert r.headers["x-tomato-schema"] == "repaired" and json.loads(r.json()["choices"][0]["message"]["content"]) == {"ok": True}


def test_invalid_schema_rejected_up_front(make_client, upstream):
    c = make_client()
    bad = {"type": "json_schema", "json_schema": {"name": "x", "schema": {"type": "not-a-type"}}}
    r = chat(c, new_key(c), response_format=bad)
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_response_format"
    assert upstream.calls == []


def test_streaming_with_schema_is_validated_then_replayed(make_client, upstream):
    c = make_client()
    upstream.openai_replies = ["oops", GOOD]
    r = chat(c, new_key(c), stream=True, response_format=RF, stream_options={"include_usage": True})
    assert r.headers["content-type"].startswith("text/event-stream") and r.headers["x-tomato-schema"] == "repaired"
    events = read_sse(r)
    text = "".join(e["choices"][0]["delta"].get("content", "") for e in events if e != "[DONE]" and e["choices"])
    assert json.loads(text) == {"refund_approved": True, "refund_amount": 450}
    assert events[-2]["usage"]["total_tokens"] == 32 and events[-1] == "[DONE]"
    assert all(not b.get("stream") for b in openai_calls(upstream))   # fetched whole for validation


def test_anthropic_gets_schema_instruction(make_client, upstream):
    c = make_client()
    upstream.anthropic_replies = [GOOD]
    r = chat(c, new_key(c), model="claude-haiku-4-5", response_format=RF)
    assert r.headers["x-tomato-schema"] == "valid"
    sent = upstream.calls[-1][1]
    assert "response_format" not in sent and "refund_decision" in sent["system"]


def test_tool_call_responses_skip_validation(make_client, upstream):
    c = make_client()
    upstream.anthropic_tool_call = True
    tools = [{"type": "function", "function": {"name": "get_order", "parameters": {"type": "object"}}}]
    r = chat(c, new_key(c), model="claude-haiku-4-5", response_format=RF, tools=tools)
    assert r.status_code == 200 and r.json()["choices"][0]["finish_reason"] == "tool_calls"
    assert "x-tomato-schema" not in r.headers


def test_repair_falls_back_if_provider_fails(make_client, upstream):
    c = make_client()
    upstream.openai_replies = ["bad"]
    upstream.anthropic_replies = [GOOD]
    h = new_key(c)

    orig = upstream.handler
    state = {"n": 0}

    def flaky(req):
        if req.url.host == "api.openai.com":
            state["n"] += 1
            if state["n"] > 1:
                import httpx
                return httpx.Response(503, json={"error": {"message": "down"}})
        return orig(req)

    c.app.state.tomato.providers["openai"].client._transport.handler = flaky
    r = chat(c, h, response_format=RF)
    assert r.status_code == 200 and r.headers["x-tomato-schema"] == "repaired"
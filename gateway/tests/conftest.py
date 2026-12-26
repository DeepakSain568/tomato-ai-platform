"""Test harness: the real gateway + real OpenAI/Anthropic adapters, with the upstream HTTP APIs
faked by httpx.MockTransport. No network, no API keys, no Redis needed."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.store import MemoryStore


class FakeClock:
    def __init__(self, t: float = 1_700_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def sse(events: list) -> bytes:
    out = []
    for e in events:
        out.append(f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n")
    return "".join(out).encode()


def anthropic_sse(events: list[dict]) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


class FakeUpstreams:
    """Programmable fake OpenAI + Anthropic. Set `openai_status` / `anthropic_status` to fail them."""

    def __init__(self):
        self.openai_status = 200
        self.anthropic_status = 200
        self.anthropic_tool_call = False
        self.openai_replies: list[str] = []      # queued non-stream contents (popped per call)
        self.anthropic_replies: list[str] = []
        self.calls: list[tuple[str, dict]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        host = request.url.host
        self.calls.append((host, body))
        if host == "api.openai.com":
            if self.openai_status != 200:
                return httpx.Response(self.openai_status, json={"error": {"message": "upstream down"}})
            return self._openai(body)
        if self.anthropic_status != 200:
            return httpx.Response(self.anthropic_status, json={"type": "error", "error": {"message": "overloaded"}})
        return self._anthropic(body)

    def _openai(self, body):
        if body.get("stream"):
            base = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": body["model"]}
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse([
                {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
                {**base, "choices": [{"index": 0, "delta": {"content": "Hello"}, "finish_reason": None}]},
                {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                {**base, "choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10}},
                "[DONE]",
            ]))
        content = self.openai_replies.pop(0) if self.openai_replies else "Hello from openai"
        return httpx.Response(200, json={
            "id": "c1", "object": "chat.completion", "created": 1, "model": body["model"],
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}})

    def _anthropic(self, body):
        tool = self.anthropic_tool_call and body.get("tools")
        if body.get("stream"):
            ev = [{"type": "message_start", "message": {"id": "msg_1", "usage": {"input_tokens": 20, "output_tokens": 1}}}]
            if tool:
                ev += [{"type": "content_block_start", "index": 0,
                        "content_block": {"type": "tool_use", "id": "toolu_1", "name": "get_order", "input": {}}},
                       {"type": "content_block_delta", "index": 0,
                        "delta": {"type": "input_json_delta", "partial_json": "{\"order_id\": "}},
                       {"type": "content_block_delta", "index": 0,
                        "delta": {"type": "input_json_delta", "partial_json": "\"ORD1\"}"}},
                       {"type": "content_block_stop", "index": 0},
                       {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 15}}]
            else:
                ev += [{"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                       {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hi"}},
                       {"type": "content_block_stop", "index": 0},
                       {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 3}}]
            ev.append({"type": "message_stop"})
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=anthropic_sse(ev))
        content = ([{"type": "tool_use", "id": "toolu_1", "name": "get_order", "input": {"order_id": "ORD1"}}]
                   if tool else [{"type": "text", "text": self.anthropic_replies.pop(0) if self.anthropic_replies
                                  else "Hello from anthropic"}])
        return httpx.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "content": content,
            "stop_reason": "tool_use" if tool else "end_turn", "usage": {"input_tokens": 20, "output_tokens": 6}})


@pytest.fixture
def upstream():
    return FakeUpstreams()


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def make_client(upstream, clock):
    clients = []

    def _make(**overrides):
        s = Settings()
        s.eval_mode = True
        s.redis_url = ""
        s.mock_providers = ""
        s.openai_api_key, s.anthropic_api_key = "sk-test", "ak-test"
        s.openai_base_url, s.anthropic_base_url = "https://api.openai.com/v1", "https://api.anthropic.com"
        s.backoff_base_s = 0.0
        s.models_json = ""
        s.bootstrap_teams_json = ""
        for k, v in overrides.items():
            setattr(s, k, v)
        store = MemoryStore(clock)

        async def no_sleep(_):
            return None

        app = create_app(s, store=store, transport=httpx.MockTransport(upstream.handler), clock=clock, sleep=no_sleep)
        c = TestClient(app)
        c.__enter__()
        c.store = store
        clients.append(c)
        return c

    yield _make
    for c in clients:
        c.__exit__(None, None, None)


def new_key(client, rpm=60, budget_inr=1000.0, **extra) -> dict:
    """Creates a team the way the control plane would (projection into the store)."""
    import asyncio
    from app.teams import Team, TeamRegistry
    st = client.app.state.tomato
    team = Team(id=TeamRegistry.new_id(), name="t", rpm=rpm, budget_inr=budget_inr, **extra)
    key = asyncio.run(st.teams.create(team))
    return {"Authorization": f"Bearer {key}"}


def chat(client, headers, stream=False, **body):
    payload = {"model": "auto", "messages": [{"role": "user", "content": "hello"}], **body}
    if stream:
        payload["stream"] = True
    return client.post("/v1/chat/completions", json=payload, headers=headers)


def read_sse(resp) -> list:
    out = []
    for line in resp.text.splitlines():
        if line.startswith("data: "):
            d = line[6:]
            out.append(d if d == "[DONE]" else json.loads(d))
    return out
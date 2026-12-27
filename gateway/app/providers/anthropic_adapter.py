"""Anthropic Messages API adapter. Translates OpenAI chat format <-> Anthropic format,
including tools, tool results and streaming events."""
import json
import time
from typing import AsyncIterator

import httpx

from ..pipeline.guardrails.schema import instruction, parse_response_format
from .base import Provider, ProviderError, iter_sse_data, raise_for_status, transport_error

DEFAULT_MAX_TOKENS = 1024
STOP_REASON = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length",
               "tool_use": "tool_calls", "pause_turn": "stop", "refusal": "content_filter"}


def _text_of(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")


def _blocks(content) -> list[dict]:
    text = _text_of(content)
    return [{"type": "text", "text": text}] if text else []


def to_anthropic(model: str, req: dict, stream: bool) -> dict:
    system_parts, messages = [], []

    def push(role: str, blocks: list[dict]):
        if not blocks:
            return
        if messages and messages[-1]["role"] == role:   # Anthropic needs alternating roles
            messages[-1]["content"].extend(blocks)
        else:
            messages.append({"role": role, "content": list(blocks)})

    for m in req.get("messages", []):
        role = m.get("role")
        if role in ("system", "developer"):
            system_parts.append(_text_of(m.get("content")))
        elif role == "user":
            push("user", _blocks(m.get("content")))
        elif role == "assistant":
            blocks = _blocks(m.get("content"))
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {})
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {"_raw": fn.get("arguments")}
                blocks.append({"type": "tool_use", "id": tc["id"], "name": fn.get("name"), "input": args})
            push("assistant", blocks)
        elif role == "tool":
            push("user", [{"type": "tool_result", "tool_use_id": m.get("tool_call_id"),
                           "content": _text_of(m.get("content"))}])

    body = {
        "model": model,
        "messages": messages,
        "max_tokens": req.get("max_tokens") or req.get("max_completion_tokens") or DEFAULT_MAX_TOKENS,
    }
    try:
        spec = parse_response_format(req.get("response_format"))
    except ValueError:
        spec = None
    if spec:   # Anthropic has no response_format: ask for JSON in the system prompt; the gateway validates
        system_parts.append(instruction(spec))
    if system_parts:
        body["system"] = "\n\n".join(p for p in system_parts if p)
    for k in ("temperature", "top_p"):
        if req.get(k) is not None:
            body[k] = req[k]
    stop = req.get("stop")
    if stop:
        body["stop_sequences"] = [stop] if isinstance(stop, str) else list(stop)

    tool_choice = req.get("tool_choice")
    if req.get("tools") and tool_choice != "none":
        body["tools"] = [{
            "name": t["function"]["name"],
            "description": t["function"].get("description", ""),
            "input_schema": t["function"].get("parameters") or {"type": "object", "properties": {}},
        } for t in req["tools"] if t.get("type", "function") == "function"]
        if tool_choice == "required":
            body["tool_choice"] = {"type": "any"}
        elif isinstance(tool_choice, dict) and tool_choice.get("function"):
            body["tool_choice"] = {"type": "tool", "name": tool_choice["function"]["name"]}
        if req.get("parallel_tool_calls") is False:
            body.setdefault("tool_choice", {"type": "auto"})["disable_parallel_tool_use"] = True
    if stream:
        body["stream"] = True
    return body


def _usage(inp: int, out: int) -> dict:
    return {"prompt_tokens": inp, "completion_tokens": out, "total_tokens": inp + out}


def to_openai(msg: dict, model: str) -> dict:
    text, tool_calls = [], []
    for block in msg.get("content", []):
        if block.get("type") == "text":
            text.append(block.get("text", ""))
        elif block.get("type") == "tool_use":
            tool_calls.append({"id": block["id"], "type": "function",
                               "function": {"name": block["name"], "arguments": json.dumps(block.get("input", {}))}})
    message = {"role": "assistant", "content": "".join(text) or None}
    if tool_calls:
        message["tool_calls"] = tool_calls
    u = msg.get("usage", {})
    return {
        "id": "chatcmpl-" + msg.get("id", ""),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": message,
                     "finish_reason": STOP_REASON.get(msg.get("stop_reason"), "stop")}],
        "usage": _usage(u.get("input_tokens", 0), u.get("output_tokens", 0)),
    }


class AnthropicProvider(Provider):
    name = "anthropic"

    def __init__(self, api_key: str, base_url: str, client: httpx.AsyncClient):
        self.base_url = base_url.rstrip("/")
        self.client = client
        self.headers = {
    "x-api-key": api_key,
    "Authorization": f"Bearer {api_key}",
    "anthropic-version": "2023-06-01",
}


    async def complete(self, model: str, req: dict) -> dict:
        try:
            resp = await self.client.post(f"{self.base_url}/v1/messages",
                                          json=to_anthropic(model, req, False), headers=self.headers)
        except httpx.HTTPError as e:
            raise transport_error(self.name, e) from e
        await raise_for_status(self.name, resp)
        return to_openai(resp.json(), model)

    async def stream(self, model: str, req: dict) -> AsyncIterator[dict]:
        created = int(time.time())
        msg_id, inp, out = "", 0, 0
        tool_index: dict[int, int] = {}   # anthropic block index -> openai tool_calls index

        def chunk(delta: dict, finish=None) -> dict:
            return {"id": "chatcmpl-" + msg_id, "object": "chat.completion.chunk", "created": created,
                    "model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

        try:
            async with self.client.stream("POST", f"{self.base_url}/v1/messages",
                                          json=to_anthropic(model, req, True), headers=self.headers) as resp:
                await raise_for_status(self.name, resp)
                async for data in iter_sse_data(resp):
                    ev = json.loads(data)
                    t = ev.get("type")
                    if t == "message_start":
                        m = ev["message"]
                        msg_id = m.get("id", "")
                        inp = m.get("usage", {}).get("input_tokens", 0)
                        out = m.get("usage", {}).get("output_tokens", 0)
                        yield chunk({"role": "assistant", "content": ""})
                    elif t == "content_block_start":
                        block = ev["content_block"]
                        if block.get("type") == "tool_use":
                            i = tool_index[ev["index"]] = len(tool_index)
                            yield chunk({"tool_calls": [{"index": i, "id": block["id"], "type": "function",
                                                         "function": {"name": block["name"], "arguments": ""}}]})
                        elif block.get("type") == "text" and block.get("text"):
                            yield chunk({"content": block["text"]})
                    elif t == "content_block_delta":
                        d = ev["delta"]
                        if d.get("type") == "text_delta":
                            yield chunk({"content": d.get("text", "")})
                        elif d.get("type") == "input_json_delta" and ev["index"] in tool_index:
                            yield chunk({"tool_calls": [{"index": tool_index[ev["index"]],
                                                         "function": {"arguments": d.get("partial_json", "")}}]})
                    elif t == "message_delta":
                        out = ev.get("usage", {}).get("output_tokens", out)
                        reason = ev.get("delta", {}).get("stop_reason")
                        if reason:
                            yield chunk({}, STOP_REASON.get(reason, "stop"))
                    elif t == "message_stop":
                        yield {"id": "chatcmpl-" + msg_id, "object": "chat.completion.chunk", "created": created,
                               "model": model, "choices": [], "usage": _usage(inp, out)}
                        break
                    elif t == "error":
                        err = ev.get("error", {})
                        status = 529 if err.get("type") == "overloaded_error" else 502
                        raise ProviderError(self.name, status, err.get("message", "stream error"))
        except httpx.HTTPError as e:
            raise transport_error(self.name, e) from e

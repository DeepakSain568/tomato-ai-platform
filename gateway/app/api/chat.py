"""POST /v1/chat/completions: the hot path.

auth -> prompt (registry) -> validate -> rpm limit -> PII redaction -> blocked topics -> response cache (exact, semantic)
-> route -> budget reserve -> provider (retry / fallback / circuit breaker / chaos)
-> JSON-schema validation (+1 repair) -> respond (JSON or SSE) -> reconcile budget -> cache write
-> async trace -> (sampled) shadow call in the background.
Everything after the PII step (cache, providers, traces) only ever sees redacted text.
A cache hit costs nothing, so it is served even when the team's budget is exhausted.
"""
import copy
import json
import re
import time
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..pipeline.budget import estimate_cost
from ..pipeline.guardrails.pii import Redactor, redact_text
from ..pipeline.guardrails.schema import parse_response_format, repair_request, validate
from ..pipeline.guardrails.topics import find_blocked_topic
from ..pipeline.limits import check_rpm
from ..prompts import PromptError, apply_prompt
from ..routing.chaos import parse_chaos
from ..routing.executor import AllProvidersFailed, ClientRequestError
from ..teams import hash_key
from .errors import error

router = APIRouter()
PREVIEW_CHARS = 1000
EVAL_RUN = re.compile(r"^run_[a-f0-9]{6,32}$")


def _timing(provider_ms: float, total_ms: float) -> str:
    """Server-Timing header: lets clients (and the load test) measure gateway overhead per request."""
    return f"provider;dur={provider_ms:.1f}, gateway;dur={max(total_ms - provider_ms, 0.0):.1f}"


def _launch_shadow(st, shadow_spec, team, body, trace, text, latency_ms, provider_ms, cost):
    if shadow_spec is None:
        return
    primary = {"trace_id": trace["trace_id"], "provider": trace.get("provider"), "model": trace.get("model"),
               "provider_ms": round(provider_ms, 2), "latency_ms": round(latency_ms, 2), "cost_inr": round(cost, 6),
               "text": text, "prompt": trace.get("prompt")}
    trace["shadowed"] = st.shadow.launch(shadow_spec, team, body, primary)


def _usage(spec, usage: dict | None) -> tuple[int, int, float]:
    usage = usage or {}
    p, c = int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
    return p, c, spec.cost_inr(p, c)


def _last_user_text(messages: list[dict]) -> str:
    for m in reversed(messages):
        if m.get("role") == "user":
            c = m.get("content")
            return c if isinstance(c, str) else " ".join(
                p.get("text", "") for p in (c or []) if isinstance(p, dict))
    return ""


def _message(resp: dict) -> dict:
    return ((resp.get("choices") or [{}])[0]).get("message") or {}


def _sse_from_response(resp: dict, want_usage: bool):
    """Replays a complete (validated) response as OpenAI-style SSE chunks."""
    base = {"id": resp.get("id", "chatcmpl"), "object": "chat.completion.chunk",
            "created": resp.get("created", int(time.time())), "model": resp.get("model")}
    choice = (resp.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    delta = {"role": "assistant", "content": msg.get("content") or ""}
    if msg.get("tool_calls"):
        delta["tool_calls"] = [{"index": i, **tc} for i, tc in enumerate(msg["tool_calls"])]
    yield f"data: {json.dumps({**base, 'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]})}\n\n"
    fin = {"index": 0, "delta": {}, "finish_reason": choice.get("finish_reason", "stop")}
    yield f"data: {json.dumps({**base, 'choices': [fin]})}\n\n"
    if want_usage:
        yield f"data: {json.dumps({**base, 'choices': [], 'usage': resp.get('usage')})}\n\n"
    yield "data: [DONE]\n\n"


def _serve_hit(hit, trace, headers, stream, want_usage, finish, t0):
    """Cache hit: no provider call, no budget charge. Usage reports 0 billed tokens."""
    entry = hit.entry
    resp = copy.deepcopy(entry["response"])
    resp.update(id="chatcmpl-" + trace["trace_id"][3:], created=int(time.time()), model=entry["model"],
                usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
    trace["cache"] = "hit"
    overhead_ms = round((time.perf_counter() - t0) * 1000, 2)
    headers.update({"X-Tomato-Cache": "hit", "X-Tomato-Cache-Type": hit.kind,
                    "Server-Timing": _timing(0.0, overhead_ms), "X-Tomato-Cost-Inr": "0.000000",
                    "X-Tomato-Cache-Similarity": f"{hit.similarity:.4f}",
                    "X-Tomato-Provider": entry["provider"], "X-Tomato-Model": entry["model"],
                    "X-Tomato-Fallback": "false"})
    finish("success", 200, cache_hit=True, cache_type=hit.kind, cache_similarity=hit.similarity,
           provider=entry["provider"], model=entry["model"], fallback=False, prompt_tokens=0, completion_tokens=0,
           cost_inr=0.0, cost_saved_inr=entry.get("cost_inr", 0.0), provider_ms=0.0,
           overhead_ms=overhead_ms,
           output_preview=redact_text(_message(resp).get("content") or "")[:PREVIEW_CHARS])
    if stream:
        headers.update({"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        return StreamingResponse(_sse_from_response(resp, want_usage), media_type="text/event-stream",
                                 headers=headers)
    return JSONResponse(resp, headers=headers)


_CHAT_DOC = {
    "security": [{"TeamKey": []}],
    "parameters": [
        {"name": "X-Tomato-Route", "in": "header", "required": False, "schema": {"type": "string"},
         "description": "Use the team's routing policy for this route name"},
        {"name": "X-Tomato-Cache", "in": "header", "required": False,
         "schema": {"type": "string", "enum": ["bypass", "refresh"]}, "description": "Skip the response cache"},
    ],
    "requestBody": {"required": True, "content": {"application/json": {
        "schema": {"type": "object", "required": ["messages"], "properties": {
            "model": {"type": "string", "description": "Catalog model name, or \"auto\" for the team policy"},
            "messages": {"type": "array", "items": {"type": "object"}},
            "stream": {"type": "boolean"},
            "prompt": {"type": "object", "description": "Prompt registry reference: {name, label|version, variables}"},
            "response_format": {"type": "object"}}},
        "example": {"model": "auto", "messages": [{"role": "user", "content": "Say hello in one line"}]}}}},
}


@router.post("/v1/chat/completions", openapi_extra=_CHAT_DOC,
             summary="Chat completion (OpenAI-compatible, JSON or SSE)")
async def chat_completions(request: Request):
    st = request.app.state.tomato
    t0 = time.perf_counter()
    trace = {"trace_id": "tr_" + uuid.uuid4().hex[:16], "ts": time.time(), "cache_hit": False}

    def finish(status: str, http_status: int, **kw):
        trace.update(status=status, http_status=http_status,
                     latency_ms=round((time.perf_counter() - t0) * 1000, 2), **kw)
        for a in trace.get("attempts") or []:
            if "error" in a:
                a["error"] = redact_text(a["error"])
        st.tracer.emit(dict(trace))

    # 1. auth
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return error(401, "Missing Authorization: Bearer <key>", "authentication_error", "missing_api_key")
    api_key = auth[7:].strip()
    team = await st.teams.resolve(api_key)
    if team is None:
        return error(401, "Invalid API key", "authentication_error", "invalid_api_key")
    trace["team_id"] = team.id
    if request.headers.get("x-tomato-source") == "eval":          # label only (evals, dashboards)
        trace["source"] = "eval"
        run_id = request.headers.get("x-tomato-eval-run", "")
        if EVAL_RUN.match(run_id):
            trace["eval_run"] = run_id

    # 2. request validation (+ prompt registry: render the referenced prompt version in front of `messages`)
    try:
        raw_body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return error(400, "Body must be JSON", "invalid_request_error", "invalid_json")
    prompt_header = None
    if isinstance(raw_body, dict) and raw_body.get("prompt") is not None:
        if raw_body.get("messages") is not None and not isinstance(raw_body["messages"], list):
            return error(400, "`messages` must be an array", "invalid_request_error", "invalid_messages")
        try:
            meta, doc, variables = await st.prompts.resolve(team.id, raw_body["prompt"])
            raw_body = apply_prompt(raw_body, doc, variables)
        except PromptError as e:
            return error(e.status, e.message, "invalid_request_error", e.code)
        trace["prompt"] = meta
        prompt_header = f"{meta['name']}@v{meta['version']}"
    if not isinstance(raw_body, dict) or not isinstance(raw_body.get("messages"), list) or not raw_body["messages"]:
        return error(400, "`messages` must be a non-empty array", "invalid_request_error", "invalid_messages")
    try:
        schema_spec = parse_response_format(raw_body.get("response_format"))
    except ValueError as e:
        return error(400, str(e), "invalid_request_error", "invalid_response_format")
    stream = bool(raw_body.get("stream"))
    want_usage = bool((raw_body.get("stream_options") or {}).get("include_usage"))
    trace.update(requested_model=raw_body.get("model"), stream=stream)

    # 3. per-key rate limit
    ok, retry_after = await check_rpm(st.store, hash_key(api_key), team.rpm, st.clock())
    if not ok:
        finish("rate_limited", 429)
        return error(429, f"Rate limit of {team.rpm} requests/minute exceeded for this key",
                     "rate_limit_error", "rpm_limit_exceeded", {"Retry-After": str(retry_after)})

    # 4. PII redaction: from here on only the redacted body exists
    redactor = Redactor()
    body = redactor.request(raw_body)
    del raw_body
    trace.update(pii=dict(redactor.counts), input_preview=_last_user_text(body["messages"])[:PREVIEW_CHARS])
    headers = {"X-Tomato-Trace-Id": trace["trace_id"]}
    if prompt_header:
        headers["X-Tomato-Prompt"] = prompt_header
    if redactor.counts:
        headers["X-Tomato-PII-Redacted"] = redactor.summary

    # 5. blocked topics (no provider call)
    topic = find_blocked_topic(body["messages"], team.blocked_topics)
    if topic:
        finish("blocked", 400, blocked_topic=topic)
        return error(400, f"Request blocked by policy: topic '{topic}' is not allowed for this team",
                     "policy_violation", "blocked_topic", headers)

    # 6. response cache
    route = request.headers.get("x-tomato-route")
    plan = st.cache.plan(team, body, route, request.headers.get("x-tomato-cache"))
    trace["cache"] = plan.status
    headers["X-Tomato-Cache"] = plan.status
    if plan.read:
        hit = await st.cache.lookup(plan, team)
        if hit is not None:
            return _serve_hit(hit, trace, headers, stream, want_usage, finish, t0)
        trace["cache"] = headers["X-Tomato-Cache"] = "miss"

    # 7. routing
    policy, candidates = await st.router.candidates(body.get("model"), team, route)
    if not candidates:
        return error(400, "No models available for this team", "invalid_request_error", "no_models")
    trace.update(route=route, policy=policy)

    # 8. budgets: token cap + reserve estimated ₹
    if await st.budget.tokens_exhausted(team):
        finish("budget_exceeded", 429)
        return error(429, "Monthly token budget exhausted", "insufficient_quota", "token_budget_exceeded")
    reserved = estimate_cost(candidates[0], body)
    if not await st.budget.reserve(team, reserved):
        finish("budget_exceeded", 429)
        return error(429, f"Monthly budget of ₹{team.budget_inr:g} exhausted", "insufficient_quota",
                     "budget_exceeded")

    # 9. provider call with fallback. Schema-validated requests are always fetched whole
    #    (the output must be complete to validate) and replayed as SSE if the client streamed.
    chaos = parse_chaos(request.headers.get("x-tomato-chaos")) if st.settings.eval_mode else set()
    upstream_stream = stream and schema_spec is None
    try:
        out = await st.executor.run(candidates, body, upstream_stream, chaos)
    except ClientRequestError as e:
        await st.budget.reconcile(team, reserved, 0.0)
        finish("client_error", e.err.status, attempts=e.attempts)
        return error(e.err.status, redact_text(e.err.message), "invalid_request_error", "provider_rejected_request")
    except AllProvidersFailed as e:
        await st.budget.reconcile(team, reserved, 0.0)
        finish("all_providers_failed", 503, attempts=e.attempts)
        return error(503, "All providers failed or are unavailable", "api_error", "all_providers_failed",
                     {"Retry-After": "5", **headers})

    spec = out.spec
    attempts = list(out.attempts)
    trace.update(provider=spec.provider, model=spec.name, fallback=out.fallback, attempts=attempts)
    headers.update({"X-Tomato-Provider": spec.provider, "X-Tomato-Model": spec.name,
                    "X-Tomato-Fallback": str(out.fallback).lower()})
    shadow_spec = st.shadow.selected(team, body, trace["trace_id"], spec.name)

    # 10a. complete response (+ schema validation / repair)
    if not upstream_stream:
        resp = out.response
        p, c, cost = _usage(spec, resp.get("usage"))
        provider_ms = out.provider_ms

        if schema_spec is not None and not _message(resp).get("tool_calls"):
            obj, errors = validate(schema_spec, _message(resp).get("content"))
            schema_state = "valid"
            if errors:
                trace["schema_errors"] = errors
                repair_body = repair_request(body, _message(resp).get("content"), errors, schema_spec)
                repair_reserve = estimate_cost(spec, repair_body)
                repaired = None
                if await st.budget.reserve(team, repair_reserve):
                    order = [spec] + [m for m in candidates if m is not spec]
                    try:
                        r2 = await st.executor.run(order, repair_body, False, chaos)
                        attempts += r2.attempts
                        p2, c2, cost2 = _usage(r2.spec, r2.response.get("usage"))
                        p, c, cost, provider_ms = p + p2, c + c2, cost + cost2, provider_ms + r2.provider_ms
                        repaired = r2.response
                    except (AllProvidersFailed, ClientRequestError) as e:
                        attempts += getattr(e, "attempts", [])
                    await st.budget.reconcile(team, repair_reserve, 0.0)   # actual cost reconciled below
                if repaired is not None:
                    obj, errors = validate(schema_spec, _message(repaired).get("content"))
                    resp = repaired if not errors else resp
                schema_state = "repaired" if not errors else "failed"
            trace["schema"] = schema_state
            headers["X-Tomato-Schema"] = schema_state
            if errors:
                await st.budget.reconcile(team, reserved, cost, p + c)
                finish("schema_validation_failed", 422, prompt_tokens=p, completion_tokens=c,
                       cost_inr=round(cost, 6), schema_errors=errors, provider_ms=round(provider_ms, 2))
                return error(422, "Model output did not match response_format after one repair attempt: "
                             + "; ".join(errors), "invalid_response_error", "output_schema_validation_failed",
                             headers)
            _message(resp)["content"] = json.dumps(obj, ensure_ascii=False)   # clean JSON (no fences/prose)

        resp["model"] = spec.name
        resp["usage"] = {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}
        await st.budget.reconcile(team, reserved, cost, p + c)
        total_ms = (time.perf_counter() - t0) * 1000
        if st.cache.store_later(plan, team, resp, spec.provider, spec.name, cost):
            trace["cache_stored"] = True
        headers.update({"Server-Timing": _timing(provider_ms, total_ms), "X-Tomato-Cost-Inr": f"{cost:.6f}"})
        _launch_shadow(st, shadow_spec, team, body, trace, _message(resp).get("content") or "", total_ms,
                       provider_ms, cost)
        finish("success", 200, prompt_tokens=p, completion_tokens=c, cost_inr=round(cost, 6),
               provider_ms=round(provider_ms, 2), overhead_ms=round(total_ms - provider_ms, 2),
               output_preview=redact_text(_message(resp).get("content") or "")[:PREVIEW_CHARS])
        if stream:
            headers.update({"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
            return StreamingResponse(_sse_from_response(resp, want_usage), media_type="text/event-stream",
                                     headers=headers)
        return JSONResponse(resp, headers=headers)

    # 10b. streaming (SSE). The provider already produced its first chunk, so it is committed.
    async def sse():
        usage, provider_ms, status, preview = None, out.provider_ms, "success", []
        full, full_len, finish_reason, tool_calls = [], 0, None, False
        collect = plan.write or shadow_spec is not None
        try:
            chunk = out.first_chunk
            while True:
                if chunk.get("usage") and not chunk.get("choices"):
                    usage = chunk["usage"]
                    if want_usage:
                        chunk["model"] = spec.name
                        yield f"data: {json.dumps(chunk)}\n\n"
                else:
                    chunk["model"] = spec.name
                    if chunk.get("usage") is None:
                        chunk.pop("usage", None)
                    for ch in chunk.get("choices") or []:
                        delta = ch.get("delta") or {}
                        piece = delta.get("content")
                        tool_calls = tool_calls or bool(delta.get("tool_calls"))
                        finish_reason = ch.get("finish_reason") or finish_reason
                        if piece:
                            if sum(map(len, preview)) < PREVIEW_CHARS:
                                preview.append(piece)
                            if collect and full_len <= st.cache.max_response_chars:
                                full.append(piece)
                                full_len += len(piece)
                    yield f"data: {json.dumps(chunk)}\n\n"
                t = time.perf_counter()
                try:
                    chunk = await out.rest.__anext__()
                except StopAsyncIteration:
                    break
                finally:
                    provider_ms += (time.perf_counter() - t) * 1000
        except Exception as e:  # noqa: BLE001  (mid-stream failure: cannot fall back after bytes were sent)
            status = "stream_error"
            err = {"error": {"message": f"upstream stream failed: {redact_text(str(e))}", "type": "api_error",
                             "code": "stream_error"}}
            yield f"data: {json.dumps(err)}\n\n"
        finally:
            p, c, cost = _usage(spec, usage)
            try:
                await st.budget.reconcile(team, reserved, cost if usage else reserved, p + c)
            except Exception:  # noqa: BLE001
                pass
            total_ms = (time.perf_counter() - t0) * 1000
            if status == "success" and usage and not tool_calls and plan.write:
                whole = {"id": "chatcmpl-cached", "object": "chat.completion", "created": int(time.time()),
                         "model": spec.name, "usage": usage,
                         "choices": [{"index": 0, "message": {"role": "assistant", "content": "".join(full)},
                                      "finish_reason": finish_reason}]}
                if full_len <= st.cache.max_response_chars and st.cache.store_later(
                        plan, team, whole, spec.provider, spec.name, cost):
                    trace["cache_stored"] = True
            if status == "success" and not tool_calls:
                _launch_shadow(st, shadow_spec, team, body, trace, "".join(full), total_ms, provider_ms, cost)
            finish(status, 200, prompt_tokens=p, completion_tokens=c, cost_inr=round(cost, 6),
                   provider_ms=round(provider_ms, 2), overhead_ms=round(total_ms - provider_ms, 2),
                   output_preview=redact_text("".join(preview))[:PREVIEW_CHARS])
        yield "data: [DONE]\n\n"

    headers.update({"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    return StreamingResponse(sse(), media_type="text/event-stream", headers=headers)
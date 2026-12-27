"""Shadow traffic (Phase 6): mirror a sample of a team's successful requests to a candidate model.

* The shadow call runs in the background after the primary response is built: it never changes the
  client's response and never adds latency to it.
* It sees the same post-redaction request as the primary (never raw PII), non-streaming, with no fallback
  and no chaos. Requests with tools or n > 1 are not shadowed.
* Shadow calls cost real money: each one reserves its estimated cost against the team budget and is skipped
  when the budget cannot cover it. In-flight shadow calls are capped per gateway; extra samples are dropped.
* Each shadow call emits a trace with source="shadow", the primary trace id, and a comparison
  (text similarity, exact match, JSON equality). Dashboard stats exclude shadow traces.
"""
import asyncio
import copy
import hashlib
import json
import re
import time
import uuid
from difflib import SequenceMatcher

from .pipeline.budget import estimate_cost
from .pipeline.guardrails.pii import redact_text
from .routing.executor import AllProvidersFailed, ClientRequestError

PREVIEW_CHARS = 1000
_WORD = re.compile(r"\w+|[^\w\s]", re.UNICODE)
_NOT_JSON = object()


def sampled(trace_id: str, pct: float) -> bool:
    """Deterministic per trace id, so a retry of the same trace makes the same decision."""
    if pct <= 0:
        return False
    if pct >= 100:
        return True
    return int(hashlib.sha256(trace_id.encode()).hexdigest()[:8], 16) % 10_000 < pct * 100


def _json(text: str):
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[4:] if t.lower().startswith("json") else t
    try:
        return json.loads(t)
    except (ValueError, TypeError):
        return _NOT_JSON


def compare(primary: str, shadow: str) -> dict:
    """similarity: token-level ratio in [0, 1] on case-folded text (first 800 tokens)."""
    a, b = _WORD.findall((primary or "").casefold())[:800], _WORD.findall((shadow or "").casefold())[:800]
    exact = a == b
    sim = 1.0 if exact else SequenceMatcher(None, a, b, autojunk=False).ratio()
    ja, jb = _json(primary), _json(shadow)
    json_match = None if ja is _NOT_JSON or jb is _NOT_JSON else ja == jb
    return {"similarity": round(sim, 4), "exact_match": exact, "json_match": json_match}


def _content(resp: dict) -> str:
    msg = ((resp.get("choices") or [{}])[0]).get("message") or {}
    return msg.get("content") or ""


class ShadowRunner:
    def __init__(self, state, max_inflight: int = 16):
        self.st, self.max_inflight = state, max_inflight
        self.inflight = 0
        self.counts = {"started": 0, "dropped_capacity": 0, "skipped_budget": 0, "failed": 0}
        self._tasks: set[asyncio.Task] = set()

    def target(self, team, body: dict, primary_model: str | None):
        """The shadow model spec if this request is eligible, else None (sampling is separate)."""
        if not getattr(team, "shadow_enabled", False) or not team.shadow_model:
            return None
        if body.get("tools") or int(body.get("n") or 1) > 1 or team.shadow_model == primary_model:
            return None
        return next((m for m in self.st.catalog if m.name == team.shadow_model
                     and m.provider in self.st.providers), None)

    def selected(self, team, body: dict, trace_id: str, primary_model: str | None):
        spec = self.target(team, body, primary_model)
        return spec if spec is not None and sampled(trace_id, float(team.shadow_sample_pct or 0)) else None

    def launch(self, spec, team, body: dict, primary: dict) -> bool:
        if self.inflight >= self.max_inflight:
            self.counts["dropped_capacity"] += 1
            return False
        self.inflight += 1
        self.counts["started"] += 1
        task = asyncio.get_running_loop().create_task(self._run(spec, team, copy.deepcopy(body), primary))
        self._tasks.add(task)
        task.add_done_callback(self._done)
        return True

    def _done(self, task):
        self._tasks.discard(task)
        self.inflight -= 1

    async def _run(self, spec, team, body: dict, primary: dict) -> None:
        st = self.st
        req = {k: v for k, v in body.items() if k not in ("stream", "stream_options")}
        req["model"] = spec.name
        reserved = estimate_cost(spec, req)
        if await st.budget.tokens_exhausted(team) or not await st.budget.reserve(team, reserved):
            self.counts["skipped_budget"] += 1
            return
        trace = {"trace_id": "sh_" + uuid.uuid4().hex[:16], "ts": time.time(), "team_id": team.id,
                 "source": "shadow", "shadow_of": primary["trace_id"], "requested_model": spec.name,
                 "provider": spec.provider, "model": spec.name, "stream": False, "cache_hit": False,
                 "primary": {k: primary.get(k) for k in ("trace_id", "provider", "model", "provider_ms",
                                                         "latency_ms", "cost_inr")}}
        if primary.get("prompt"):
            trace["prompt"] = primary["prompt"]
        t0 = time.perf_counter()
        cost, p, c = 0.0, 0, 0
        try:
            out = await st.executor.run([spec], req, False, set())
            usage = out.response.get("usage") or {}
            p, c = int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
            cost = spec.cost_inr(p, c)
            text = _content(out.response)
            trace.update(status="success", http_status=200, attempts=out.attempts,
                         output_preview=redact_text(text)[:PREVIEW_CHARS], **compare(primary.get("text", ""), text))
        except ClientRequestError as e:
            self.counts["failed"] += 1
            trace.update(status="client_error", http_status=e.err.status, attempts=e.attempts)
        except AllProvidersFailed as e:
            self.counts["failed"] += 1
            trace.update(status="all_providers_failed", http_status=503, attempts=e.attempts)
        except Exception as e:  # noqa: BLE001  (shadow must never surface errors)
            self.counts["failed"] += 1
            trace.update(status="shadow_error", http_status=500, attempts=[{"error": type(e).__name__}])
        finally:
            ms = round((time.perf_counter() - t0) * 1000, 2)
            try:
                await st.budget.reconcile(team, reserved, cost, p + c)
            except Exception:  # noqa: BLE001
                pass
        for a in trace.get("attempts") or []:
            if "error" in a:
                a["error"] = redact_text(a["error"])
        trace.update(latency_ms=ms, provider_ms=ms, overhead_ms=0.0, prompt_tokens=p, completion_tokens=c,
                     cost_inr=round(cost, 6))
        st.tracer.emit(trace)

    def info(self) -> dict:
        return {"inflight": self.inflight, "max_inflight": self.max_inflight, **self.counts}

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
"""Response cache: exact match in Redis, then semantic match in a vector index.

Correctness rules (a wrong cached answer is worse than a miss):
* Opt-in per team; entries never cross teams.
* Only the *final user message* is matched semantically. Everything else (system prompt, earlier
  turns, requested model, routing policy, allowed models, generation params, response_format,
  the team's cache epoch) goes into `scope`, which must be identical.
* Numbers and IDs must match exactly (`numsig`): "cancel order 123" never hits "cancel order 456".
* Not cached: tool definitions or tool turns, n > 1, logprobs, non-text content, truncated
  (finish_reason != "stop") or tool-call answers.
* The cache only ever sees PII-redacted text (it runs after redaction).
* Fail-open: lookup has a hard timeout; any cache error is a miss and is counted.

Client control: `X-Tomato-Cache: bypass` (no read, no write) or `refresh` (no read, write).
"""
import asyncio
import copy
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Optional

from .embedder import HashingEmbedder, OpenAIEmbedder, normalize
from .index import MemoryVectorIndex, PgVectorIndex, prune_loop

log = logging.getLogger("tomato.cache")

SCOPE_PARAMS = ("temperature", "top_p", "max_tokens", "max_completion_tokens", "stop", "seed",
                "response_format", "presence_penalty", "frequency_penalty", "reasoning_effort")
UNCACHEABLE_KEYS = ("tools", "functions", "tool_choice", "function_call", "logprobs", "top_logprobs")
_NUM = re.compile(r"\w*\d\w*", re.UNICODE)
MAX_QUERY_CHARS = 8000


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _text(content) -> Optional[str]:
    if isinstance(content, str):
        return content
    if isinstance(content, list) and all(isinstance(p, dict) and p.get("type") == "text" for p in content):
        return " ".join(p.get("text", "") for p in content)
    return None   # images, audio, files...


def number_signature(text: str) -> str:
    return " ".join(sorted(set(_NUM.findall(normalize(text)))))


@dataclass
class CachePlan:
    status: str                    # off | bypass | skip:<reason> | lookup | refresh
    read: bool = False
    write: bool = False
    scope: str = ""
    exact_key: str = ""
    query: str = ""
    numsig: str = ""
    vector: Optional[list[float]] = field(default=None, repr=False)


@dataclass
class CacheHit:
    kind: str                      # exact | semantic
    similarity: float
    entry: dict


def plan_for(team, body: dict, route: Optional[str], header: Optional[str]) -> CachePlan:
    if not team.cache_enabled:
        return CachePlan("off")
    mode = (header or "").strip().lower()
    if mode in ("bypass", "off", "no-cache", "no-store"):
        return CachePlan("bypass")
    for k in UNCACHEABLE_KEYS:
        if body.get(k):
            return CachePlan("skip:" + ("tools" if k in ("tools", "functions", "tool_choice", "function_call")
                                         else k))
    if body.get("n") not in (None, 1):
        return CachePlan("skip:n")
    msgs = body["messages"]
    if any(m.get("role") == "tool" or m.get("tool_calls") for m in msgs):
        return CachePlan("skip:tools")
    last = msgs[-1]
    query = _text(last.get("content")) if last.get("role") == "user" else None
    if not query or not query.strip():
        return CachePlan("skip:last_message")
    if len(query) > MAX_QUERY_CHARS:
        return CachePlan("skip:too_long")
    if any(_text(m.get("content")) is None and m.get("content") is not None for m in msgs[:-1]):
        return CachePlan("skip:content_type")
    scope = _sha({
        "v": 1, "team": team.id, "epoch": team.cache_epoch,
        "model": body.get("model") or "auto", "route": route or "",
        "policy": team.route_policies.get(route, team.policy) if route else team.policy,
        "allowed": sorted(team.allowed_models) if team.allowed_models is not None else None,
        "context": [{"role": m.get("role"), "name": m.get("name"), "content": _text(m.get("content"))}
                    for m in msgs[:-1]],
        "params": {k: body[k] for k in SCOPE_PARAMS if k in body},
    })
    norm = normalize(query)
    return CachePlan("refresh" if mode == "refresh" else "lookup", read=mode != "refresh", write=True,
                     scope=scope, exact_key=f"cache:x:{team.id}:{_sha([scope, norm])}",
                     query=query, numsig=number_signature(query))


def cacheable_response(resp: dict) -> bool:
    choices = resp.get("choices") or []
    if len(choices) != 1:
        return False
    ch = choices[0]
    msg = ch.get("message") or {}
    return ch.get("finish_reason") == "stop" and not msg.get("tool_calls") and isinstance(msg.get("content"), str)


class ResponseCache:
    def __init__(self, store, index=None, embedder=None, lookup_timeout_s: float = 0.15,
                 max_response_chars: int = 100_000):
        self.store, self.index, self.embedder = store, index, embedder
        self.lookup_timeout_s, self.max_response_chars = lookup_timeout_s, max_response_chars
        self.stats = {"hits_exact": 0, "hits_semantic": 0, "misses": 0, "errors": 0, "writes": 0}
        self._tasks: set[asyncio.Task] = set()
        self._prune: Optional[asyncio.Task] = None

    plan = staticmethod(plan_for)

    @property
    def semantic(self) -> bool:
        return self.index is not None and self.embedder is not None

    async def lookup(self, plan: CachePlan, team) -> Optional[CacheHit]:
        try:
            return await asyncio.wait_for(self._lookup(plan, team), self.lookup_timeout_s)
        except Exception as e:  # noqa: BLE001  (fail-open)
            self.stats["errors"] += 1
            log.warning("cache lookup failed: %s", type(e).__name__)
            return None

    async def _lookup(self, plan: CachePlan, team) -> Optional[CacheHit]:
        raw = await self.store.get(plan.exact_key)
        if raw:
            self.stats["hits_exact"] += 1
            return CacheHit("exact", 1.0, json.loads(raw))
        if self.semantic:
            plan.vector = await self.embedder.embed(plan.query)
            found = await self.index.search(team.id, plan.scope, plan.numsig, plan.vector)
            if found and found[1] >= team.cache_threshold:
                self.stats["hits_semantic"] += 1
                return CacheHit("semantic", round(found[1], 4), found[0])
        self.stats["misses"] += 1
        return None

    def store_later(self, plan: CachePlan, team, response: dict, provider: str, model: str, cost_inr: float) -> bool:
        """Fire-and-forget write after the response has been produced. Returns False if not cacheable."""
        if not plan.write or not cacheable_response(response):
            return False
        if len(response["choices"][0]["message"]["content"]) > self.max_response_chars:
            return False
        entry = {"response": copy.deepcopy(response), "provider": provider, "model": model,
                 "cost_inr": round(float(cost_inr), 6), "created": time.time()}
        task = asyncio.get_running_loop().create_task(self._write(plan, team, entry))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def _write(self, plan: CachePlan, team, entry: dict) -> None:
        try:
            await self.store.set(plan.exact_key, json.dumps(entry), team.cache_ttl_s)
            if self.semantic:
                vec = plan.vector or await self.embedder.embed(plan.query)
                await self.index.add(team.id, plan.scope, plan.numsig, vec, entry, team.cache_ttl_s)
            self.stats["writes"] += 1
        except Exception as e:  # noqa: BLE001
            self.stats["errors"] += 1
            log.warning("cache write failed: %s", type(e).__name__)

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def start(self) -> None:
        if self.index is not None:
            self._prune = asyncio.get_running_loop().create_task(prune_loop(self.index))

    async def close(self) -> None:
        await self.drain()
        if self._prune:
            self._prune.cancel()
        if self.index is not None:
            await self.index.close()

    def info(self) -> dict:
        return {"semantic": self.semantic, "index": type(self.index).__name__ if self.index else None,
                "embedder": getattr(self.embedder, "name", None), **self.stats}


async def build_cache(settings, store, client, clock=time.time) -> ResponseCache:
    kind = (settings.cache_index or ("pgvector" if settings.cache_database_url else "memory")).lower()
    embedder = None
    if kind != "off":
        if settings.cache_embedder == "openai" and settings.openai_api_key:
            embedder = OpenAIEmbedder(client, settings.openai_api_key, settings.openai_base_url,
                                      settings.cache_embed_model, settings.cache_embed_dim)
        else:
            if settings.cache_embedder == "openai":
                log.warning("TOMATO_CACHE_EMBEDDER=openai but OPENAI_API_KEY is not set: using hashing embedder")
            embedder = HashingEmbedder(settings.cache_embed_dim)
    index = None
    if kind == "pgvector":
        if not settings.cache_database_url:
            log.warning("TOMATO_CACHE_INDEX=pgvector needs TOMATO_CACHE_DATABASE_URL: semantic cache off")
        else:
            index = PgVectorIndex(settings.cache_database_url, embedder.name, settings.cache_embed_dim)
            try:
                await index.init()
            except Exception as e:  # noqa: BLE001  (gateway must still start; exact cache keeps working)
                log.error("pgvector unavailable (%s): semantic cache off, exact cache still on", e)
                index = None
    elif kind == "memory":
        index = MemoryVectorIndex(clock)
    cache = ResponseCache(store, index, embedder if index else None,
                          settings.cache_lookup_timeout_ms / 1000, settings.cache_max_response_chars)
    log.info("response cache: %s", cache.info())
    return cache
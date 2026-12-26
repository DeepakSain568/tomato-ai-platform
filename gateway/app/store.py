"""Shared state store. RedisStore in deployment; MemoryStore for tests and single-process dev.

All gateway replicas must share the same Redis so rate limits, budgets and circuit-breaker
state are consistent across instances.
"""
import json
import time
import uuid
from collections import defaultdict, deque
from typing import Callable, Optional


class MemoryStore:
    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._kv: dict[str, tuple[str, Optional[float]]] = {}
        self._events: dict[str, list[float]] = {}
        self.streams: dict[str, deque] = defaultdict(deque)

    def _live(self, key):
        item = self._kv.get(key)
        if item is None:
            return None
        value, exp = item
        if exp is not None and self._clock() >= exp:
            del self._kv[key]
            return None
        return item

    async def get(self, key: str) -> Optional[str]:
        item = self._live(key)
        return item[0] if item else None

    async def set(self, key: str, value, ttl: Optional[float] = None) -> None:
        self._kv[key] = (str(value), self._clock() + ttl if ttl else None)

    async def set_nx(self, key: str, value, ttl: Optional[float] = None) -> bool:
        if self._live(key) is not None:
            return False
        await self.set(key, value, ttl)
        return True

    async def delete(self, *keys: str) -> None:
        for k in keys:
            self._kv.pop(k, None)
            self._events.pop(k, None)

    async def incr(self, key: str, ttl: float) -> int:
        item = self._live(key)
        if item is None:
            self._kv[key] = ("1", self._clock() + ttl)
            return 1
        n = int(item[0]) + 1
        self._kv[key] = (str(n), item[1])
        return n

    async def incrbyfloat(self, key: str, amount: float, ttl: Optional[float] = None) -> float:
        item = self._live(key)
        n = (float(item[0]) if item else 0.0) + amount
        exp = item[1] if item else (self._clock() + ttl if ttl else None)
        self._kv[key] = (repr(n), exp)
        return n

    async def add_event(self, key: str, ts: float, window: float) -> int:
        events = self._events.setdefault(key, [])
        events.append(ts)
        events[:] = [t for t in events if t > ts - window]
        return len(events)

    async def xadd(self, stream: str, event: dict, maxlen: int = 100_000) -> None:
        q = self.streams[stream]
        q.append(event)
        while len(q) > maxlen:
            q.popleft()


class RedisStore:
    def __init__(self, url: str):
        import redis.asyncio as redis  # imported lazily so tests don't need the package
        self.r = redis.from_url(url, decode_responses=True)

    async def get(self, key):
        return await self.r.get(key)

    async def set(self, key, value, ttl=None):
        await self.r.set(key, value, ex=int(ttl) if ttl else None)

    async def set_nx(self, key, value, ttl=None):
        return bool(await self.r.set(key, value, ex=int(ttl) if ttl else None, nx=True))

    async def delete(self, *keys):
        if keys:
            await self.r.delete(*keys)

    async def incr(self, key, ttl):
        n = await self.r.incr(key)
        if n == 1:
            await self.r.expire(key, int(ttl))
        return n

    async def incrbyfloat(self, key, amount, ttl=None):
        n = float(await self.r.incrbyfloat(key, amount))
        if ttl and await self.r.ttl(key) < 0:
            await self.r.expire(key, int(ttl))
        return n

    async def add_event(self, key, ts, window):
        p = self.r.pipeline()
        p.zadd(key, {uuid.uuid4().hex: ts})
        p.zremrangebyscore(key, "-inf", ts - window)
        p.zcard(key)
        p.expire(key, int(window) + 1)
        res = await p.execute()
        return int(res[2])

    async def xadd(self, stream, event, maxlen=100_000):
        await self.r.xadd(stream, {"event": json.dumps(event)}, maxlen=maxlen, approximate=True)
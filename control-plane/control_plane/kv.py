"""Redis access for the control plane (projection target + reading live counters).
Any object with async get/set/delete/incr works, so tests can share the gateway's MemoryStore."""


class RedisKV:
    def __init__(self, url: str):
        import redis.asyncio as redis
        self.r = redis.from_url(url, decode_responses=True)

    async def get(self, key):
        return await self.r.get(key)

    async def set(self, key, value, ttl=None):
        await self.r.set(key, value, ex=int(ttl) if ttl else None)

    async def delete(self, *keys):
        if keys:
            await self.r.delete(*keys)

    async def incr(self, key, ttl=None):
        return await self.r.incr(key)

    async def stream_info(self, stream: str, group: str) -> dict:
        """Backlog for the dashboard: stream length, and messages delivered but not yet ACKed."""
        from redis.exceptions import ResponseError
        out = {"length": await self.r.xlen(stream), "pending": None, "lag": None}
        try:
            for g in await self.r.xinfo_groups(stream):
                if g.get("name") == group:
                    out["pending"] = g.get("pending")
                    out["lag"] = g.get("lag")          # entries not yet delivered (Redis >= 7.0)
        except ResponseError:
            pass                                       # stream does not exist yet
        return out

    async def close(self):
        await self.r.aclose()
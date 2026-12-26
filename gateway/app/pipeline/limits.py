"""Per-key requests-per-minute limit (fixed one-minute window in Redis, atomic INCR)."""


async def check_rpm(store, key_hash: str, rpm: int, now: float) -> tuple[bool, int]:
    window = int(now // 60)
    count = await store.incr(f"rl:{key_hash}:{window}", ttl=61)
    retry_after = max(1, int(60 - (now % 60)))
    return count <= rpm, retry_after
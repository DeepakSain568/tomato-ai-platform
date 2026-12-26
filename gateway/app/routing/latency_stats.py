"""Rolling (EWMA) latency per model; feeds the `fastest` policy."""


class LatencyStats:
    def __init__(self, store, alpha: float = 0.2):
        self.store, self.alpha = store, alpha

    async def get(self, spec) -> float:
        v = await self.store.get(f"lat:{spec.name}")
        return float(v) if v is not None else float(spec.default_latency_ms)

    async def observe(self, spec, ms: float) -> None:
        old = await self.get(spec)
        await self.store.set(f"lat:{spec.name}", (1 - self.alpha) * old + self.alpha * ms, ttl=3600)
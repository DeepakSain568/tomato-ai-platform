"""Per-provider circuit breaker, state shared via the store (Redis) across gateway replicas.

CLOSED    : traffic flows; failures are counted in a rolling window.
OPEN      : failures >= threshold within window -> provider skipped until cooldown ends.
HALF_OPEN : cooldown ended -> exactly one probe request is let through (SET NX).
            probe succeeds -> CLOSED (counters reset); probe fails -> OPEN again.
"""
import time
from typing import Callable


class CircuitBreaker:
    def __init__(self, store, threshold: int, window_s: float, cooldown_s: float,
                 clock: Callable[[], float] = time.time):
        self.store, self.threshold, self.window_s, self.cooldown_s, self.clock = \
            store, threshold, window_s, cooldown_s, clock

    def _k(self, provider: str, part: str) -> str:
        return f"cb:{provider}:{part}"

    async def state(self, provider: str) -> str:
        open_until = await self.store.get(self._k(provider, "open_until"))
        if open_until is None:
            return "closed"
        return "open" if self.clock() < float(open_until) else "half_open"

    async def allow(self, provider: str) -> bool:
        st = await self.state(provider)
        if st == "closed":
            return True
        if st == "open":
            return False
        # half-open: only one in-flight probe (the probe key expires in case the probe hangs)
        return await self.store.set_nx(self._k(provider, "probe"), "1", ttl=max(self.cooldown_s, 5))

    async def record_success(self, provider: str) -> None:
        if await self.store.get(self._k(provider, "open_until")) is not None:
            await self.store.delete(self._k(provider, "open_until"), self._k(provider, "probe"),
                                    self._k(provider, "fails"))

    async def record_failure(self, provider: str) -> None:
        now = self.clock()
        if await self.state(provider) == "half_open":          # probe failed -> reopen
            await self._open(provider, now)
            return
        fails = await self.store.add_event(self._k(provider, "fails"), now, self.window_s)
        if fails >= self.threshold:
            await self._open(provider, now)

    async def _open(self, provider: str, now: float) -> None:
        await self.store.set(self._k(provider, "open_until"), now + self.cooldown_s, ttl=self.cooldown_s * 10)
        await self.store.delete(self._k(provider, "probe"), self._k(provider, "fails"))

"""Calls providers in candidate order with bounded retries, exponential backoff + full jitter,
circuit breaking and chaos injection. For streams, a provider only 'wins' once its first chunk
arrives, so failures before the first byte still fall back transparently."""
import asyncio
import random
import time
from dataclasses import dataclass, field
from typing import AsyncIterator, Optional

from ..catalog import ModelSpec
from ..providers.base import Provider, ProviderError


class AllProvidersFailed(Exception):
    def __init__(self, attempts: list[dict]):
        super().__init__("all providers failed")
        self.attempts = attempts


class ClientRequestError(Exception):
    def __init__(self, err: ProviderError, attempts: list[dict]):
        super().__init__(err.message)
        self.err, self.attempts = err, attempts


@dataclass
class Outcome:
    spec: ModelSpec
    attempts: list[dict]
    provider_ms: float
    response: Optional[dict] = None              # non-stream
    first_chunk: Optional[dict] = None           # stream
    rest: Optional[AsyncIterator[dict]] = None   # stream
    fallback: bool = False
    extra: dict = field(default_factory=dict)


class Executor:
    def __init__(self, providers: dict[str, Provider], breaker, latency, settings, sleep=asyncio.sleep):
        self.providers, self.breaker, self.latency, self.s, self.sleep = providers, breaker, latency, settings, sleep

    async def run(self, candidates: list[ModelSpec], req: dict, stream: bool, chaos: set[str]) -> Outcome:
        attempts: list[dict] = []
        for idx, spec in enumerate(candidates):
            provider = self.providers.get(spec.provider)
            if provider is None:
                continue
            if spec.provider in chaos:
                attempts.append({"model": spec.name, "provider": spec.provider, "error": "chaos: forced failure"})
                continue
            if not await self.breaker.allow(spec.provider):
                attempts.append({"model": spec.name, "provider": spec.provider, "error": "circuit open"})
                continue
            for retry in range(self.s.max_retries_per_model + 1):
                t0 = time.perf_counter()
                try:
                    out = await (self._stream_first(provider, spec, req) if stream
                                 else self._complete(provider, spec, req))
                    ms = (time.perf_counter() - t0) * 1000
                    await self.breaker.record_success(spec.provider)
                    if not stream:
                        await self.latency.observe(spec, ms)
                    out.update(spec=spec, attempts=attempts, provider_ms=ms, fallback=idx > 0 or bool(attempts))
                    return Outcome(**out)
                except ProviderError as e:
                    attempts.append({"model": spec.name, "provider": spec.provider, "status": e.status,
                                     "error": e.message[:200]})
                    if e.client_fault:
                        raise ClientRequestError(e, attempts) from e
                    await self.breaker.record_failure(spec.provider)
                    if not e.retryable or retry >= self.s.max_retries_per_model \
                            or not await self.breaker.allow(spec.provider):
                        break   # move on to the next candidate
                    delay = min(self.s.backoff_cap_s, self.s.backoff_base_s * 2 ** retry)
                    if e.retry_after:
                        delay = max(delay, min(e.retry_after, self.s.backoff_cap_s))
                    await self.sleep(random.uniform(0, delay))
        raise AllProvidersFailed(attempts)

    async def _complete(self, provider, spec, req) -> dict:
        try:
            resp = await asyncio.wait_for(provider.complete(spec.name, req), self.s.request_timeout_s)
        except asyncio.TimeoutError as e:
            raise ProviderError(spec.provider, 504, "gateway timeout waiting for provider") from e
        return {"response": resp}

    async def _stream_first(self, provider, spec, req) -> dict:
        it = provider.stream(spec.name, req).__aiter__()
        try:
            first = await asyncio.wait_for(it.__anext__(), self.s.first_chunk_timeout_s)
        except asyncio.TimeoutError as e:
            await _safe_close(it)
            raise ProviderError(spec.provider, 504, "timeout waiting for first chunk") from e
        except StopAsyncIteration as e:
            raise ProviderError(spec.provider, 502, "empty stream") from e
        except ProviderError:
            await _safe_close(it)
            raise
        return {"first_chunk": first, "rest": it}


async def _safe_close(it) -> None:
    try:
        await it.aclose()
    except Exception:  # noqa: BLE001
        pass
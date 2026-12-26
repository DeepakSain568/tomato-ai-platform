"""In-process fake provider for load tests and key-less demos. Lets you measure gateway
overhead with provider time fixed and known (G2)."""
import asyncio
import time
from typing import AsyncIterator

from .base import Provider


class MockProvider(Provider):
    def __init__(self, name: str, latency_s: float = 0.2, chunks: int = 20):
        self.name = name
        self.latency_s = latency_s
        self.chunks = chunks

    async def complete(self, model: str, req: dict) -> dict:
        await asyncio.sleep(self.latency_s)
        return {"id": "chatcmpl-mock", "object": "chat.completion", "created": int(time.time()), "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": f"mock reply from {self.name}"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}

    async def stream(self, model: str, req: dict) -> AsyncIterator[dict]:
        per = self.latency_s / max(self.chunks, 1)
        base = {"id": "chatcmpl-mock", "object": "chat.completion.chunk", "created": int(time.time()), "model": model}
        for i in range(self.chunks):
            await asyncio.sleep(per)
            yield {**base, "choices": [{"index": 0, "delta": {"content": "tok "}, "finish_reason": None}]}
        yield {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
        yield {**base, "choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": self.chunks,
                                                "total_tokens": 10 + self.chunks}}

"""Provider interface. Every adapter speaks OpenAI chat-completions format to the gateway."""
import json
from typing import AsyncIterator, Optional

import httpx

RETRYABLE_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}


class ProviderError(Exception):
    def __init__(self, provider: str, status: int, message: str, retry_after: Optional[float] = None):
        super().__init__(f"{provider} {status}: {message}")
        self.provider = provider
        self.status = status
        self.message = message
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        return self.status in RETRYABLE_STATUS

    @property
    def client_fault(self) -> bool:
        """The request itself is invalid: no other provider will accept it either."""
        return self.status in (400, 413, 422)


class Provider:
    name: str = "base"

    async def complete(self, model: str, req: dict) -> dict:
        """Return an OpenAI `chat.completion` dict (must include `usage`)."""
        raise NotImplementedError

    def stream(self, model: str, req: dict) -> AsyncIterator[dict]:
        """Yield OpenAI `chat.completion.chunk` dicts. The last chunk carries `usage`
        with `choices: []` (same shape as OpenAI's stream_options.include_usage)."""
        raise NotImplementedError


async def raise_for_status(provider: str, resp: httpx.Response) -> None:
    if resp.status_code < 400:
        return
    try:
        body = (await resp.aread()).decode(errors="replace")
        msg = json.loads(body).get("error", body)
        msg = msg.get("message", str(msg)) if isinstance(msg, dict) else str(msg)
    except Exception:  # noqa: BLE001
        msg = f"HTTP {resp.status_code}"
    ra = resp.headers.get("retry-after")
    try:
        ra = float(ra) if ra else None
    except ValueError:
        ra = None
    raise ProviderError(provider, resp.status_code, msg[:500], ra)


def transport_error(provider: str, exc: Exception) -> ProviderError:
    if isinstance(exc, httpx.TimeoutException):
        return ProviderError(provider, 504, f"timeout: {type(exc).__name__}")
    return ProviderError(provider, 502, f"transport error: {type(exc).__name__}")


async def iter_sse_data(resp: httpx.Response) -> AsyncIterator[str]:
    async for line in resp.aiter_lines():
        if line.startswith("data:"):
            yield line[5:].strip()
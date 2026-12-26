"""OpenAI adapter: request/response format is already OpenAI, so this is mostly pass-through."""
import json
from typing import AsyncIterator

import httpx

from .base import Provider, ProviderError, iter_sse_data, raise_for_status, transport_error

PASSTHROUGH = {
    "messages", "temperature", "top_p", "n", "stop", "max_tokens", "max_completion_tokens",
    "presence_penalty", "frequency_penalty", "logit_bias", "user", "tools", "tool_choice",
    "parallel_tool_calls", "response_format", "seed", "logprobs", "top_logprobs",
}


class OpenAIProvider(Provider):
    name = "openai"

    def __init__(self, api_key: str, base_url: str, client: httpx.AsyncClient):
        self.base_url = base_url.rstrip("/")
        self.client = client
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def _body(self, model: str, req: dict, stream: bool) -> dict:
        body = {k: v for k, v in req.items() if k in PASSTHROUGH}
        body["model"] = model
        if stream:
            body["stream"] = True
            body["stream_options"] = {"include_usage": True}  # real token counts for accounting
        return body

    async def complete(self, model: str, req: dict) -> dict:
        try:
            resp = await self.client.post(f"{self.base_url}/chat/completions",
                                          json=self._body(model, req, False), headers=self.headers)
        except httpx.HTTPError as e:
            raise transport_error(self.name, e) from e
        await raise_for_status(self.name, resp)
        return resp.json()

    async def stream(self, model: str, req: dict) -> AsyncIterator[dict]:
        try:
            async with self.client.stream("POST", f"{self.base_url}/chat/completions",
                                          json=self._body(model, req, True), headers=self.headers) as resp:
                await raise_for_status(self.name, resp)
                async for data in iter_sse_data(resp):
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    if "error" in chunk:
                        raise ProviderError(self.name, 502, str(chunk["error"])[:500])
                    yield chunk
        except httpx.HTTPError as e:
            raise transport_error(self.name, e) from e
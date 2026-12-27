"""Picks up control-plane changes without a restart or a database call on the hot path.

Every `poll_s` seconds read `config:version` from Redis (one GET). When it changes:
  * drop the in-process team/key cache (revoked keys stop working, new limits apply)
  * drop the in-process prompt cache (label moves apply within seconds)
  * reload the model catalog from `catalog:models` (prices, quality, enabled models)
"""
import asyncio
import json
import logging

from .catalog import ModelSpec, load_catalog

log = logging.getLogger("tomato.config")


class ConfigSync:
    def __init__(self, state, poll_s: float = 2.0):
        self.st, self.poll_s = state, poll_s
        self.version: str | None = None
        self._task: asyncio.Task | None = None

    async def load_catalog(self) -> None:
        raw = await self.st.store.get("catalog:models")
        available = set(self.st.providers)
        if raw:
            catalog = [ModelSpec(**m) for m in json.loads(raw) if m.get("provider") in available]
        else:
            catalog = load_catalog(self.st.settings.models_json, available)
        if catalog:
            self.st.catalog[:] = catalog          # Router holds the same list object

    async def check(self) -> bool:
        v = await self.st.store.get("config:version")
        if v == self.version:
            return False
        self.version = v
        self.st.teams.invalidate()
        if getattr(self.st, "prompts", None) is not None:
            self.st.prompts.invalidate()
        await self.load_catalog()
        log.info("config reloaded (version %s, %d models)", v, len(self.st.catalog))
        return True

    async def _loop(self) -> None:
        while True:
            try:
                await self.check()
            except Exception as e:  # noqa: BLE001  (Redis blip: keep serving last-known config)
                log.warning("config poll failed: %s", type(e).__name__)
            await asyncio.sleep(self.poll_s)

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

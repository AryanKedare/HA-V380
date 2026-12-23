"""Shared control-relay lifecycle for one-shot commands and speaker audio.

Opens a dedicated authenticated mode-1022 session, separate from any Home
Assistant video session. Relays are tried in order only until the caller marks
the action as sent; from then on a failure is final and is never replayed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from .errors import AuthError, CloudError, UnsupportedError
from .live import ForwardedCloudLiveClient

_MAX_RELAYS = 4
SETTLE_DELAY = 0.3


class CloudRelaySession(ForwardedCloudLiveClient):
    """Run one action on the first camera relay that accepts a session."""

    def __init__(
        self, metadata: Mapping[str, Any], device_password: str = "", **kwargs: Any
    ) -> None:
        kwargs.setdefault("timeout", 8.0)
        kwargs.setdefault("audio", False)
        super().__init__(metadata, device_password, **kwargs)
        self.sent = False

    async def _relay_hosts(self) -> list[str]:
        loop = asyncio.get_running_loop()
        cached = self.relay_state.cached(loop.time())
        try:
            discovered = await self.async_relays()
            self.relay_state.remember(discovered, loop.time())
        except CloudError:
            if not cached:
                raise
            discovered = []
        hosts = self.relay_state.order(list(dict.fromkeys(cached + discovered)), loop.time())
        return hosts[:_MAX_RELAYS]

    async def _run(
        self,
        action: Callable[[str, Mapping[str, Any], asyncio.StreamReader], Awaitable[None]],
    ) -> None:
        if self.sent or self._close_event.is_set():
            raise CloudError("The camera control session cannot be reused")
        loop = asyncio.get_running_loop()
        for host in await self._relay_hosts():
            self.relay_state.attempted[host] = loop.time()
            try:
                login = await self._login(host)
                if int(login.get("version", 0)) < 21:
                    raise UnsupportedError("This camera's control protocol is unsupported")
                reader, _ = await self._start_relay(host, login)
                await asyncio.sleep(SETTLE_DELAY)
                await action(host, login, reader)
                self.relay_state.success(host, loop.time())
                return
            except (AuthError, UnsupportedError):
                raise
            except (CloudError, OSError, TimeoutError, asyncio.IncompleteReadError):
                if self.sent:
                    raise CloudError(
                        "The camera may have received the command; the result is unconfirmed"
                    ) from None
                self.relay_state.failed[host] = loop.time()
            finally:
                if self._writer is not None:
                    await self._close(self._writer)
                    self._writer = None
        raise CloudError("No V380 control relay was available")

"""On/Off/Auto floodlight commands on a dedicated legacy V380 cloud relay.

Command bytes match the public OpenV380 and V380Decoder implementations.
The camera doesn't report whether the floodlight physically changed, so the
Home Assistant light and select entities expose the *last requested mode*.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from .errors import AuthError, CloudError, UnsupportedError
from .ptz import CloudPTZClient, supports_ptz as supports_light

_MODES = {"on": 1001, "off": 1002, "auto": 1003}
_MAX_RELAYS = 4


def light_packet(mode: str) -> bytes:
    """Encode the exact 16-byte legacy V380 0xc4 control packet."""
    try:
        value = _MODES[mode]
    except (KeyError, TypeError):
        raise ValueError("Invalid floodlight mode") from None
    return b"\xc4\x00\x00\x00" + value.to_bytes(2, "little") + b"\x00\x00\x00\x01" + bytes(6)


class CloudLightClient(CloudPTZClient):
    """Send exactly one light-mode request; do not retry an uncertain command."""

    def __init__(
        self, metadata: Mapping[str, Any], device_password: str = "", **kwargs: Any
    ) -> None:
        super().__init__(metadata, device_password, **kwargs)

    async def async_set_mode(self, mode: str) -> None:
        command = light_packet(mode)  # Reject bad mode before opening a socket.
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(28.0):
            cached = self.relay_state.cached(loop.time())
            try:
                discovered = await self.async_relays()
                self.relay_state.remember(discovered, loop.time())
            except CloudError:
                if not cached:
                    raise
                discovered = []
            relays = self.relay_state.order(
                list(dict.fromkeys(cached + discovered)), loop.time()
            )
            last_error: CloudError | None = None
            for host in relays[:_MAX_RELAYS]:
                self.relay_state.attempted[host] = loop.time()
                sent = False
                try:
                    login = await self._login(host)
                    if int(login.get("version", 0)) < 21:
                        raise UnsupportedError("Camera does not support legacy light control")
                    await self._start_relay(host, login)
                    # Allow native streaming/control socket to settle.
                    await asyncio.sleep(0.3)
                    writer = self._writer
                    if writer is None:
                        raise CloudError("Floodlight control relay was not ready")
                    sent = True
                    writer.write(command)
                    await asyncio.wait_for(writer.drain(), 1.5)
                    self.relay_state.success(host, loop.time())
                    return
                except (AuthError, UnsupportedError):
                    raise
                except (CloudError, OSError, TimeoutError, asyncio.IncompleteReadError):
                    if sent:
                        raise CloudError(
                            "Floodlight command may have reached the camera; result unconfirmed"
                        ) from None
                    last_error = CloudError("Unable to open the V380 floodlight relay")
                    self.relay_state.failed[host] = loop.time()
                finally:
                    if self._writer is not None:
                        await self._close(self._writer)
                        self._writer = None
            raise last_error or CloudError("No V380 floodlight relay available")

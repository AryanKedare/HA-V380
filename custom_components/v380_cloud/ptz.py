"""Bounded PTZ pulse on V380's authenticated legacy cloud-forwarded stream.

The 16-byte command format is documented by prsyahmi/v380 and
codebyzen/V380-Python for legacy V380 devices. Commands are sent through
a separate mode-1022 relay connection so the working Home Assistant video
pipeline is untouched. Physical movement/firmware acceptance is NOT confirmed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import struct
from typing import Any

from .account import CloudDevice
from .errors import AuthError, CloudError, UnsupportedError
from .live import ForwardedCloudLiveClient

# Classic V380 0xAA control packet: command, two 1000 fields, pan, tilt,
# zero and 1. Neutral = 1000. 1001/1002 = right/left, 1003/1004 = up/down.
_PTZ_AXES = {
    "up": (1000, 1003),
    "down": (1000, 1004),
    "left": (1002, 1000),
    "right": (1001, 1000),
}
_PULSE_INTERVAL = 0.15
_PULSE_COUNT = 5  # ~0.75 seconds, then always command stop
_MAX_RELAYS = 4


def supports_ptz(device: CloudDevice) -> bool:
    """Candidate filter, NOT proof the specific camera has a PTZ motor."""
    kind = device.metadata.get("type", 0)
    legacy = type(kind) is int and kind in (0, 1) or (
        isinstance(kind, str) and kind in ("0", "1")
    )
    identifier = device.device_id
    return (
        legacy and isinstance(identifier, str) and identifier.isascii()
        and identifier.isdecimal() and 0 < len(identifier) <= 10
        and 0 < int(identifier) < 2**32
    )


def ptz_packet(direction: str) -> bytes:
    """Encode the documented 16-byte legacy V380 movement/stop command."""
    if direction == "stop":
        pan, tilt = 1000, 1000
    else:
        try:
            pan, tilt = _PTZ_AXES[direction]
        except KeyError:
            raise ValueError("Invalid PTZ direction") from None
    return struct.pack("<IHHHHHH", 0xAA, 1000, 1000, pan, tilt, 0, 1)


class CloudPTZClient(ForwardedCloudLiveClient):
    """Send one time-limited movement, then stop; no mutation replay."""

    def __init__(
        self, metadata: Mapping[str, Any], device_password: str = "", **kwargs: Any
    ) -> None:
        kwargs.setdefault("timeout", 8.0)
        super().__init__(metadata, device_password, **kwargs)

    async def async_move(self, direction: str) -> None:
        command = ptz_packet(direction)  # Reject invalid input before network IO.
        if direction == "stop":
            raise ValueError("Stop is internal to a movement pulse")
        stop = ptz_packet("stop")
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
                        raise UnsupportedError("Camera does not support this PTZ relay protocol")
                    await self._start_relay(host, login)
                    # Allow the video/forwarding channel to begin before PTZ.
                    await asyncio.sleep(0.3)
                    writer = self._writer
                    if writer is None:
                        raise CloudError("PTZ relay was not ready")
                    try:
                        for _ in range(_PULSE_COUNT):
                            # Do not retry on a different relay after the first
                            # command: we cannot confirm whether it moved.
                            sent = True
                            writer.write(command)
                            await asyncio.wait_for(writer.drain(), 1.5)
                            await asyncio.sleep(_PULSE_INTERVAL)
                    finally:
                        if sent:
                            # Queue stop even when the caller cancels or a write
                            # fails. Closing this dedicated socket is the fallback.
                            try:
                                writer.write(stop)
                                await asyncio.wait_for(writer.drain(), 1.5)
                            except (OSError, ConnectionError, TimeoutError):
                                pass
                    self.relay_state.success(host, loop.time())
                    return
                except (AuthError, UnsupportedError):
                    raise
                except (CloudError, OSError, TimeoutError, asyncio.IncompleteReadError) as err:
                    if sent:
                        raise CloudError(
                            "PTZ command may have moved the camera; result is unconfirmed"
                        ) from None
                    last_error = CloudError("Unable to open the V380 PTZ relay")
                    self.relay_state.failed[host] = loop.time()
                finally:
                    if self._writer is not None:
                        await self._close(self._writer)
                        self._writer = None
            raise last_error or CloudError("No V380 PTZ relay was available")

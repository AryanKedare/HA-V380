"""One-shot legacy camera commands recovered from V380 Pro.

Each is a 16-byte packet on the live socket, as built by the action sender in
libhsMediaLibrary.so (see research/DEVICE_CONTROL.md). Cameras do not
acknowledge them, so callers only know the last value requested.
"""

from __future__ import annotations

import asyncio
import struct

from .ptz import supports_ptz as supports_commands
from .relay_session import CloudRelaySession

NIGHT_VISION_MODES = {"on": 1001, "off": 1002, "auto": 1003}
MAX_SIREN_SECONDS = 60
MAX_PRESETS = 8

__all__ = [
    "CloudCommandClient", "MAX_PRESETS", "MAX_SIREN_SECONDS", "NIGHT_VISION_MODES",
    "flip_packet", "night_vision_packet", "preset_packet", "siren_packet",
    "supports_commands", "tracking_packet",
]


def siren_packet(enabled: bool, seconds: int = 30) -> bytes:
    """Command 185: sound the camera's built-in alarm for a bounded time."""
    if type(seconds) is not int or not 1 <= seconds <= MAX_SIREN_SECONDS:
        raise ValueError("Invalid siren duration")
    return struct.pack("<III4x", 185, 1001 if enabled else 1002, seconds)


def tracking_packet(enabled: bool) -> bytes:
    """Command 199/1002: follow motion with the first pan/tilt lens."""
    return struct.pack("<IIIB3x", 199, 1002, 1100 if enabled else 1101, 0)


def night_vision_packet(mode: str) -> bytes:
    """Command 197: night vision mode, leaving the starlight option unchanged."""
    try:
        value = NIGHT_VISION_MODES[mode]
    except (KeyError, TypeError):
        raise ValueError("Invalid night vision mode") from None
    return struct.pack("<IIBI3x", 197, value, 1, 0)


def flip_packet() -> bytes:
    """Command 190/1000: rotate the picture by 180 degrees (a toggle)."""
    return struct.pack("<II8x", 190, 1000)


def preset_packet(preset: int) -> bytes:
    """Command 171/103: move to a position saved in V380 Pro, counted from 1."""
    if type(preset) is not int or not 1 <= preset <= MAX_PRESETS:
        raise ValueError("Invalid preset")
    return struct.pack("<IIIB3x", 171, 103, preset - 1, 0)


class CloudCommandClient(CloudRelaySession):
    """Send exactly one command packet, once."""

    async def async_send(self, packet: bytes) -> None:
        if len(packet) != 16:
            raise ValueError("Invalid camera command")

        async def send(host, login, reader) -> None:
            writer = self._writer
            assert writer is not None
            self.sent = True
            writer.write(packet)
            await asyncio.wait_for(writer.drain(), 1.5)

        async with asyncio.timeout(28.0):
            await self._run(send)

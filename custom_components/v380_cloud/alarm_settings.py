"""Read and switch a legacy camera's own motion alerts through its cloud relay.

Recovered from DeviceAlarmSetting in V380 Pro. Switching uses the app's
one-key arm/disarm action, which changes only the main alarm switch. The full
alarm record (areas, schedules, sounds) is never written.
"""

from __future__ import annotations

import asyncio
import struct
from typing import Any

from .control import (
    CloudControlClient, RestartUncertainError, _ControlRejected, parameter_request,
    supports_restart as supports_alarm_settings,
)
from .errors import AuthError, CloudError, UnsupportedError

_ON, _OFF = 1000, 1001

__all__ = ["AlarmSettingsUncertainError", "CloudAlarmSettingsClient",
           "alarm_arm_request", "alarm_state", "alarm_state_request",
           "supports_alarm_settings"]


class AlarmSettingsUncertainError(CloudError):
    """The camera may have received a switch request; its result is unknown."""


def _request(metadata, password: str, random_key: bytes, command: int) -> tuple[bytearray, bytes]:
    """Reuse the validated parameter header; return it with the credential tail."""
    base = parameter_request(metadata, password, random_key)
    packet = bytearray(256)
    packet[:130] = base[:130]  # Through the device ID at offset 126.
    struct.pack_into("<I", packet, 0, command)
    return packet, base[134:170]


def alarm_state_request(metadata, password: str, random_key: bytes) -> bytes:
    """Command 121: read the alarm configuration."""
    packet, tail = _request(metadata, password, random_key, 121)
    packet[130:130 + len(tail)] = tail
    return bytes(packet)


def alarm_arm_request(metadata, password: str, random_key: bytes, *, enabled: bool) -> bytes:
    """Command 881/144: the app's one-key arm (1000) or disarm (1001)."""
    packet, tail = _request(metadata, password, random_key, 881)
    struct.pack_into("<II", packet, 130, 144, _ON if enabled else _OFF)
    packet[216:216 + len(tail)] = tail
    return bytes(packet)


def alarm_state(reply: bytes) -> bool:
    """Return the main alarm switch from a command 221 reply."""
    if len(reply) != 412 or struct.unpack_from("<II", reply) != (221, 1001):
        raise CloudError("Invalid camera alarm response")
    if struct.unpack_from("<I", reply, 32)[0] != _ON:
        raise UnsupportedError("This camera does not offer alarm settings")
    value = struct.unpack_from("<I", reply, 36)[0]
    if value not in (_ON, _OFF):
        raise CloudError("Invalid camera alarm response")
    return value == _ON


class CloudAlarmSettingsClient(CloudControlClient):
    """One alarm-settings read or switch per instance."""

    async def _alarm_state(self) -> tuple[str, bool]:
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
        for host in hosts[:self.max_relays]:
            self.relay_state.attempted[host] = loop.time()
            try:
                await self._login(host)
                reply = await self._parameters(
                    host, alarm_state_request(self.metadata, self._password, self._random_key()), 221)
                return host, alarm_state(reply)
            except (AuthError, UnsupportedError, _ControlRejected):
                raise
            except CloudError:
                self.relay_state.failed[host] = loop.time()
        raise CloudError("Unable to read the camera's alarm settings")

    async def async_get(self) -> bool:
        async with asyncio.timeout(self.overall_timeout):
            return (await self._alarm_state())[1]

    async def async_set(self, enabled: bool) -> None:
        """Check the camera supports alarms, then send at most one write."""
        if self.restart_sent or self._close_event.is_set():
            raise CloudError("The camera control session cannot be reused")
        try:
            async with asyncio.timeout(self.overall_timeout):
                host, current = await self._alarm_state()
                if current == enabled:
                    return
                await self._parameters(host, alarm_arm_request(
                    self.metadata, self._password, self._random_key(), enabled=enabled,
                ), 244, mutation=True)
        except (RestartUncertainError, TimeoutError):
            if self.restart_sent:
                raise AlarmSettingsUncertainError("The alarm switch result is unknown") from None
            raise CloudError("The camera alarm settings timed out") from None

"""Bounded legacy cloud reboot from V380 Pro's device-parameter protocol.

See research/DEVICE_CONTROL.md for APK identity, instruction locations and
limitations. Settings are read immediately before reboot; writes are never
retried, including when a camera disconnects without acknowledging the action.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Mapping
import hashlib
import struct
from typing import Any

from .account import CloudDevice
from .errors import AuthError, CloudError, UnsupportedError
from .live import ForwardedCloudLiveClient, double_encrypt

_PACKET_SIZE = 256
_REPLY_SIZE = 412
_SETTINGS_SIZE = 82


class RestartUncertainError(CloudError):
    """A reboot may have reached the camera, but its result is unknown."""


def supports_restart(device: CloudDevice) -> bool:
    """Identify candidates for legacy preflight, not a confirmed capability.

    The camera's current settings reply must also advertise mask 0x02. Newer
    MQTT/key-exchange cameras require a different, unimplemented control path.
    """
    kind = device.metadata.get("type", 0)
    if type(kind) is int:
        legacy = kind in (0, 1)
    else:
        legacy = isinstance(kind, str) and kind in ("0", "1")
    return (
        legacy
        and isinstance(device.device_id, str)
        and 0 < len(device.device_id) <= 10
        and device.device_id.isascii()
        and device.device_id.isdecimal()
        and 0 < int(device.device_id) < 2**31
    )


def settings_password(password: str) -> str:
    """Match GlobalDefines.changeDevPwd, including Java UTF-16 length."""
    try:
        if not isinstance(password, str) or "\0" in password:
            raise ValueError
        if len(password.encode("utf-16-le")) // 2 > 28:
            middle = hashlib.md5(password.encode("utf-8"), usedforsecurity=False).hexdigest()[8:24]
            password = base64.b64encode(middle.encode("ascii")).decode("ascii")
        # The observed 256-byte SET packet only has room for 48 ciphertext
        # bytes. Reject other encodings instead of truncating credentials.
        if len(password.encode("utf-8")) > 28:
            raise ValueError
    except (ValueError, UnicodeError, TypeError):
        raise UnsupportedError("This camera password encoding is unsupported for restart") from None
    return password


def parameter_request(
    metadata: Mapping[str, Any], password: str, random_key: bytes,
    *, settings: bytes | None = None,
) -> bytes:
    """Encode only GET parameters (880/347) or restart parameters (881/348)."""
    try:
        identifier = metadata.get("device_id", metadata.get("id", 0))
        if isinstance(identifier, bool):
            raise ValueError
        device_id = int(identifier)
        port_value = metadata.get("device_port") or 8800
        if isinstance(port_value, bool):
            raise ValueError
        port = int(port_value)
        username = metadata.get("device_account") or "admin"
        if not isinstance(username, str) or "\0" in username:
            raise ValueError
        user = username.encode("utf-8")
        if not 0 < device_id < 2**31 or not 0 < port <= 65535 or not 0 < len(user) <= 32:
            raise ValueError
        if not isinstance(random_key, bytes) or len(random_key) != 16:
            raise ValueError
        if settings is not None and (
            not isinstance(settings, bytes) or len(settings) != _SETTINGS_SIZE
            or settings[7] != 2 or settings[23] != 0
            or settings[22] != 0 or settings[26] != 0
        ):
            raise ValueError
    except (ValueError, TypeError, UnicodeError, OverflowError):
        raise CloudError("Invalid camera restart metadata") from None

    ciphertext = double_encrypt(settings_password(password).encode("utf-8"), random_key)
    if len(ciphertext) > 48:
        raise UnsupportedError("This camera password encoding is unsupported for restart")
    packet = bytearray(_PACKET_SIZE)
    writing = settings is not None
    struct.pack_into("<II", packet, 0, 881 if writing else 880, 1012)
    domain = f"{device_id}.nvdvr.net".encode("ascii")
    packet[8:8 + len(domain)] = domain
    struct.pack_into("<I", packet, 58, port)
    packet[62:62 + len(user)] = user
    packet[94:98] = b"\x7f\x6f\x5f\x64"
    packet[98:114] = random_key
    packet[114:126] = ciphertext[:12]
    struct.pack_into("<II", packet, 126, device_id, 348 if writing else 347)
    if writing:
        packet[134:216] = settings
    tail = 216 if writing else 134
    packet[tail:tail + len(ciphertext) - 12] = ciphertext[12:]
    return bytes(packet)


def restart_settings(reply: bytes) -> bytes:
    """Preserve the writable settings in the observed no-timer reply layout."""
    if len(reply) != _REPLY_SIZE or struct.unpack_from("<II", reply) != (447, 1001):
        raise CloudError("Invalid camera parameter response")
    if not reply[15] & 0x02:
        raise UnsupportedError("This camera does not advertise restart support")
    if reply[73] != 0:
        # Timer layouts are variable, and the app's reader has ambiguous timer
        # field assignments. No settings write is safe for that branch yet.
        raise UnsupportedError("Restart with camera power timers is not supported")
    settings = bytearray(_SETTINGS_SIZE)
    settings[0:6] = reply[8:14]     # PIR, light value/time, photo/light sensitivity
    settings[7] = 2               # 1 is factory restore; never send it here.
    settings[8:18] = reply[16:26]  # RTSP, smoke, OSD, indicators, PTZ, power source
    settings[21] = reply[29]      # Speaker volume
    settings[25] = reply[75]      # Log-upload preference
    settings[28] = reply[78]      # HDR preference
    # Read-only speech/focal fields are omitted by the app. Power-mode change
    # flags are zero for a reboot, and detection retains the app's default 0.
    return bytes(settings)


class CloudControlClient(ForwardedCloudLiveClient):
    """Reuse dispatcher/login transport, without starting or retrying video."""

    overall_timeout = 30.0
    max_relays = 4

    def __init__(self, metadata: Mapping[str, Any], device_password: str = "", **kwargs: Any) -> None:
        kwargs.setdefault("timeout", 8.0)
        try:
            super().__init__(metadata, settings_password(device_password), **kwargs)
        except (ValueError, TypeError, UnicodeError, OverflowError):
            raise CloudError("Invalid camera restart metadata") from None
        self.restart_sent = False

    async def _parameters(self, host: str, request: bytes, expected: int, *, mutation: bool = False) -> bytes:
        writer = None
        try:
            if self._close_event.is_set():
                raise CloudError("The camera control session is closed")
            reader, writer = await self._open(host, self.relay_port)
            self._writer = writer
            if self._close_event.is_set():
                raise CloudError("The camera control session is closed")
            if mutation:
                # Set before write(): a transport exception cannot establish
                # that the peer received none of the request.
                self.restart_sent = True
            writer.write(request)
            await asyncio.wait_for(writer.drain(), self.timeout)
            header = await self._read(reader, 8)
            command, result = struct.unpack("<ii", header)
            if command != expected:
                raise CloudError("Invalid camera control response")
            if result != 1001:
                error = struct.unpack("<i", await self._read(reader, 4))[0]
                # A correctly framed explicit refusal is known failure, not a
                # reason to replay the request or reauthenticate the HA account.
                raise _ControlRejected("The camera rejected the control request", code=error)
            return header + await self._read(reader, _REPLY_SIZE - 8)
        except _ControlRejected:
            raise
        except (OSError, TimeoutError, asyncio.IncompleteReadError, CloudError):
            if mutation and self.restart_sent:
                raise RestartUncertainError(
                    "The restart request may have reached the camera; its result is unknown"
                ) from None
            raise CloudError("Unable to read the camera's current parameters") from None
        finally:
            if writer is not None:
                await self._close(writer)
                if self._writer is writer:
                    self._writer = None

    async def _prepare(self) -> tuple[str, str, bytes]:
        loop = asyncio.get_running_loop()
        now = loop.time()
        cached = self.relay_state.cached(now)
        try:
            discovered = await self.async_relays()
            self.relay_state.remember(discovered, loop.time())
        except CloudError:
            if not cached:
                raise
            discovered = []
        relays = self.relay_state.order(list(dict.fromkeys(cached + discovered)), loop.time())
        for host in relays[:self.max_relays]:
            self.relay_state.attempted[host] = loop.time()
            try:
                login = await self._login(host)
                if login["version"] != 31:
                    raise UnsupportedError("This camera control protocol version is unsupported")
                # Binary login may have fallen back from device_account to the
                # numeric device ID. GET and SET must use the authenticated
                # username; using stale metadata makes restart fail even when
                # live streaming and the preliminary login succeeded.
                username = login.get("username")
                if not isinstance(username, str) or username not in (
                    self.username, str(self.device_id)
                ):
                    raise CloudError("The authenticated camera username is unavailable")
                metadata = dict(self.metadata, device_account=username)
                reply = await self._parameters(
                    host, parameter_request(metadata, self._password, self._random_key()), 447
                )
                return host, username, restart_settings(reply)
            except (AuthError, UnsupportedError, _ControlRejected):
                raise
            except CloudError:
                self.relay_state.failed[host] = loop.time()
        raise CloudError("Unable to prepare a camera restart through the cloud")

    async def async_restart(self) -> None:
        """Perform read-only preflight, then at most one mutating write."""
        if self.restart_sent or self._close_event.is_set():
            raise CloudError("The camera control session cannot be reused")
        try:
            async with asyncio.timeout(self.overall_timeout):
                host, username, settings = await self._prepare()
                metadata = dict(self.metadata, device_account=username)
                request = parameter_request(metadata, self._password, self._random_key(), settings=settings)
                await self._parameters(host, request, 448, mutation=True)
                self.relay_state.success(host, asyncio.get_running_loop().time())
        except TimeoutError:
            if self.restart_sent:
                raise RestartUncertainError("The restart result is unknown; check the camera before retrying") from None
            raise CloudError("Camera restart preparation timed out") from None


class _ControlRejected(CloudError):
    """A matching device reply explicitly rejected a parameter operation."""

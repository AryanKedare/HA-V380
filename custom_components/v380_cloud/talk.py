"""V380 legacy cloud talkback protocol.

NOT a microphone/WebRTC endpoint. A caller must supply consented 8-kHz mono
PCM16, in 505-sample blocks, following an explicit user action. This module
only uses the account-owned camera's authenticated V380 cloud relay.
"""

from __future__ import annotations

import asyncio
import struct
from typing import Any

from .audio import INDEX, STEPS
from .errors import AuthError, CloudError, UnsupportedError
from .live import ForwardedCloudLiveClient, _aes_ecb, media_key

SAMPLES_PER_BLOCK = 505
PCM_BLOCK_BYTES = SAMPLES_PER_BLOCK * 2
ADPCM_BLOCK_BYTES = 256
SAMPLE_RATE = 8000
MAX_TALK_SECONDS = 120.0
MAX_RELAY_ATTEMPTS = 4


def talk_request(device_id: int, domain: str, port: int, ticket: int, session: int) -> bytes:
    """Native 377/1002 talk handshake to a verified V380 relay."""
    encoded = domain.encode("ascii")
    if (not 0 < device_id < 2**32 or not 0 < port <= 65535
            or not 0 <= ticket < 2**32 or not 0 <= session < 2**32
            or len(encoded) > 49 or b"\x00" in encoded):
        raise ValueError("Invalid V380 talk session metadata")
    packet = bytearray(256)
    struct.pack_into("<II", packet, 0, 377, 1002)
    packet[8:8 + len(encoded)] = encoded
    struct.pack_into("<IIIII", packet, 58, port, device_id, ticket, session, 0)
    return bytes(packet)


def talk_response(data: bytes) -> bool:
    """Return False for keepalive; accept only command 477 result 1000."""
    if len(data) != 32:
        raise CloudError("Invalid V380 talk response framing")
    command, result = struct.unpack_from("<II", data)
    if command == 2000:
        return False
    if (command, result) != (477, 1000):
        raise CloudError("V380 camera refused talkback")
    return True


def encode_ima_block(samples: bytes, previous_step_index: int = 0) -> tuple[bytes, int]:
    """Encode 505 signed little-endian PCM samples as low-first IMA-ADPCM."""
    if len(samples) != PCM_BLOCK_BYTES or not 0 <= previous_step_index <= 88:
        raise ValueError("V380 talk needs 505 8-kHz mono PCM16 samples")
    pcm = struct.unpack("<505h", samples)
    out = bytearray(ADPCM_BLOCK_BYTES)
    struct.pack_into("<h", out, 0, pcm[0])
    out[2] = previous_step_index
    predictor = pcm[0]
    idx = previous_step_index
    for n, value in enumerate(pcm[1:]):
        step = STEPS[idx]
        difference = value - predictor
        code = 8 if difference < 0 else 0
        difference = abs(difference)
        delta = step >> 3
        if difference >= step:
            code |= 4
            difference -= step
            delta += step
        if difference >= step >> 1:
            code |= 2
            difference -= step >> 1
            delta += step >> 1
        if difference >= step >> 2:
            code |= 1
            delta += step >> 2
        predictor = max(-32768, min(32767, predictor - delta if code & 8 else predictor + delta))
        idx = max(0, min(88, idx + INDEX[code]))
        offset = 4 + n // 2
        if n & 1:
            out[offset] |= code << 4
        else:
            out[offset] = code
    return bytes(out), idx


def talk_audio_packet(payload: bytes, frame_id: int) -> bytes:
    if len(payload) != ADPCM_BLOCK_BYTES or not 0 <= frame_id <= 255:
        raise ValueError("Invalid V380 talk audio block")
    header = bytearray(16)
    struct.pack_into("<I", header, 0, 1013)
    header[4] = 1
    header[5] = 0
    header[6] = 0x16
    struct.pack_into("<H", header, 13, len(payload))
    header[15] = frame_id
    return bytes(header) + payload


class CloudTalkClient(ForwardedCloudLiveClient):
    """Short-lived user-initiated talk relay, isolated from HLS video/audio."""

    def __init__(self, metadata: dict[str, Any], device_password: str = "", **kwargs: Any) -> None:
        kwargs.setdefault("timeout", 8.0)
        kwargs.setdefault("audio", False)
        super().__init__(metadata, device_password, **kwargs)
        self._talk_reader: asyncio.StreamReader | None = None
        self._key: bytes | None = None
        self._step_index = 0
        self._frame_id = 0
        self._opened_at: float | None = None
        self._last_keepalive = 0.0
        self._next_send_at = 0.0

    async def async_open_talk(self) -> None:
        if self._writer is not None or self._close_event.is_set():
            raise CloudError("V380 talk session is already used or closed")
        loop = asyncio.get_running_loop()
        cached = self.relay_state.cached(loop.time())
        try:
            discovered = await self.async_relays()
            self.relay_state.remember(discovered, loop.time())
        except CloudError:
            if not cached:
                raise
            discovered = []
        relays = self.relay_state.order(list(dict.fromkeys(cached + discovered)), loop.time())
        for host in relays[:MAX_RELAY_ATTEMPTS]:
            writer: asyncio.StreamWriter | None = None
            self.relay_state.attempted[host] = loop.time()
            try:
                # The working camera uses authenticated binary 1022 login,
                # not the older JSON login pathway.
                login = await self._login(host)
                version = int(login["version"])
                if version < 21:
                    raise UnsupportedError("V380 camera talk protocol is unsupported")
                ticket, session = int(login["handle"]), int(login["session"])
                request = talk_request(self.device_id, self.domain, self.camera_port, ticket, session)
                reader, writer = await self._open(host, self.relay_port)
                writer.write(request)
                await asyncio.wait_for(writer.drain(), self.timeout)
                for _ in range(8):
                    if talk_response(await self._read(reader, 32)):
                        break
                else:
                    raise CloudError("No valid V380 talk acknowledgement")
                self._writer = writer
                self._talk_reader = reader
                self._key = media_key(ticket) if version > 30 else None
                self._step_index = self._frame_id = 0
                self._opened_at = self._last_keepalive = loop.time()
                self._next_send_at = self._opened_at
                self.relay_state.success(host, loop.time())
                return
            except (AuthError, UnsupportedError):
                raise
            except (CloudError, OSError, TimeoutError, asyncio.IncompleteReadError, ValueError, KeyError):
                self.relay_state.failed[host] = loop.time()
            finally:
                if self._writer is not writer and writer is not None:
                    await self._close(writer)
        raise CloudError("V380 cloud talk session could not be opened")

    async def async_send_pcm(self, samples: bytes) -> None:
        """Transmit one 63-ms PCM block. The caller must own microphone consent."""
        if self._writer is None or self._opened_at is None or self._close_event.is_set():
            raise CloudError("V380 talk session is not open")
        block, next_step = encode_ima_block(samples, self._step_index)
        loop = asyncio.get_running_loop()
        now = loop.time()
        if now - self._opened_at > MAX_TALK_SECONDS:
            await self.async_close()
            raise CloudError("V380 talk safety duration exceeded")
        if now < self._next_send_at:
            await asyncio.sleep(self._next_send_at - now)
            now = loop.time()
        writer = self._writer
        if now - self._last_keepalive >= 3:
            writer.write(struct.pack("<I", 188) + bytes(12))
            await asyncio.wait_for(writer.drain(), self.timeout)
            self._last_keepalive = now
        if self._key is not None:
            block = _aes_ecb(block, self._key)
        writer.write(talk_audio_packet(block, self._frame_id))
        # Never retransmit a packet whose write may already have reached the camera.
        try:
            await asyncio.wait_for(writer.drain(), self.timeout)
        except asyncio.CancelledError:
            await self.async_close()
            raise
        except (OSError, TimeoutError):
            await self.async_close()
            raise CloudError("V380 talk sender disconnected") from None
        self._step_index = next_step
        self._frame_id = (self._frame_id + 1) & 255
        self._next_send_at = max(self._next_send_at, now) + SAMPLES_PER_BLOCK / SAMPLE_RATE

    async def async_close(self) -> None:
        await super().async_close()
        self._talk_reader = None
        self._opened_at = None
        self._key = None

"""Send speaker audio to a legacy camera (V380 Pro's intercom).

Recovered from HSLiveDataV2Transmitter::sendSpeakAudioToServer in
libhsMediaLibrary.so. The app keeps its live session open and adds a second
relay connection, identified by the same login handle and session. Audio is
mono IMA ADPCM in 256-byte blocks, AES-encrypted for protocol 31 cameras.
"""

from __future__ import annotations

import asyncio
from array import array
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import suppress
import struct
import sys
from typing import Any

from .audio import ADPCM_BLOCK_SAMPLES, IMAEncoder, SAMPLE_RATE
from .errors import CloudError
from .live import _aes_ecb, media_key
from .relay_session import CloudRelaySession

MAX_TALK_SECONDS = 180
_BLOCK_BYTES = ADPCM_BLOCK_SAMPLES * 2
_HEARTBEAT = struct.pack("<I12x", 188)
_LEAD = 0.25  # Seconds of audio the camera may buffer against network jitter.

# Called with the camera's sample rate; yields mono 16-bit little-endian PCM.
type AudioSource = Callable[[int], AsyncIterator[bytes]]


def talk_request(
    mode: int, domain: str, port: int, device_id: int, handle: int, session: int
) -> bytes:
    """Command 377: attach a speaker channel to an existing live login."""
    packet = bytearray(256)
    struct.pack_into("<II", packet, 0, 377, mode)
    encoded = domain.encode("ascii")
    if len(encoded) > 49:
        raise CloudError("The camera cloud domain is too long")
    packet[8:8 + len(encoded)] = encoded
    struct.pack_into("<IIIII", packet, 58, port, device_id,
                     handle & 0xFFFFFFFF, session & 0xFFFFFFFF, 0)
    return bytes(packet)


def talk_packet(block: bytes, sequence: int, key: bytes | None) -> bytes:
    """Command 1013: one unfragmented microphone block."""
    if len(block) != 256:
        raise ValueError("Invalid speaker block")
    payload = block if key is None else _aes_ecb(block, key)
    return struct.pack("<IBBB6xHB", 1013, 1, 0, 0x16, len(payload), sequence & 0xFF) + payload


class CloudTalkClient(CloudRelaySession):
    """Play one bounded audio source through the camera speaker."""

    talk_reply_timeout = 5.0
    parameter_wait = 1.0

    def __init__(self, metadata: Mapping[str, Any], device_password: str = "", **kwargs: Any) -> None:
        super().__init__(metadata, device_password, **kwargs)
        self.sample_rate = SAMPLE_RATE
        self._media_seen = asyncio.Event()

    async def _drain_media(self, reader: asyncio.StreamReader) -> None:
        """Keep the parent live session flowing and learn the speaker rate."""
        while True:
            header = await reader.readexactly(12)
            if header[0] == 0x7F:
                self._media_seen.set()
                await reader.readexactly(struct.unpack_from("<H", header, 7)[0])
            elif header[0] == 0x2F:
                parameters = await reader.readexactly(struct.unpack_from("<H", header, 2)[0])
                if len(parameters) >= 5:
                    self.sample_rate = 16000 if parameters[4] == 1 else SAMPLE_RATE
            elif header[0] == 0x1F:
                self.sample_rate = 16000 if header[6] == 1 else SAMPLE_RATE
            elif header[0] not in (0x3F, 0x4F, 0x5F, 0x6F):
                raise CloudError("The cloud relay sent an unsupported media packet")

    async def _open_talk(
        self, host: str, login: Mapping[str, Any]
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        # The app's own login uses mode 1002. This integration's sessions are
        # forwarded (1022), so ask for that first. No audio has been sent at
        # this point, which makes the second attempt safe.
        for mode in (1022, 1002):
            reader, writer = await self._open(host, self.relay_port)
            try:
                writer.write(talk_request(mode, self.domain, self.camera_port, self.device_id,
                                          int(login["handle"]), int(login["session"])))
                await writer.drain()
                async with asyncio.timeout(self.talk_reply_timeout):
                    command, result = struct.unpack("<Ii", await reader.readexactly(8))
                if command == 477 and result == 1000:
                    return reader, writer
            except (OSError, TimeoutError, asyncio.IncompleteReadError):
                pass
            except BaseException:
                await self._close(writer)
                raise
            await self._close(writer)
        raise CloudError("The camera did not accept a talk session")

    async def async_talk(self, source: AudioSource, *, started: asyncio.Event | None = None) -> None:
        """Stream one source in real time, then close the speaker channel."""

        async def talk(host, login, live_reader) -> None:
            drain = asyncio.create_task(self._drain_media(live_reader))
            replies: asyncio.Task | None = None
            writer: asyncio.StreamWriter | None = None
            try:
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._media_seen.wait(), self.parameter_wait)
                reader, writer = await self._open_talk(host, login)
                replies = asyncio.create_task(self._discard(reader))
                self.sent = True
                if started is not None:
                    started.set()
                key = media_key(int(login["handle"])) if int(login["version"]) >= 31 else None
                await self._send_audio(writer, source, key, (drain, replies))
            finally:
                tasks = [task for task in (drain, replies) if task is not None]
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                if writer is not None:
                    await self._close(writer)

        async with asyncio.timeout(MAX_TALK_SECONDS + 30.0):
            await self._run(talk)

    @staticmethod
    async def _discard(reader: asyncio.StreamReader) -> None:
        while await reader.read(4096):
            pass

    async def _send_audio(
        self, writer: asyncio.StreamWriter, source: AudioSource,
        key: bytes | None, connections: tuple[asyncio.Task, ...],
    ) -> None:
        loop = asyncio.get_running_loop()
        encoder = IMAEncoder()
        block_seconds = ADPCM_BLOCK_SAMPLES / self.sample_rate
        sequence = 0
        due = loop.time()
        last_send = due
        pending = bytearray()

        async def heartbeat() -> None:
            while True:
                await asyncio.sleep(1.0)
                if loop.time() - last_send >= 3.0:
                    send(_HEARTBEAT)

        def send(packet: bytes) -> None:
            nonlocal last_send
            writer.write(packet)
            last_send = loop.time()

        async def send_block(pcm: bytes) -> None:
            nonlocal due, sequence
            if any(task.done() for task in connections):
                raise CloudError("The camera closed the talk session")
            due = max(due, loop.time())
            if (delay := due - _LEAD - loop.time()) > 0:
                await asyncio.sleep(delay)
            samples = array("h", pcm)
            if sys.byteorder == "big":
                samples.byteswap()
            sequence += 1
            send(talk_packet(encoder.encode_block(samples), sequence, key))
            await asyncio.wait_for(writer.drain(), self.timeout)
            due += block_seconds

        keepalive = asyncio.create_task(heartbeat())
        try:
            stream = source(self.sample_rate)
            try:
                async for chunk in stream:
                    pending.extend(chunk)
                    while len(pending) >= _BLOCK_BYTES:
                        await send_block(bytes(pending[:_BLOCK_BYTES]))
                        del pending[:_BLOCK_BYTES]
                    if sequence * block_seconds >= MAX_TALK_SECONDS:
                        break
            finally:
                if (aclose := getattr(stream, "aclose", None)) is not None:
                    await aclose()
            if pending:
                await send_block(bytes(pending).ljust(_BLOCK_BYTES, b"\x00"))
            # Let the camera play what was sent ahead before hanging up.
            await asyncio.sleep(max(0.0, due - loop.time()) + _LEAD)
        finally:
            keepalive.cancel()
            await asyncio.gather(keepalive, return_exceptions=True)

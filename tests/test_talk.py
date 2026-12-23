"""Speaker audio against a local fake relay; no camera is contacted."""

import asyncio
from array import array
from contextlib import asynccontextmanager
import importlib
import math
from pathlib import Path
import struct
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

import pytest

PKG = "_v380_talk_tests"
package = types.ModuleType(PKG)
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/v380_cloud")]
sys.modules[PKG] = package
audio = importlib.import_module(PKG + ".audio")
errors = importlib.import_module(PKG + ".errors")
live = importlib.import_module(PKG + ".live")
talk = importlib.import_module(PKG + ".talk")

HANDLE, SESSION = 0x11223344, 0x55667788


def tone(count, rate=8000):
    return [int(12000 * math.sin(2 * math.pi * 440 * n / rate)) for n in range(count)]


def source_of(*chunks, rates=None):
    async def source(rate):
        if rates is not None:
            rates.append(rate)
        for chunk in chunks:
            yield chunk
    return source


class Relay:
    """Accept the parent live session and one or more talk connections."""

    def __init__(self, replies=((477, 1000),), rate_flag=0, version=31):
        self.replies, self.rate_flag, self.version = list(replies), rate_flag, version
        self.requests, self.packets, self.closed = [], [], asyncio.Event()
        self.live_open = False

    async def handle(self, reader, writer):
        try:
            head = await reader.readexactly(8)
            command = struct.unpack("<I", head[:4])[0]
            if command == 301:
                await reader.readexactly(248)
                writer.write(struct.pack("<Ii", 401, 1001) + bytes(18))
                await reader.readexactly(256)
                self.live_open = True
                parameters = bytearray(12)
                parameters[0], parameters[5], parameters[6] = 0x1F, 31, self.rate_flag
                media = bytearray(12)
                media[0] = 0x7F
                struct.pack_into("<H", media, 7, 5)
                writer.write(bytes(parameters) + bytes(media) + b"video")
                await reader.read()
                self.live_open = False
            elif command == 377:
                self.requests.append(head + await reader.readexactly(248))
                assert self.live_open, "The parent live session must stay open"
                reply = self.replies.pop(0)
                if reply is None:
                    return
                writer.write(struct.pack("<Ii", *reply).ljust(256, b"\0"))
                while True:
                    header = await reader.readexactly(16)
                    size = struct.unpack_from("<H", header, 13)[0] if header[:4] == b"\xf5\x03\0\0" else 0
                    self.packets.append((header, await reader.readexactly(size)))
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()

    @asynccontextmanager
    async def client(self):
        server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        client = talk.CloudTalkClient({"device_id": 42, "type": 0}, "",
                                      relay_port=server.sockets[0].getsockname()[1], timeout=2)
        client.reply_idle_timeout = 0.02
        client.talk_reply_timeout = 1.0
        login = {"handle": HANDLE, "session": SESSION, "version": self.version}
        try:
            with patch.object(client, "async_relays", AsyncMock(return_value=["127.0.0.1"])), \
                 patch.object(client, "_login", AsyncMock(return_value=login)):
                yield client
        finally:
            await client.async_close()
            server.close()


class TalkTests(unittest.IsolatedAsyncioTestCase):
    def test_encoder_round_trips_through_the_microphone_decoder(self):
        samples, encoder = tone(505 * 4), audio.IMAEncoder()
        for start in range(0, len(samples), 505):
            block = encoder.encode_block(samples[start:start + 505])
            self.assertEqual(len(block), 256)
            decoded = [struct.unpack_from("<h", block)[0], *audio.IMADecoder.decode_block(block)]
            if start:  # The step size needs one block to settle.
                worst = max(abs(a - b) for a, b in zip(decoded, samples[start:]))
                self.assertLess(worst, 1500)
        with self.assertRaises(ValueError):
            encoder.encode_block(samples[:10])

    def test_exact_request_and_audio_headers(self):
        request = talk.talk_request(1022, "42.nvdvr.net", 8800, 42, HANDLE, SESSION)
        self.assertEqual(len(request), 256)
        self.assertEqual(struct.unpack_from("<II", request), (377, 1022))
        self.assertEqual(request[8:20], b"42.nvdvr.net")
        self.assertEqual(struct.unpack_from("<IIIII", request, 58), (8800, 42, HANDLE, SESSION, 0))
        packet = talk.talk_packet(bytes(256), 257, None)
        self.assertEqual(len(packet), 272)
        self.assertEqual(packet[:7], struct.pack("<IBBB", 1013, 1, 0, 0x16))
        self.assertEqual(struct.unpack_from("<HB", packet, 13), (256, 1))

    async def test_audio_reaches_the_relay_encrypted_paced_and_in_order(self):
        relay, started = Relay(), asyncio.Event()
        pcm = array("h", tone(505 * 8 + 100)).tobytes()
        async with relay.client() as client:
            begin = asyncio.get_running_loop().time()
            # Uneven chunks must not shift or lose samples.
            await client.async_talk(source_of(pcm[:777], pcm[777:5001], pcm[5001:]), started=started)
            elapsed = asyncio.get_running_loop().time() - begin
            await asyncio.sleep(0.05)
        self.assertTrue(started.is_set())
        self.assertGreater(elapsed, 9 * 505 / 8000)
        self.assertEqual([p[0][15] for p in relay.packets], list(range(1, 10)))
        key = live.media_key(HANDLE)
        for index, (_, payload) in enumerate(relay.packets[:8]):
            block = live._aes_ecb(payload, key, decrypt=True)
            self.assertEqual(struct.unpack_from("<h", block)[0], tone(505 * 9)[index * 505])

    async def test_older_cameras_get_unencrypted_audio(self):
        relay = Relay(version=30)
        async with relay.client() as client:
            await client.async_talk(source_of(array("h", tone(505)).tobytes()))
            await asyncio.sleep(0.05)
        self.assertEqual(relay.packets[0][1][2:4], b"\0\0")

    async def test_second_request_mode_is_tried_before_any_audio(self):
        for refusal in ((477, 1001), None):
            relay = Relay(replies=(refusal, (477, 1000)))
            async with relay.client() as client:
                await client.async_talk(source_of(bytes(1010)))
                await asyncio.sleep(0.05)
            self.assertEqual([struct.unpack_from("<I", r, 4)[0] for r in relay.requests], [1022, 1002])
            self.assertEqual(len(relay.packets), 1)

    async def test_refusal_never_starts_the_source(self):
        relay, started, rates = Relay(replies=((477, 1001),) * 2), asyncio.Event(), []
        async with relay.client() as client:
            with self.assertRaises(errors.CloudError):
                await client.async_talk(source_of(bytes(1010), rates=rates), started=started)
        self.assertFalse(started.is_set())
        self.assertEqual((rates, relay.packets), ([], []))

    async def test_camera_can_select_the_wide_speaker_rate(self):
        relay, rates = Relay(rate_flag=1), []
        async with relay.client() as client:
            await client.async_talk(source_of(bytes(1010), rates=rates))
        self.assertEqual(rates, [16000])

    async def test_quiet_talk_is_kept_alive_and_cancel_closes_it(self):
        relay = Relay()

        async def silent(rate):
            await asyncio.sleep(60)
            yield b""

        async with relay.client() as client:
            task = asyncio.create_task(client.async_talk(silent))
            await asyncio.sleep(4.6)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0.05)
        self.assertEqual([header for header, _ in relay.packets], [struct.pack("<I12x", 188)])
        self.assertFalse(relay.live_open)

    def test_resampler_and_media_decode_keep_duration(self):
        pytest.importorskip("av")
        import tempfile, wave
        pcm = array("h", tone(16000, 16000)).tobytes()
        half = audio.PCMResampler(16000, 8000).convert(pcm)
        self.assertAlmostEqual(len(half) / 2, 8000, delta=100)
        self.assertEqual(audio.PCMResampler(8000, 8000).convert(b"abc"), b"ab")
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "tone.wav")
            with wave.open(path, "wb") as file:
                file.setnchannels(2); file.setsampwidth(2); file.setframerate(44100)
                file.writeframes(bytes(44100 * 4 * 2))
            self.assertAlmostEqual(len(audio.decode_media(path, max_seconds=10)) / 32000, 2, delta=0.05)
            self.assertEqual(len(audio.decode_media(path, max_seconds=1)), 32000)


if __name__ == "__main__":
    unittest.main()

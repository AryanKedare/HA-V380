"""Offline V380 talk transport tests; does not open a camera or microphone."""

import importlib
from pathlib import Path
import struct
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

PKG = "_v380_talk_tests"
package = types.ModuleType(PKG)
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/v380_cloud")]
sys.modules[PKG] = package
talk = importlib.import_module(PKG + ".talk")
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


class ProtocolTests(unittest.TestCase):
    def test_exact_native_talk_handshake(self):
        data = talk.talk_request(42, "42.nvdvr.net", 8800, 0x12345678, 19)
        self.assertEqual(len(data), 256)
        self.assertEqual(struct.unpack_from("<II", data), (377, 1002))
        self.assertEqual(data[8:58].rstrip(b"\x00"), b"42.nvdvr.net")
        self.assertEqual(struct.unpack_from("<IIIII", data, 58), (8800, 42, 0x12345678, 19, 0))
        with self.assertRaises(ValueError):
            talk.talk_request(0, "0.nvdvr.net", 8800, 1, 1)

    def test_talk_ack_and_keepalive(self):
        self.assertFalse(talk.talk_response(struct.pack("<II", 2000, 0) + bytes(24)))
        self.assertTrue(talk.talk_response(struct.pack("<II", 477, 1000) + bytes(24)))
        for bad in (b"", bytes(32), struct.pack("<II", 477, 1001) + bytes(24)):
            with self.assertRaises(talk.CloudError):
                talk.talk_response(bad)

    def test_pcm_block_encodes_and_roundtrips(self):
        from _v380_talk_tests.audio import IMADecoder
        silence, index = talk.encode_ima_block(bytes(talk.PCM_BLOCK_BYTES))
        self.assertEqual(len(silence), 256)
        self.assertEqual(index, 0)
        self.assertEqual(IMADecoder.decode_block(silence), [0] * 504)
        ramp = struct.pack("<505h", *(int((i - 252) * 70) for i in range(505)))
        encoded, final_step = talk.encode_ima_block(ramp)
        self.assertEqual(len(encoded), 256)
        self.assertTrue(0 <= final_step <= 88)
        decoded = IMADecoder.decode_block(encoded)
        self.assertEqual(len(decoded), 504)
        self.assertGreater(decoded[-1], decoded[0] + 15000)
        with self.assertRaises(ValueError):
            talk.encode_ima_block(b"\x00" * 100)

    def test_talk_frame_header(self):
        packet = talk.talk_audio_packet(bytes(256), 254)
        self.assertEqual(len(packet), 272)
        self.assertEqual(struct.unpack_from("<I", packet), (1013,))
        self.assertEqual(packet[4:7], b"\x01\x00\x16")
        self.assertEqual(struct.unpack_from("<H", packet, 13), (256,))
        self.assertEqual(packet[15], 254)


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_handshake_encrypt_send_and_close(self):
        class Writer:
            def __init__(self):
                self.packets = []
                self.closed = False
            def write(self, packet):
                self.packets.append(bytes(packet))
            async def drain(self):
                return None
            def close(self):
                self.closed = True
            async def wait_closed(self):
                return None

        writer = Writer()
        client = talk.CloudTalkClient({"device_id": 42, "type": 0}, "secret")
        acknowledgements = [struct.pack("<II", 2000, 0) + bytes(24),
                            struct.pack("<II", 477, 1000) + bytes(24)]
        with patch.object(client, "async_relays", new=AsyncMock(return_value=["relay.invalid"])), \
             patch.object(client, "_login", new=AsyncMock(return_value={
                 "version": 31, "handle": 0x12345678, "session": 19})), \
             patch.object(client, "_open", new=AsyncMock(return_value=(object(), writer))), \
             patch.object(client, "_read", new=AsyncMock(side_effect=acknowledgements)):
            await client.async_open_talk()
            self.assertEqual(writer.packets[0][:8], struct.pack("<II", 377, 1002))
            await client.async_send_pcm(bytes(1010))
            encrypted = writer.packets[1][16:]
            self.assertEqual(len(encrypted), 256)
            decryptor = Cipher(algorithms.AES(talk.media_key(0x12345678)), modes.ECB()).decryptor()
            self.assertEqual(decryptor.update(encrypted) + decryptor.finalize(), bytes(256))
            self.assertEqual(client._frame_id, 1)
            await client.async_close()
        self.assertTrue(writer.closed)

    async def test_invalid_authorization_never_sends_audio(self):
        class Writer:
            def __init__(self): self.packets = []
            def write(self, data): self.packets.append(bytes(data))
            async def drain(self): pass
            def close(self): pass
            async def wait_closed(self): pass
        writer = Writer()
        client = talk.CloudTalkClient({"device_id": 42, "type": 0})
        with patch.object(client, "async_relays", new=AsyncMock(return_value=["relay.invalid"])), \
             patch.object(client, "_login", new=AsyncMock(return_value={
                 "version": 31, "handle": 1, "session": 2})), \
             patch.object(client, "_open", new=AsyncMock(return_value=(object(), writer))), \
             patch.object(client, "_read", new=AsyncMock(return_value=bytes(32))):
            with self.assertRaises(talk.CloudError):
                await client.async_open_talk()
        self.assertEqual(len(writer.packets), 1)
        await client.async_close()

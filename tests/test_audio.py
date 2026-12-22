"""Offline native V380 microphone decoder and MPEG-TS audio tests.

No vendor camera or credentials are required. The AES fixture is independently
encrypted and the media payload is checked with FFmpeg/PyAV when available.
"""

from __future__ import annotations

import importlib
from pathlib import Path
import struct
import sys
import types
import unittest

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

PKG = "_v380_audio_tests"
module = types.ModuleType(PKG)
module.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/v380_cloud")]
sys.modules[PKG] = module
audio = importlib.import_module(PKG + ".audio")
live = importlib.import_module(PKG + ".live")
mpegts = importlib.import_module(PKG + ".mpegts")


def frame_packet(codec_type: int, payload: bytes) -> tuple[bytes, bytes]:
    """Outer 0x7f chunk has explicit codec, inner frame has 16-byte metadata."""
    body = struct.pack("<IHHQ", 1, 0, 0, 1000) + payload
    header = bytearray(12)
    header[:2] = bytes([0x7F, codec_type])
    struct.pack_into("<HHH", header, 3, 1, 0, len(body))
    return bytes(header), body


class AudioDecodeTests(unittest.TestCase):
    def test_self_contained_block_is_bounded_and_low_first(self):
        block = bytes(4) + bytes(252)
        self.assertEqual(len(audio.IMADecoder.decode_block(block)), 504)
        self.assertEqual(set(audio.IMADecoder.decode_block(block)), {0})
        rising = b"\x00\x00\x00\x00" + bytes([0x01]) + bytes(251)
        self.assertEqual(audio.IMADecoder.decode_block(rising)[:2], [1, 1])
        for bad in (b"", bytes(255), b"\x00\x00\x59\x00" + bytes(252),
                    b"\x00\x00\x00\x01" + bytes(252)):
            with self.assertRaises(ValueError):
                audio.IMADecoder.decode_block(bad)

    def test_legacy_state_and_alaw(self):
        d = audio.IMADecoder()
        part1 = d.decode(b"\x10")
        part2 = d.decode(b"\x10")
        continuous = audio.IMADecoder().decode(b"\x10\x10")
        self.assertEqual(part1 + part2, continuous)
        self.assertEqual(audio.decode_alaw(b"\xd5\x55"), [8, -8])

    def test_encrypted_v31_audio_is_decrypted_as_full_aes_blocks(self):
        key_handle = 0x12345678
        plain = b"\x00\x00\x00\x00" + bytes(252)
        key = struct.pack("<IQI", key_handle, 0x618123462C14795C, 0x82800DF0)
        enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
        ciphertext = enc.update(plain) + enc.finalize()
        header, payload = frame_packet(0x16, ciphertext)
        result = live.FrameDecoder(key_handle, 31, 0).feed(header, payload)
        self.assertEqual(result.codec, "ima_adpcm_block")
        self.assertEqual(result.payload, plain)
        self.assertEqual(audio.IMADecoder.decode_block(result.payload), [0] * 504)

    def test_unknown_v31_audio_is_dropped_without_crashing_video(self):
        header, payload = frame_packet(0x16, bytes(32))
        self.assertIsNone(live.FrameDecoder(7, 31, 0).feed(header, payload))

    def test_old_audio_and_alaw(self):
        header, payload = frame_packet(0x16, bytes(4) + b"\x10\x20")
        result = live.FrameDecoder(7, 30, 0).feed(header, payload)
        self.assertEqual((result.codec, result.payload), ("ima_adpcm", b"\x10\x20"))
        header, payload = frame_packet(0x1A, b"\xd5\x55")
        result = live.FrameDecoder(7, 30, 0).feed(header, payload)
        self.assertEqual((result.codec, result.payload), ("alaw", b"\xd5\x55"))

    def test_adts_header(self):
        header = audio.adts_header(127)
        self.assertEqual(header[:2], b"\xff\xf1")
        self.assertEqual((header[2] >> 2) & 15, 11)
        self.assertEqual(((header[3] & 3) << 11) | (header[4] << 3) | (header[5] >> 5), 134)
        with self.assertRaises(ValueError):
            audio.adts_header(9000)


class EncodedPlaybackTests(unittest.TestCase):
    def test_audio_and_video_multiplex_decode(self):
        try:
            import av
        except ImportError:
            self.skipTest("PyAV unavailable outside Home Assistant stream environment")
        import io
        from fractions import Fraction

        encoder = av.CodecContext.create("libx264", "w")
        encoder.width = encoder.height = 64
        encoder.pix_fmt = "yuv420p"
        encoder.time_base = Fraction(1, 25)
        encoder.framerate = Fraction(25, 1)
        encoder.options = {"preset": "ultrafast", "tune": "zerolatency"}
        encoder.open()
        mux = mpegts.MpegTsMuxer("h264", audio=True)
        aac = audio.AACAudioEncoder()
        ts = bytearray()
        for i in range(35):
            picture = av.VideoFrame(64, 64, "yuv420p")
            picture.pts, picture.time_base = i, Fraction(1, 25)
            for plane in picture.planes:
                plane.update(bytes([i % 20]) * plane.buffer_size)
            for pkt in encoder.encode(picture):
                ts.extend(mux.push(bytes(pkt), i / 25, keyframe=pkt.is_keyframe))
            # 320 audio samples at 8 kHz per 40ms video frame.
            for adts in aac.encode([0] * 320):
                ts.extend(mux.push_audio(adts, i / 25))
        for pkt in encoder.encode(None):
            ts.extend(mux.push(bytes(pkt)))
        self.assertEqual(len(ts) % 188, 0)
        self.assertTrue(all(ts[p] == 0x47 for p in range(0, len(ts), 188)))
        with av.open(io.BytesIO(ts), format="mpegts") as container:
            self.assertEqual(container.streams.video[0].codec_context.name, "h264")
            self.assertEqual(container.streams.audio[0].codec_context.name, "aac")
            decoded = list(container.decode())
            self.assertGreater(len([x for x in decoded if isinstance(x, av.VideoFrame)]), 10)
            self.assertGreater(len([x for x in decoded if isinstance(x, av.AudioFrame)]), 2)

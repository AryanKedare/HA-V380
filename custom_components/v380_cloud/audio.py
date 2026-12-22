"""Decode V380 microphone audio and encode AAC for the HLS MPEG-TS transport.

The native 0x16 frame carries 8-kHz mono IMA ADPCM. Legacy streams
use high-first nibbles with continuous state; v31+ devices use self-contained
256-byte AES-encrypted blocks with low-first nibbles. Some old cameras send
8-kHz A-law (0x1a). AAC encoding uses Home Assistant's PyAV dependency and
is instantiated only after a supported audio frame actually arrives.

Audio decoding failures cannot interrupt the camera's video stream.
"""

from __future__ import annotations

from array import array
from fractions import Fraction
import struct
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .live import Frame

SAMPLE_RATE = 8000
AAC_FRAME_SIZE = 1024
STEPS = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31,
    34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130,
    143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408,
    449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166,
    1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749,
    3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484,
    7132, 7853, 8630, 9493, 10442, 11487, 12635, 13899, 15289,
    16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)
INDEX = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)


class IMADecoder:
    """Independent sample/step-index state for one legacy audio session."""

    def __init__(self) -> None:
        self.predictor = 0
        self.step_index = 0

    def _sample(self, nibble: int) -> int:
        step = STEPS[self.step_index]
        diff = ((2 * (nibble & 7) + 1) * step) >> 3
        self.predictor = max(-32768, min(32767, self.predictor - diff if nibble & 8 else self.predictor + diff))
        self.step_index = max(0, min(88, self.step_index + INDEX[nibble]))
        return self.predictor

    def decode(self, data: bytes) -> list[int]:
        """Legacy continuous ADPCM: high nibble precedes low nibble."""
        result: list[int] = []
        for value in data:
            result.append(self._sample(value >> 4))
            result.append(self._sample(value & 15))
        return result

    @staticmethod
    def decode_block(data: bytes) -> list[int]:
        """Protocol-31 ADPCM: one block, low nibble first."""
        if len(data) != 256 or data[2] > 88 or data[3] != 0:
            raise ValueError("Invalid V380 microphone block")
        decoder = IMADecoder()
        decoder.predictor = struct.unpack_from("<h", data)[0]
        decoder.step_index = data[2]
        result: list[int] = []
        for value in data[4:]:
            result.append(decoder._sample(value & 15))
            result.append(decoder._sample(value >> 4))
        return result


def decode_alaw(data: bytes) -> list[int]:
    """ITU-T G.711 A-law (8 kHz, one sample per byte)."""
    result: list[int] = []
    for value in data:
        value ^= 0x55
        sample = ((value & 15) << 4) + 8
        segment = (value & 0x70) >> 4
        if segment:
            sample = (sample + 0x100) << (segment - 1)
        result.append(sample if value & 0x80 else -sample)
    return result


def adts_header(size: int) -> bytes:
    """ADTS AAC-LC, 8 kHz, mono, without CRC."""
    length = size + 7
    if not 7 <= length <= 8191:
        raise ValueError("Invalid AAC access-unit length")
    profile, rate_index, channels = 1, 11, 1
    return bytes((
        0xFF, 0xF1,
        (profile << 6) | (rate_index << 2) | (channels >> 2),
        ((channels & 3) << 6) | (length >> 11),
        (length >> 3) & 255,
        ((length & 7) << 5) | 0x1F,
        0xFC,
    ))


class AACAudioEncoder:
    """Small persistent AAC encoder; never starts an external process."""

    def __init__(self) -> None:
        import av  # Home Assistant's stream dependency.

        self._av = av
        self._codec = av.CodecContext.create("aac", "w")
        self._codec.sample_rate = SAMPLE_RATE
        self._codec.layout = "mono"
        self._codec.format = "fltp"
        self._codec.bit_rate = 32000
        self._codec.time_base = Fraction(1, SAMPLE_RATE)
        self._codec.open()
        self._buffer = array("h")
        self._samples_encoded = 0

    def encode(self, samples: list[int]) -> list[bytes]:
        """Encode complete 1024-sample AAC frames; retain partial blocks."""
        self._buffer.extend(samples)
        packets: list[bytes] = []
        while len(self._buffer) >= AAC_FRAME_SIZE:
            raw = self._buffer[:AAC_FRAME_SIZE]
            del self._buffer[:AAC_FRAME_SIZE]
            frame = self._av.AudioFrame(format="fltp", layout="mono", samples=AAC_FRAME_SIZE)
            frame.sample_rate = SAMPLE_RATE
            frame.pts = self._samples_encoded
            frame.time_base = Fraction(1, SAMPLE_RATE)
            values = array("f", (sample / 32768.0 for sample in raw))
            frame.planes[0].update(values.tobytes())
            self._samples_encoded += AAC_FRAME_SIZE
            for packet in self._codec.encode(frame):
                body = bytes(packet)
                packets.append(adts_header(len(body)) + body)
        return packets


class V380AudioPipeline:
    """Decode supported V380 microphone frames and emit ADTS AAC packets."""

    def __init__(self) -> None:
        self._legacy = IMADecoder()
        self._encoder: AACAudioEncoder | None = None

    def push(self, frame: Frame) -> list[bytes]:
        if frame.codec == "ima_adpcm_block":
            samples = IMADecoder.decode_block(frame.payload)
        elif frame.codec == "ima_adpcm":
            samples = self._legacy.decode(frame.payload)
        elif frame.codec == "alaw":
            samples = decode_alaw(frame.payload)
        elif frame.codec == "aac" and frame.payload.startswith(b"\xff\xf1"):
            # Already ADTS, with no transcoding needed.
            return [frame.payload]
        else:
            return []
        if not samples:
            return []
        if self._encoder is None:
            self._encoder = AACAudioEncoder()
        return self._encoder.encode(samples)

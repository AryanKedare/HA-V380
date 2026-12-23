"""Decode V380 microphone audio and encode AAC for the HLS MPEG-TS transport.

The native 0x16 frame carries 8-kHz mono IMA ADPCM. Legacy streams
use high-first nibbles with continuous state; v31+ devices use self-contained
256-byte AES-encrypted blocks with low-first nibbles. Some old cameras send
8-kHz A-law (0x1a). AAC encoding uses Home Assistant's PyAV dependency and
is instantiated only after a supported audio frame actually arrives.

Some cameras announce a 16-kHz microphone in their media parameter packets.
Everything is resampled to one fixed 16-kHz AAC track: Home Assistant selects
the audio track once, from the first packets of a stream, and never revisits
that choice. LiveAudioTrack therefore emits silence until (and whenever) the
camera sends no microphone data, so late audio is not lost for the session.

Audio decoding failures cannot interrupt the camera's video stream.
"""

from __future__ import annotations

from array import array
from collections.abc import Iterable
from fractions import Fraction
import struct
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .live import Frame

SAMPLE_RATE = 8000  # Default microphone rate.
TRACK_SAMPLE_RATE = 16000  # Fixed rate of the AAC track given to Home Assistant.
AAC_FRAME_SIZE = 1024
ADPCM_BLOCK_SIZE = 256
ADPCM_BLOCK_SAMPLES = 505  # One in the block header, then two per byte.
_ADTS_RATES = (96000, 88200, 64000, 48000, 44100, 32000, 24000,
               22050, 16000, 12000, 11025, 8000, 7350)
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


class IMAEncoder:
    """Encode speaker audio as the app does: self-contained 256-byte blocks."""

    def __init__(self) -> None:
        self.step_index = 0

    def encode_block(self, samples: Iterable[int]) -> bytes:
        """Encode exactly 505 samples; the first one is stored in the header."""
        values = list(samples)
        if len(values) != ADPCM_BLOCK_SAMPLES:
            raise ValueError("Invalid V380 speaker block")
        predictor, index = values[0], self.step_index
        result = bytearray(struct.pack("<hBB", predictor, index, 0))
        nibbles: list[int] = []
        for sample in values[1:]:
            step = STEPS[index]
            delta = sample - predictor
            nibble = min(7, abs(delta) * 4 // step) | (8 if delta < 0 else 0)
            diff = ((2 * (nibble & 7) + 1) * step) >> 3
            predictor += -diff if nibble & 8 else diff
            predictor = max(-32768, min(32767, predictor))
            index = max(0, min(88, index + INDEX[nibble]))
            nibbles.append(nibble)
        for low, high in zip(nibbles[::2], nibbles[1::2]):
            result.append(low | high << 4)
        self.step_index = index
        return bytes(result)


class PCMResampler:
    """Streaming conversion of mono 16-bit little-endian PCM between rates."""

    def __init__(self, source_rate: int, target_rate: int) -> None:
        self._source_rate = source_rate
        self._resampler = None
        if source_rate != target_rate:
            import av

            self._resampler = av.AudioResampler(format="s16", layout="mono", rate=target_rate)

    def convert(self, data: bytes) -> bytes:
        data = data[:len(data) // 2 * 2]
        if self._resampler is None or not data:
            return data
        import av

        frame = av.AudioFrame(format="s16", layout="mono", samples=len(data) // 2)
        frame.sample_rate = self._source_rate
        frame.planes[0].update(data)
        return b"".join(bytes(part.planes[0])[:part.samples * 2]
                        for part in self._resampler.resample(frame))


def decode_media(url: str, *, max_seconds: float, sample_rate: int = TRACK_SAMPLE_RATE) -> bytes:
    """Blocking decode of an audio file into bounded mono 16-bit PCM."""
    import av

    limit = int(max_seconds * sample_rate) * 2
    result = bytearray()
    with av.open(url, timeout=(10.0, 10.0)) as container:
        if not container.streams.audio:
            raise ValueError("The media has no audio track")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=sample_rate)
        for frame in container.decode(audio=0):
            for part in resampler.resample(frame):
                result.extend(bytes(part.planes[0])[:part.samples * 2])
            if len(result) >= limit:
                return bytes(result[:limit])
        for part in resampler.resample(None):
            result.extend(bytes(part.planes[0])[:part.samples * 2])
    return bytes(result[:limit])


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


def adts_header(size: int, sample_rate: int = SAMPLE_RATE) -> bytes:
    """ADTS AAC-LC, mono, without CRC."""
    length = size + 7
    if not 7 <= length <= 8191:
        raise ValueError("Invalid AAC access-unit length")
    profile, rate_index, channels = 1, _ADTS_RATES.index(sample_rate), 1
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

    def __init__(self, sample_rate: int = SAMPLE_RATE) -> None:
        import av  # Home Assistant's stream dependency.

        self._av = av
        self.sample_rate = sample_rate
        self._codec = av.CodecContext.create("aac", "w")
        self._codec.sample_rate = sample_rate
        self._codec.layout = "mono"
        self._codec.format = "fltp"
        self._codec.bit_rate = 32000
        self._codec.time_base = Fraction(1, sample_rate)
        self._codec.open()
        self._buffer = array("h")
        self._samples_encoded = 0

    def encode(self, samples: Iterable[int]) -> list[bytes]:
        """Encode complete 1024-sample AAC frames; retain partial blocks."""
        self._buffer.extend(samples)
        packets: list[bytes] = []
        while len(self._buffer) >= AAC_FRAME_SIZE:
            raw = self._buffer[:AAC_FRAME_SIZE]
            del self._buffer[:AAC_FRAME_SIZE]
            frame = self._av.AudioFrame(format="fltp", layout="mono", samples=AAC_FRAME_SIZE)
            frame.sample_rate = self.sample_rate
            frame.pts = self._samples_encoded
            frame.time_base = Fraction(1, self.sample_rate)
            values = array("f", (sample / 32768.0 for sample in raw))
            frame.planes[0].update(values.tobytes())
            self._samples_encoded += AAC_FRAME_SIZE
            for packet in self._codec.encode(frame):
                body = bytes(packet)
                packets.append(adts_header(len(body), self.sample_rate) + body)
        return packets


class V380AudioPipeline:
    """Decode supported V380 microphone frames and emit ADTS AAC packets."""

    def __init__(self) -> None:
        self._legacy = IMADecoder()
        self._encoder = AACAudioEncoder(TRACK_SAMPLE_RATE)
        self._resampler = None
        self._resampler_rate = 0
        self._aac_decoder = None

    def _resample(self, frame) -> array:
        """Convert one PyAV frame of any layout and rate to track samples."""
        import av

        if self._resampler is None or self._resampler_rate != frame.sample_rate:
            self._resampler = av.AudioResampler(format="s16", layout="mono", rate=TRACK_SAMPLE_RATE)
            self._resampler_rate = frame.sample_rate
        result = array("h")
        for part in self._resampler.resample(frame):
            result.frombytes(bytes(part.planes[0])[:part.samples * 2])
        return result

    def _decode(self, frame: Frame) -> array:
        import av

        if frame.codec == "aac":
            if len(frame.payload) < 8 or frame.payload[0] != 0xFF or frame.payload[1] & 0xF6 != 0xF0:
                return array("h")
            if self._aac_decoder is None:
                self._aac_decoder = av.CodecContext.create("aac", "r")
            result = array("h")
            for decoded in self._aac_decoder.decode(av.Packet(frame.payload)):
                result.extend(self._resample(decoded))
            return result
        samples: list[int] = []
        if frame.codec == "ima_adpcm_block":
            for offset in range(0, len(frame.payload), ADPCM_BLOCK_SIZE):
                block = frame.payload[offset:offset + ADPCM_BLOCK_SIZE]
                samples.extend(struct.unpack_from("<h", block))
                samples.extend(IMADecoder.decode_block(block))
        elif frame.codec == "ima_adpcm":
            samples = self._legacy.decode(frame.payload)
        elif frame.codec == "alaw":
            samples = decode_alaw(frame.payload)
        if not samples:
            return array("h")
        pcm = av.AudioFrame(format="s16", layout="mono", samples=len(samples))
        pcm.sample_rate = frame.sample_rate
        pcm.planes[0].update(array("h", samples).tobytes())
        return self._resample(pcm)

    def push(self, frame: Frame) -> list[bytes]:
        samples = self._decode(frame)
        return self._encoder.encode(samples) if samples else []

    def silence(self) -> list[bytes]:
        """Advance the track by one AAC frame of silence."""
        return self._encoder.encode(array("h", bytes(2 * AAC_FRAME_SIZE)))


class LiveAudioTrack:
    """Keep one gap-free AAC timeline alongside the camera's live video."""

    frame_seconds = AAC_FRAME_SIZE / TRACK_SAMPLE_RATE
    silence_after = 0.5   # Do not interrupt normal microphone jitter.
    maximum_lead = 1.0    # Bound drift when the camera clock runs fast.

    def __init__(self) -> None:
        self._pipeline = V380AudioPipeline()
        self._next = float("-inf")
        self._last_microphone = float("-inf")

    def _place(self, packets: list[bytes], now: float) -> list[tuple[bytes, float]]:
        result = []
        for packet in packets:
            if self._next > now + self.maximum_lead:
                break
            start = max(self._next, now)
            result.append((packet, start))
            self._next = start + self.frame_seconds
        return result

    def fill(self, now: float) -> list[tuple[bytes, float]]:
        """Return silence up to now when the microphone is not delivering."""
        if now - self._last_microphone < self.silence_after:
            return []
        if now - self._next > 2.0:
            self._next = now  # First frame, or resumed after a reconnect.
        result = []
        for _ in range(64):
            if self._next > now:
                break
            # The encoder buffers its first input, so this can yield nothing.
            for packet in self._pipeline.silence():
                result.append((packet, self._next))
                self._next += self.frame_seconds
        return result

    def push(self, frame: Frame, now: float) -> list[tuple[bytes, float]]:
        """Encode one microphone frame and place it on the shared timeline."""
        packets = self._pipeline.push(frame)
        if packets:
            self._last_microphone = now
        return self._place(packets, now)

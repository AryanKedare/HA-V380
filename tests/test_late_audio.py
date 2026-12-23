"""Live sound must survive a camera that starts its microphone late."""

import asyncio
import importlib
import io
import math
from pathlib import Path
import struct
import sys
import types

import pytest

av = pytest.importorskip("av")
pytest.importorskip("homeassistant")

PKG = "_v380_late_audio_tests"
package = types.ModuleType(PKG)
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components/v380_cloud")]
sys.modules[PKG] = package
audio = importlib.import_module(PKG + ".audio")
live = importlib.import_module(PKG + ".live")


def block(encoder, index, rate=8000):
    return encoder.encode_block(
        int(12000 * math.sin(2 * math.pi * 440 * (index * 505 + n) / rate)) for n in range(505))


def test_track_is_continuous_silence_until_sound_arrives_and_after_it_stops():
    track, encoder = audio.LiveAudioTrack(), audio.IMAEncoder()
    packets, now = [], 0.0
    index = 0
    while now < 6:
        packets += track.fill(now)
        if 2 <= now < 4:
            while index * 505 / 8000 <= now - 2:
                packets += track.push(live.Frame(block(encoder, index), "ima_adpcm_block", 0), now)
                index += 1
        now += 0.05
    times = [time for _, time in packets]
    assert times == sorted(times)
    assert max(b - a for a, b in zip(times, times[1:])) < 0.8
    assert times[0] < 0.2 and times[-1] > 5.7
    assert {packet[:4] for packet, _ in packets} == {packets[0][0][:4]}  # One constant format.


@pytest.mark.parametrize("outer,inner,rate", [(0x16, 0, 8000), (0x00, 22, 8000), (0x00, 25, 16000)])
def test_microphone_frames_are_recognised_by_outer_or_inner_type(outer, inner, rate):
    decoder = live.FrameDecoder(7, 31, 0)
    decoder.sample_rate = rate
    payload = live._aes_ecb(block(audio.IMAEncoder(), 0) * 2, live.media_key(7))
    data = struct.pack("<IHHQ", 1, inner, 0, 5) + payload
    header = bytes((0x7F, outer, 0)) + struct.pack("<HHH", 1, 0, len(data)) + bytes(3)
    frame = decoder.feed(header, data)
    assert (frame.codec, frame.sample_rate, len(frame.payload)) == ("ima_adpcm_block", rate, 512)


def test_unknown_microphone_data_is_counted_not_fatal():
    decoder = live.FrameDecoder(7, 31, 0)
    data = struct.pack("<IHHQ", 1, 22, 0, 5) + bytes(100)
    header = bytes((0x7F, 0x16, 0)) + struct.pack("<HHH", 1, 0, len(data)) + bytes(3)
    assert decoder.feed(header, data) is None
    assert (decoder.audio_ignored, decoder.last_ignored_audio) == (1, (0x16, 100))


def test_home_assistant_hls_contains_sound_that_starts_two_seconds_late(tmp_path):
    from test_hls_pipeline import async_stream_endpoint_url, environment, until, video_frames

    async def source(device_id, **kwargs):
        frames, encoder = video_frames(), audio.IMAEncoder()
        loop = asyncio.get_running_loop()
        begin, video, sound = loop.time(), 0, 0
        while True:
            now = loop.time() - begin
            while video * 0.05 <= now:
                yield frames[video % len(frames)]
                video += 1
            while sound * 505 / 8000 <= now - 2:
                yield live.Frame(block(encoder, sound), "ima_adpcm_block", 0, False, sound)
                sound += 1
            await asyncio.sleep(0.01)

    async def run():
        async with environment(tmp_path, source) as env:
            await async_stream_endpoint_url(env.hass, env.camera, "hls")
            output = env.camera.stream.outputs()["hls"]
            await until(lambda: output.sequences and output.sequences[-1] >= 7, timeout=30)
            segments = [output.get_segment(number) for number in list(output.sequences)[-4:-1]]
            media = segments[0].init + b"".join(part.data for item in segments for part in item.parts)
            with av.open(io.BytesIO(media), format="mp4") as container:
                assert container.streams.audio, "Home Assistant dropped the audio track"
                peak = max(float(abs(frame.to_ndarray()).max()) for frame in container.decode(audio=0))
        assert peak > 0.2

    asyncio.run(run())

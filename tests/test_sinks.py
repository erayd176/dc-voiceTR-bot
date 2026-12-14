from __future__ import annotations

import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from app.recording.sinks import (
    TARGET_SAMPLE_RATE,
    TimelineAudioSink,
    downsample_48k_stereo_to_16k_mono,
)


def _pcm_frame_48k_stereo(value: int = 1000, frames: int = 960) -> bytes:
    """Create a 20ms (960 stereo frames) 48kHz stereo int16 PCM buffer."""
    arr = np.full((frames, 2), value, dtype=np.int16)
    return arr.tobytes()


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TimelineAudioSinkTests(unittest.TestCase):
    def test_downsample_48k_stereo_to_16k_mono_preserves_level_and_rate(self) -> None:
        pcm = _pcm_frame_48k_stereo(value=2000, frames=960)
        mono_16k = downsample_48k_stereo_to_16k_mono(pcm)
        samples = np.frombuffer(mono_16k, dtype=np.int16)
        self.assertEqual(len(samples), 320)
        self.assertTrue(np.all(samples == 2000))

    def test_has_pycord_receive_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sink = TimelineAudioSink(Path(tmp))
            self.assertEqual(sink.__sink_listeners__, [])
            self.assertEqual(sink.walk_children(), [])
            self.assertFalse(sink.is_opus())

    def test_splits_utterances_on_silence_and_preserves_wall_clock_offsets(self) -> None:
        clock = FakeClock(1000.0)
        alice = SimpleNamespace(id=1, display_name="Alice", bot=False)
        bob = SimpleNamespace(id=2, display_name="Bob", bot=False)

        with tempfile.TemporaryDirectory() as tmp:
            sink = TimelineAudioSink(Path(tmp), silence_split_seconds=2.0, clock=clock)
            sink.init(SimpleNamespace())

            # Alice speaks at t=1.0s
            clock.advance(1.0)
            sink.write(SimpleNamespace(pcm=_pcm_frame_48k_stereo(1000), source=alice), alice)
            clock.advance(0.02)
            sink.write(SimpleNamespace(pcm=_pcm_frame_48k_stereo(1000), source=alice), alice)

            # Bob speaks at t=5.0s
            clock.advance(3.98)
            sink.write(SimpleNamespace(pcm=_pcm_frame_48k_stereo(1500), source=bob), bob)

            # Alice speaks again at t=30.0s (well after 2.0s silence split)
            clock.advance(25.0)
            sink.write(SimpleNamespace(pcm=_pcm_frame_48k_stereo(1200), source=alice), alice)

            sink.cleanup()
            chunks = sink.get_chunks()

            self.assertEqual(len(chunks), 3)
            self.assertEqual(chunks[0].user_id, 1)
            self.assertAlmostEqual(chunks[0].offset_seconds, 1.0, places=2)
            self.assertEqual(chunks[1].user_id, 2)
            self.assertAlmostEqual(chunks[1].offset_seconds, 5.0, places=2)
            self.assertEqual(chunks[2].user_id, 1)
            self.assertAlmostEqual(chunks[2].offset_seconds, 30.0, places=2)

            with wave.open(chunks[0].path, "rb") as wav:
                self.assertEqual(wav.getnchannels(), 1)
                self.assertEqual(wav.getsampwidth(), 2)
                self.assertEqual(wav.getframerate(), TARGET_SAMPLE_RATE)
                self.assertEqual(wav.getnframes(), 640)  # 2 x 20ms @ 16kHz

    def test_pads_short_mid_utterance_pauses(self) -> None:
        clock = FakeClock(500.0)
        user = SimpleNamespace(id=7, display_name="Alex", bot=False)

        with tempfile.TemporaryDirectory() as tmp:
            sink = TimelineAudioSink(Path(tmp), silence_split_seconds=2.0, clock=clock)
            sink.init(SimpleNamespace())

            sink.write(SimpleNamespace(pcm=_pcm_frame_48k_stereo(1000), source=user), user)
            # 0.5s pause (below 2.0s split threshold, above 0.08s pad threshold)
            clock.advance(0.5)
            sink.write(SimpleNamespace(pcm=_pcm_frame_48k_stereo(1000), source=user), user)
            sink.cleanup()

            chunks = sink.get_chunks()
            self.assertEqual(len(chunks), 1)
            # 20ms + 480ms silence + 20ms = ~0.52s
            self.assertAlmostEqual(chunks[0].duration_seconds, 0.52, places=2)

    def test_ignores_bot_audio_and_cleanup_is_idempotent(self) -> None:
        clock = FakeClock(0.0)
        bot_user = SimpleNamespace(id=99, display_name="Transcriber", bot=True)
        human = SimpleNamespace(id=10, display_name="Lukas", bot=False)

        with tempfile.TemporaryDirectory() as tmp:
            sink = TimelineAudioSink(Path(tmp), clock=clock)
            sink.init(SimpleNamespace())
            sink.write(SimpleNamespace(pcm=_pcm_frame_48k_stereo(500), source=bot_user), bot_user)
            sink.write(SimpleNamespace(pcm=_pcm_frame_48k_stereo(500), source=human), human)
            sink.cleanup()
            first = sink.get_chunks()
            sink.cleanup()
            second = sink.get_chunks()

            self.assertEqual(len(first), 1)
            self.assertEqual(first[0].user_id, 10)
            self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()

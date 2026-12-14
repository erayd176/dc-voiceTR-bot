from __future__ import annotations

import logging
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import discord
import numpy as np

from app.schemas.session import AudioChunk

LOGGER = logging.getLogger(__name__)

DISCORD_SAMPLE_RATE = 48_000
DISCORD_CHANNELS = 2
DISCORD_SAMPLE_WIDTH = 2
TARGET_SAMPLE_RATE = 16_000
DECIMATION_FACTOR = DISCORD_SAMPLE_RATE // TARGET_SAMPLE_RATE  # 3
FRAME_DURATION_SECONDS = 0.02
SHORT_GAP_PAD_THRESHOLD = 0.08


def downsample_48k_stereo_to_16k_mono(pcm_bytes: bytes) -> bytes:
    """Convert 48kHz stereo 16-bit PCM into 16kHz mono 16-bit PCM using 3-sample averaging."""
    if not pcm_bytes:
        return b""

    frame_bytes = DISCORD_CHANNELS * DISCORD_SAMPLE_WIDTH
    usable_len = (len(pcm_bytes) // frame_bytes) * frame_bytes
    if usable_len == 0:
        return b""

    samples = np.frombuffer(pcm_bytes[:usable_len], dtype=np.int16).reshape(-1, DISCORD_CHANNELS)
    mono = samples.astype(np.int32).mean(axis=1)

    groups = len(mono) // DECIMATION_FACTOR
    if groups == 0:
        return b""

    downsampled = mono[: groups * DECIMATION_FACTOR].reshape(groups, DECIMATION_FACTOR).mean(axis=1)
    return np.clip(np.rint(downsampled), -32768, 32767).astype(np.int16).tobytes()


@dataclass
class _SpeakerStream:
    user_id: int
    display_name: str
    chunk_index: int = 0
    wav_writer: wave.Wave_write | None = None
    chunk_path: Path | None = None
    chunk_offset: float = 0.0
    samples_written: int = 0
    last_packet_time: float = 0.0


class TimelineAudioSink(discord.sinks.Sink):
    """Stream per-speaker decoded PCM to disk as 16kHz mono WAV chunks aligned to meeting time.

    - Keeps RAM usage minimal even on multi-hour meetings.
    - Preserves exact wall-clock offsets across speakers so multi-speaker transcripts stay ordered.
    - Splits utterances on long silence gaps and caps chunk duration for optimal Whisper accuracy.
    """

    __sink_listeners__ = []
    encoding = "wav"

    def __init__(
        self,
        output_dir: Path,
        *,
        silence_split_seconds: float = 2.0,
        max_chunk_seconds: float = 300.0,
        clock: Any = time.monotonic,
    ) -> None:
        super().__init__()
        self.output_dir = output_dir
        self.audio_dir = output_dir / "audio"
        self.silence_split_seconds = max(0.5, float(silence_split_seconds))
        self.max_chunk_seconds = max(30.0, float(max_chunk_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._started_at: float = self._clock()
        self._streams: dict[int, _SpeakerStream] = {}
        self._chunks: list[AudioChunk] = []
        self._speaker_names: dict[int, str] = {}
        self._finalized = False

    def init(self, vc: Any) -> None:
        super().init(vc)
        with self._lock:
            self._started_at = self._clock()

    def is_opus(self) -> bool:
        return False

    def walk_children(self) -> list[discord.sinks.Sink]:
        return []

    @property
    def speaker_names(self) -> dict[int, str]:
        with self._lock:
            return dict(self._speaker_names)

    def get_chunks(self) -> list[AudioChunk]:
        with self._lock:
            return list(self._chunks)

    def write(self, data: Any, user: Any = None) -> None:
        pcm = getattr(data, "pcm", data)
        if not pcm:
            return

        source = user or getattr(data, "source", None)
        user_id = getattr(source, "id", None)
        if user_id is None:
            packet = getattr(data, "packet", None)
            user_id = getattr(packet, "ssrc", None)
        if user_id is None:
            return
        user_id = int(user_id)

        # Ignore audio from bots (including self) if Discord ever loops any packets back.
        if getattr(source, "bot", False):
            return

        mono_16k = downsample_48k_stereo_to_16k_mono(bytes(pcm))
        if not mono_16k:
            return

        display_name = (
            getattr(source, "display_name", None)
            or getattr(source, "global_name", None)
            or getattr(source, "name", None)
        )
        now = float(self._clock())

        with self._lock:
            if self._finalized:
                return

            if display_name:
                self._speaker_names[user_id] = str(display_name)

            stream = self._streams.get(user_id)
            if stream is None:
                stream = _SpeakerStream(
                    user_id=user_id,
                    display_name=self._speaker_names.get(user_id, f"user_{user_id}"),
                )
                self._streams[user_id] = stream
            elif display_name:
                stream.display_name = str(display_name)

            if stream.wav_writer is not None:
                gap = now - stream.last_packet_time
                current_duration = stream.samples_written / TARGET_SAMPLE_RATE
                if gap >= self.silence_split_seconds or current_duration >= self.max_chunk_seconds:
                    self._close_stream_chunk(stream)
                elif gap > SHORT_GAP_PAD_THRESHOLD:
                    pad_seconds = min(gap - FRAME_DURATION_SECONDS, self.silence_split_seconds)
                    pad_samples = int(round(pad_seconds * TARGET_SAMPLE_RATE))
                    if pad_samples > 0:
                        stream.wav_writer.writeframes(bytes(pad_samples * DISCORD_SAMPLE_WIDTH))
                        stream.samples_written += pad_samples

            if stream.wav_writer is None:
                offset = max(0.0, now - self._started_at)
                self._open_stream_chunk(stream, offset)

            assert stream.wav_writer is not None
            stream.wav_writer.writeframes(mono_16k)
            stream.samples_written += len(mono_16k) // DISCORD_SAMPLE_WIDTH
            stream.last_packet_time = now

    def cleanup(self) -> None:
        with self._lock:
            if self._finalized:
                return
            for stream in self._streams.values():
                if stream.wav_writer is not None:
                    self._close_stream_chunk(stream)
            self._chunks.sort(key=lambda item: (item.offset_seconds, item.user_id, item.path))
            self._finalized = True
            self.finished = True

    def _open_stream_chunk(self, stream: _SpeakerStream, offset_seconds: float) -> None:
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        stream.chunk_index += 1
        chunk_path = self.audio_dir / f"speaker_{stream.user_id}_{stream.chunk_index:04d}.wav"
        wav_writer = wave.open(str(chunk_path), "wb")
        wav_writer.setnchannels(1)
        wav_writer.setsampwidth(DISCORD_SAMPLE_WIDTH)
        wav_writer.setframerate(TARGET_SAMPLE_RATE)

        stream.wav_writer = wav_writer
        stream.chunk_path = chunk_path
        stream.chunk_offset = offset_seconds
        stream.samples_written = 0

    def _close_stream_chunk(self, stream: _SpeakerStream) -> None:
        wav_writer = stream.wav_writer
        chunk_path = stream.chunk_path
        samples_written = stream.samples_written
        offset = stream.chunk_offset

        stream.wav_writer = None
        stream.chunk_path = None
        stream.samples_written = 0

        if wav_writer is not None:
            try:
                wav_writer.close()
            except Exception:
                LOGGER.exception("Failed closing audio chunk %s", chunk_path)

        if chunk_path is None or not chunk_path.exists():
            return

        duration_seconds = samples_written / TARGET_SAMPLE_RATE
        size = chunk_path.stat().st_size
        if samples_written <= 0 or size <= 44:
            chunk_path.unlink(missing_ok=True)
            return

        self._chunks.append(
            AudioChunk(
                user_id=stream.user_id,
                display_name=stream.display_name,
                path=str(chunk_path),
                offset_seconds=offset,
                duration_seconds=duration_seconds,
                bytes_written=size,
            )
        )

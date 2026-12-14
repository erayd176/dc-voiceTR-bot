from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class AudioChunk:
    """A single time-aligned utterance WAV file recorded for one speaker."""

    user_id: int
    display_name: str
    path: str
    offset_seconds: float
    duration_seconds: float
    bytes_written: int

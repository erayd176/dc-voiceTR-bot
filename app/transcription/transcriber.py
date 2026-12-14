from __future__ import annotations

import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config import Settings
from app.schemas.session import AudioChunk
from app.transcription.models import Transcript
from app.transcription.transcript_builder import write_transcript_files

LOGGER = logging.getLogger(__name__)

MIN_CHUNK_DURATION_SECONDS = 0.25

# Known phantom subtitles Whisper models occasionally emit on silence / mic noise in German.
_HALLUCINATION_PHRASES = {
    "untertitel der amara.org-community",
    "untertitel im auftrag des zdf",
    "untertitel von stephanie geiges",
    "vielen dank fürs zuschauen",
    "vielen dank fürs zuhören",
    "danke fürs zuschauen",
    "danke fürs zuhören",
    "bis zum nächsten mal",
    "tschüss",
    "copyright",
    "swr 2021",
    "swr 2022",
    "wdr 2021",
    "wdr 2022",
}


def _normalize_for_hallucination_check(text: str) -> str:
    cleaned = re.sub(r"[^\w\s.\-]", "", text.lower()).strip()
    return re.sub(r"\s+", " ", cleaned)


def _is_likely_hallucination(text: str, *, no_speech_prob: float | None, duration: float) -> bool:
    normalized = _normalize_for_hallucination_check(text)
    if not normalized:
        return True
    if no_speech_prob is not None and no_speech_prob >= 0.85:
        return True
    if normalized in _HALLUCINATION_PHRASES:
        if no_speech_prob is None or no_speech_prob >= 0.4 or duration < 1.5:
            return True
    return False


@lru_cache(maxsize=4)
def _load_faster_whisper_model(
    model_name: str,
    device: str,
    compute_type: str,
    cpu_threads: int,
    download_root: str,
) -> Any:
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError(
            "faster-whisper is not installed. Run `pip install -r requirements.txt` "
            "or set TRANSCRIBER=none for a dry run."
        ) from exc

    LOGGER.info(
        "Loading faster-whisper model=%s device=%s compute_type=%s cpu_threads=%s",
        model_name,
        device,
        compute_type,
        cpu_threads,
    )
    kwargs: dict[str, Any] = {
        "device": device,
        "compute_type": compute_type,
        "download_root": download_root,
    }
    if cpu_threads > 0:
        kwargs["cpu_threads"] = cpu_threads
    return WhisperModel(model_name, **kwargs)


def transcribe_session(
    chunks: list[AudioChunk],
    output_dir: Path,
    cfg: Settings,
    *,
    meeting_info: dict[str, Any] | None = None,
) -> tuple[Transcript, Path]:
    if cfg.transcriber == "none":
        transcript = _disabled_transcript(chunks)
    else:
        transcript = []
        for chunk in chunks:
            if chunk.duration_seconds < MIN_CHUNK_DURATION_SECONDS:
                continue
            data = transcribe_chunk(chunk, cfg)
            transcript.append(data)

    md_path = write_transcript_files(
        transcript,
        output_dir,
        meeting_info=meeting_info,
        timezone_name=cfg.timezone,
    )
    return transcript, md_path


def transcribe_chunk(chunk: AudioChunk, cfg: Settings) -> dict[str, Any]:
    model = _load_faster_whisper_model(
        cfg.whisper_model,
        cfg.whisper_device,
        cfg.whisper_compute_type,
        cfg.whisper_cpu_threads,
        str(cfg.models_dir),
    )
    kwargs: dict[str, Any] = {
        "beam_size": cfg.whisper_beam_size,
        "vad_filter": cfg.vad_filter,
        "word_timestamps": cfg.word_timestamps,
        "condition_on_previous_text": cfg.condition_on_previous_text,
    }
    if cfg.whisper_language:
        kwargs["language"] = cfg.whisper_language
    if cfg.whisper_initial_prompt:
        kwargs["initial_prompt"] = cfg.whisper_initial_prompt
    if cfg.vad_filter and cfg.vad_min_silence_ms > 0:
        kwargs["vad_parameters"] = {"min_silence_duration_ms": cfg.vad_min_silence_ms}

    segments, info = model.transcribe(chunk.path, **kwargs)
    rendered_segments: list[dict[str, Any]] = []
    offset = chunk.offset_seconds

    for segment in segments:
        text = segment.text.strip()
        no_speech_prob = getattr(segment, "no_speech_prob", None)
        seg_duration = max(0.0, float(segment.end) - float(segment.start))
        if _is_likely_hallucination(text, no_speech_prob=no_speech_prob, duration=seg_duration):
            continue

        rendered_segments.append(
            {
                "start": round(offset + float(segment.start), 2),
                "end": round(offset + float(segment.end), 2),
                "text": text,
                "no_speech_prob": round(float(no_speech_prob), 4)
                if no_speech_prob is not None
                else None,
                "words": [
                    {
                        "start": round(offset + float(word.start), 2),
                        "end": round(offset + float(word.end), 2),
                        "word": word.word,
                        "probability": round(float(word.probability), 4),
                    }
                    for word in (segment.words or [])
                ],
            }
        )

    return {
        "user_id": chunk.user_id,
        "speaker_name": chunk.display_name,
        "audio_path": chunk.path,
        "offset_seconds": round(offset, 2),
        "duration_seconds": round(chunk.duration_seconds, 2),
        "language": getattr(info, "language", None),
        "language_probability": getattr(info, "language_probability", None),
        "segments": rendered_segments,
    }


def _disabled_transcript(chunks: list[AudioChunk]) -> Transcript:
    return [
        {
            "user_id": chunk.user_id,
            "speaker_name": chunk.display_name,
            "audio_path": chunk.path,
            "offset_seconds": round(chunk.offset_seconds, 2),
            "duration_seconds": round(chunk.duration_seconds, 2),
            "language": None,
            "language_probability": None,
            "segments": [],
        }
        for chunk in chunks
    ]

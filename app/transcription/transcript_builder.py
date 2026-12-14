from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.transcription.models import Transcript

SAME_SPEAKER_MERGE_GAP_SECONDS = 4.0

_UMLAUT_MAP = str.maketrans(
    {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
        "Ä": "Ae",
        "Ö": "Oe",
        "Ü": "Ue",
    }
)


def format_timestamp(seconds: float | int | None) -> str:
    if seconds is None:
        return "00:00"
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_duration(seconds: float | int | None) -> str:
    if seconds is None or seconds <= 0:
        return "00:00"
    total = int(round(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def slugify_meeting_name(name: str, max_length: int = 60) -> str:
    translated = name.translate(_UMLAUT_MAP).lower()
    slug = re.sub(r"[^a-z0-9]+", "-", translated).strip("-")
    if not slug:
        slug = "meeting"
    return slug[:max_length].rstrip("-") or "meeting"


def _resolve_timezone(timezone_name: str) -> Any:
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return timezone.utc


def _parse_dt(value: Any, tz: Any) -> datetime | None:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(tz)


def build_transcript_filename(
    meeting_name: str,
    started_at: datetime | str | None = None,
    *,
    timezone_name: str = "Europe/Berlin",
) -> str:
    tz = _resolve_timezone(timezone_name)
    dt = _parse_dt(started_at, tz) or datetime.now(tz)
    date_part = dt.strftime("%Y-%m-%d")
    slug = slugify_meeting_name(meeting_name)
    return f"{date_part}_{slug}.md"


def flatten_segments(transcript: Transcript) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for entry in transcript:
        speaker_name = entry.get("speaker_name") or f"user_{entry.get('user_id')}"
        user_id = entry.get("user_id")
        for segment in entry.get("segments", []):
            text = str(segment.get("text", "")).strip()
            if not text:
                continue
            lines.append(
                {
                    "user_id": user_id,
                    "speaker_name": speaker_name,
                    "start": float(segment.get("start") or 0.0),
                    "end": float(segment.get("end") or 0.0),
                    "text": text,
                }
            )
    lines.sort(key=lambda item: (item["start"], item["end"], str(item["user_id"])))
    return lines


def merge_consecutive_turns(
    segments: list[dict[str, Any]],
    *,
    max_gap_seconds: float = SAME_SPEAKER_MERGE_GAP_SECONDS,
) -> list[dict[str, Any]]:
    """Merge back-to-back segments by the same speaker into clean readable turns."""
    turns: list[dict[str, Any]] = []
    for seg in segments:
        if (
            turns
            and turns[-1]["user_id"] == seg["user_id"]
            and (seg["start"] - turns[-1]["end"]) <= max_gap_seconds
        ):
            turns[-1]["end"] = max(turns[-1]["end"], seg["end"])
            turns[-1]["text"] = f"{turns[-1]['text']} {seg['text']}".strip()
        else:
            turns.append(dict(seg))
    return turns


def build_transcript_markdown(
    transcript: Transcript,
    *,
    meeting_info: dict[str, Any] | None = None,
    timezone_name: str = "Europe/Berlin",
) -> str:
    info = meeting_info or {}
    tz = _resolve_timezone(timezone_name)
    title = str(info.get("meeting_name") or "Meeting Transkript").strip()
    channel_name = info.get("voice_channel_name")
    started_dt = _parse_dt(info.get("started_at"), tz)
    ended_dt = _parse_dt(info.get("ended_at"), tz)

    flattened = flatten_segments(transcript)
    turns = merge_consecutive_turns(flattened)

    participant_set = {
        str(entry.get("speaker_name") or f"user_{entry.get('user_id')}")
        for entry in transcript
        if entry.get("segments")
    }
    if not participant_set:
        participant_set = {
            str(name)
            for name in info.get("participants", [])
            if str(name).strip()
        }
    participants = sorted(participant_set, key=str.casefold)

    lines = [f"# {title}"]
    meta_lines: list[str] = []

    if started_dt is not None:
        if ended_dt is not None and ended_dt >= started_dt:
            tz_label = started_dt.tzname() or ""
            time_range = f"{started_dt.strftime('%Y-%m-%d %H:%M')}–{ended_dt.strftime('%H:%M')} {tz_label}".strip()
            duration_s = (ended_dt - started_dt).total_seconds()
        else:
            tz_label = started_dt.tzname() or ""
            time_range = f"{started_dt.strftime('%Y-%m-%d %H:%M')} {tz_label}".strip()
            duration_s = turns[-1]["end"] if turns else 0.0
        meta_lines.append(f"- **Datum:** {time_range}")
        meta_lines.append(f"- **Dauer:** {format_duration(duration_s)}")
    elif turns:
        meta_lines.append(f"- **Dauer:** {format_duration(turns[-1]['end'])}")

    if channel_name:
        meta_lines.append(f"- **Kanal:** {channel_name}")

    if participants:
        meta_lines.append(f"- **Teilnehmer:** {', '.join(participants)}")

    if meta_lines:
        lines.append("")
        lines.extend(meta_lines)

    lines.extend(["", "---", "", "## Transkript", ""])

    if not turns:
        lines.append("_Es wurde keine Sprache erkannt._")
        return "\n".join(lines) + "\n"

    for turn in turns:
        ts = format_timestamp(turn["start"])
        lines.append(f"**[{ts}] {turn['speaker_name']}:** {turn['text']}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_transcript_files(
    transcript: Transcript,
    output_dir: Path,
    *,
    meeting_info: dict[str, Any] | None = None,
    timezone_name: str = "Europe/Berlin",
) -> Path:
    info = meeting_info or {}
    meeting_name = str(info.get("meeting_name") or "Meeting")
    filename = build_transcript_filename(
        meeting_name,
        info.get("started_at"),
        timezone_name=timezone_name,
    )
    output_dir.mkdir(parents=True, exist_ok=True)

    (output_dir / "transcript_raw.json").write_text(
        json.dumps(transcript, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    markdown = build_transcript_markdown(
        transcript,
        meeting_info=info,
        timezone_name=timezone_name,
    )
    md_path = output_dir / filename
    md_path.write_text(markdown, encoding="utf-8")
    return md_path

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from app.bot.voice_manager import ActiveSession
from app.schemas.session import AudioChunk

LOGGER = logging.getLogger(__name__)


async def resolve_speaker_names(
    chunks: list[AudioChunk],
    *,
    sink_names: dict[int, str],
    guild: Any = None,
    bot: Any = None,
) -> dict[int, str]:
    """Resolve human-readable display names for all speakers in the recorded chunks."""
    resolved: dict[int, str] = {}
    user_ids = sorted({chunk.user_id for chunk in chunks})

    for user_id in user_ids:
        name = _cached_member_name(guild, user_id)
        if not name:
            name = sink_names.get(user_id)
        if not name and guild is not None and hasattr(guild, "fetch_member"):
            try:
                member = await guild.fetch_member(user_id)
                name = getattr(member, "display_name", None) or getattr(member, "name", None)
            except Exception:
                LOGGER.debug("Could not fetch guild member %s", user_id)
        if not name and bot is not None and hasattr(bot, "fetch_user"):
            try:
                user = await bot.fetch_user(user_id)
                name = getattr(user, "global_name", None) or getattr(user, "name", None)
            except Exception:
                LOGGER.debug("Could not fetch user %s", user_id)
        resolved[user_id] = name or f"user_{user_id}"

    for chunk in chunks:
        chunk.display_name = resolved[chunk.user_id]

    return resolved


def _cached_member_name(guild: Any, user_id: int) -> str | None:
    if guild is None:
        return None
    member = guild.get_member(user_id)
    if member is None:
        return None
    return getattr(member, "display_name", None) or getattr(member, "name", None)


def write_session_meta(
    session: ActiveSession,
    chunks: list[AudioChunk],
    status: str,
    *,
    error: str | None = None,
    transcript_filename: str | None = None,
) -> None:
    session.status = status
    speakers_summary: dict[int, dict[str, Any]] = {}
    for chunk in chunks:
        entry = speakers_summary.setdefault(
            chunk.user_id,
            {
                "user_id": chunk.user_id,
                "display_name": chunk.display_name,
                "chunks": 0,
                "speaking_seconds": 0.0,
                "bytes_written": 0,
            },
        )
        entry["chunks"] += 1
        entry["speaking_seconds"] = round(entry["speaking_seconds"] + chunk.duration_seconds, 2)
        entry["bytes_written"] += chunk.bytes_written

    payload: dict[str, Any] = {
        **session.to_meta(),
        "status": status,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "speakers": list(speakers_summary.values()),
        "audio_chunks": [asdict(chunk) for chunk in chunks],
    }
    if transcript_filename:
        payload["transcript_filename"] = transcript_filename
    if error:
        payload["error"] = error

    session.output_dir.mkdir(parents=True, exist_ok=True)
    (session.output_dir / "session_meta.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

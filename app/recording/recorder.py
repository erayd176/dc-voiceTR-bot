from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import discord

from app.bot.voice_manager import ActiveSession, remove_session, set_session_status
from app.config import Settings
from app.recording.audio_store import resolve_speaker_names, write_session_meta
from app.recording.sinks import TimelineAudioSink
from app.storage.session_repo import SessionRepository
from app.transcription.transcriber import transcribe_session
from app.transcription.transcript_builder import (
    flatten_segments,
    format_duration,
    merge_consecutive_turns,
    write_transcript_files,
)

LOGGER = logging.getLogger(__name__)


async def handle_finished_recording(
    sink: TimelineAudioSink,
    output_channel: Any,
    session: ActiveSession,
    cfg: Settings,
    *,
    bot: Any = None,
    stop_reason: str | None = None,
) -> None:
    repo = SessionRepository(cfg.database_path)
    session.cancel_auto_stop()
    if session.ended_at is None:
        session.ended_at = datetime.now(timezone.utc)

    set_session_status(session.guild_id, "processing")
    repo.update_status(session.guild_id, session.session_id, "processing")

    chunks = []
    try:
        sink.cleanup()
        # Disconnect from voice immediately so the bot leaves while Whisper runs.
        await _disconnect_sink(sink)

        chunks = sink.get_chunks()

        if session.discard_if_empty and not chunks:
            write_session_meta(session, chunks, "cancelled", error=stop_reason)
            repo.update_status(session.guild_id, session.session_id, "cancelled")
            LOGGER.info(
                "Discarded empty session %s (%s): %s",
                session.session_id,
                session.meeting_name,
                stop_reason or "no audio",
            )
            return

        guild = getattr(output_channel, "guild", None)
        if guild is None and bot is not None:
            guild = bot.get_guild(session.guild_id)

        sink_names = {**session.participants, **sink.speaker_names}
        resolved_names = await resolve_speaker_names(
            chunks,
            sink_names=sink_names,
            guild=guild,
            bot=bot,
        )
        session.participants.update(resolved_names)

        write_session_meta(session, chunks, "processing")

        meeting_info = {
            "meeting_name": session.meeting_name,
            "voice_channel_name": session.voice_channel_name,
            "started_at": session.started_at,
            "ended_at": session.ended_at,
            "participants": list(session.participants.values()),
        }

        if chunks:
            transcript, md_path = await asyncio.to_thread(
                transcribe_session,
                chunks,
                session.output_dir,
                cfg,
                meeting_info=meeting_info,
            )
        else:
            transcript = []
            md_path = await asyncio.to_thread(
                write_transcript_files,
                transcript,
                session.output_dir,
                meeting_info=meeting_info,
                timezone_name=cfg.timezone,
            )

        write_session_meta(
            session,
            chunks,
            "complete",
            transcript_filename=md_path.name,
        )
        repo.update_status(session.guild_id, session.session_id, "complete")

        turns = merge_consecutive_turns(flatten_segments(transcript))
        await _send_transcript(output_channel, session, md_path, turns, cfg)
    except Exception as exc:
        LOGGER.exception("Failed processing recording session %s", session.session_id)
        error_path = session.output_dir / "error.txt"
        error_path.parent.mkdir(parents=True, exist_ok=True)
        error_path.write_text(f"{type(exc).__name__}: {exc}\n", encoding="utf-8")
        write_session_meta(session, chunks, "failed", error=str(exc))
        repo.mark_failed(session.guild_id, session.session_id, str(exc))
        await _disconnect_sink(sink)
        await _safe_send(
            output_channel,
            f"Fehler beim Transkribieren von **{session.meeting_name}** (`{session.session_id}`): `{type(exc).__name__}`.",
        )
    finally:
        remove_session(session.guild_id)


async def _disconnect_sink(sink: Any) -> None:
    voice_client = getattr(sink, "vc", None)
    if voice_client is None:
        return
    try:
        await voice_client.disconnect(force=True)
    except Exception:
        LOGGER.exception("Failed to disconnect voice client after recording.")


async def _send_transcript(
    output_channel: Any,
    session: ActiveSession,
    md_path: Path,
    turns: list[dict[str, Any]],
    cfg: Settings,
) -> None:
    if output_channel is None:
        LOGGER.warning("No output channel configured for session %s", session.session_id)
        return

    duration_s = (
        (session.ended_at - session.started_at).total_seconds()
        if session.ended_at is not None
        else 0.0
    )
    speakers = sorted({str(t["speaker_name"]) for t in turns}, key=str.casefold)
    if not speakers:
        speakers = sorted(set(session.participants.values()), key=str.casefold)

    meta_parts = [f"Dauer: {format_duration(duration_s)}"]
    if speakers:
        meta_parts.append(f"Teilnehmer: {', '.join(speakers)}")
    meta_parts.append(f"{len(turns)} Beiträge")

    message = f"**Transkript fertig: {session.meeting_name}**\n" + " · ".join(meta_parts)

    max_bytes = cfg.max_upload_mb * 1024 * 1024
    if md_path.exists() and md_path.stat().st_size <= max_bytes:
        await _safe_send(
            output_channel,
            message,
            file=discord.File(str(md_path), filename=md_path.name),
        )
    else:
        await _safe_send(
            output_channel,
            f"{message}\nDatei `{md_path.name}` überschreitet das Upload-Limit ({cfg.max_upload_mb} MB) und liegt lokal unter `{md_path}`.",
        )


async def _safe_send(channel: Any, content: str, *, file: discord.File | None = None) -> None:
    if channel is None:
        return
    try:
        kwargs: dict[str, Any] = {"allowed_mentions": discord.AllowedMentions.none()}
        if file is not None:
            kwargs["file"] = file
        await channel.send(content, **kwargs)
    except Exception:
        LOGGER.exception("Failed to send message to channel %s", getattr(channel, "id", "?"))

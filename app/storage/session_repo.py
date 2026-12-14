from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.bot.voice_manager import ActiveSession
from app.storage.db import connect, init_db


@dataclass(slots=True)
class GuildConfig:
    guild_id: int
    transcript_channel_id: int | None = None
    watch_voice_channel_ids: list[int] = field(default_factory=list)
    auto_record_events: bool = True


class SessionRepository:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        init_db(db_path)

    def upsert_session(self, session: ActiveSession) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as connection:
            connection.execute(
                """
                INSERT INTO sessions (
                    guild_id, session_id, meeting_name, scheduled_event_id,
                    voice_channel_id, voice_channel_name,
                    text_channel_id, text_channel_name, started_by, started_by_name,
                    output_dir, status, error, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                ON CONFLICT(guild_id, session_id) DO UPDATE SET
                    meeting_name = excluded.meeting_name,
                    scheduled_event_id = excluded.scheduled_event_id,
                    voice_channel_id = excluded.voice_channel_id,
                    voice_channel_name = excluded.voice_channel_name,
                    text_channel_id = excluded.text_channel_id,
                    text_channel_name = excluded.text_channel_name,
                    started_by = excluded.started_by,
                    started_by_name = excluded.started_by_name,
                    output_dir = excluded.output_dir,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    session.guild_id,
                    session.session_id,
                    session.meeting_name,
                    session.scheduled_event_id,
                    session.voice_channel_id,
                    session.voice_channel_name,
                    session.text_channel_id,
                    session.text_channel_name,
                    session.started_by,
                    session.started_by_name,
                    str(session.output_dir),
                    session.status,
                    session.started_at.isoformat(),
                    now,
                ),
            )

    def update_status(self, guild_id: int, session_id: str, status: str) -> None:
        with connect(self.db_path) as connection:
            connection.execute(
                """
                UPDATE sessions
                SET status = ?, updated_at = ?
                WHERE guild_id = ? AND session_id = ?
                """,
                (status, datetime.now(timezone.utc).isoformat(), guild_id, session_id),
            )

    def mark_failed(self, guild_id: int, session_id: str, error: str) -> None:
        with connect(self.db_path) as connection:
            connection.execute(
                """
                UPDATE sessions
                SET status = 'failed', error = ?, updated_at = ?
                WHERE guild_id = ? AND session_id = ?
                """,
                (error, datetime.now(timezone.utc).isoformat(), guild_id, session_id),
            )

    def latest_for_guild(self, guild_id: int) -> dict[str, Any] | None:
        with connect(self.db_path) as connection:
            row = connection.execute(
                """
                SELECT *
                FROM sessions
                WHERE guild_id = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (guild_id,),
            ).fetchone()
        if row is None:
            return None
        return dict(row)

    def get_guild_config(self, guild_id: int) -> GuildConfig | None:
        with connect(self.db_path) as connection:
            row = connection.execute(
                "SELECT * FROM guild_config WHERE guild_id = ?",
                (guild_id,),
            ).fetchone()
        if row is None:
            return None
        try:
            watch_ids = [int(x) for x in json.loads(row["watch_voice_channel_ids"] or "[]")]
        except (ValueError, TypeError):
            watch_ids = []
        return GuildConfig(
            guild_id=int(row["guild_id"]),
            transcript_channel_id=int(row["transcript_channel_id"])
            if row["transcript_channel_id"] is not None
            else None,
            watch_voice_channel_ids=watch_ids,
            auto_record_events=bool(row["auto_record_events"]),
        )

    def upsert_guild_config(self, config: GuildConfig) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as connection:
            connection.execute(
                """
                INSERT INTO guild_config (
                    guild_id, transcript_channel_id, watch_voice_channel_ids,
                    auto_record_events, updated_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET
                    transcript_channel_id = excluded.transcript_channel_id,
                    watch_voice_channel_ids = excluded.watch_voice_channel_ids,
                    auto_record_events = excluded.auto_record_events,
                    updated_at = excluded.updated_at
                """,
                (
                    config.guild_id,
                    config.transcript_channel_id,
                    json.dumps(sorted(set(config.watch_voice_channel_ids))),
                    1 if config.auto_record_events else 0,
                    now,
                ),
            )

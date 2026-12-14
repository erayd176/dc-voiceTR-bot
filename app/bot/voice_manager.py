from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


@dataclass(slots=True)
class ActiveSession:
    guild_id: int
    voice_channel_id: int
    voice_channel_name: str
    text_channel_id: int
    text_channel_name: str
    started_by: int
    started_by_name: str
    session_id: str
    output_dir: Path
    meeting_name: str = "Meeting"
    scheduled_event_id: int | None = None
    status: str = "recording"
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    ended_at: datetime | None = None
    had_humans: bool = False
    discard_if_empty: bool = False
    participants: dict[int, str] = field(default_factory=dict)
    auto_stop_task: asyncio.Task[None] | None = None

    def cancel_auto_stop(self) -> None:
        if self.auto_stop_task is not None and not self.auto_stop_task.done():
            self.auto_stop_task.cancel()
        self.auto_stop_task = None

    def to_meta(self) -> dict[str, object]:
        return {
            "guild_id": self.guild_id,
            "meeting_name": self.meeting_name,
            "scheduled_event_id": self.scheduled_event_id,
            "voice_channel_id": self.voice_channel_id,
            "voice_channel_name": self.voice_channel_name,
            "text_channel_id": self.text_channel_id,
            "text_channel_name": self.text_channel_name,
            "started_by": self.started_by,
            "started_by_name": self.started_by_name,
            "session_id": self.session_id,
            "output_dir": str(self.output_dir),
            "status": self.status,
            "started_at": self.started_at.isoformat(),
            "ended_at": self.ended_at.isoformat() if self.ended_at else None,
            "participants": sorted(self.participants.values(), key=str.casefold),
        }


active_sessions: dict[int, ActiveSession] = {}


def add_session(session: ActiveSession) -> None:
    active_sessions[session.guild_id] = session


def get_session(guild_id: int) -> ActiveSession | None:
    return active_sessions.get(guild_id)


def remove_session(guild_id: int) -> ActiveSession | None:
    session = active_sessions.pop(guild_id, None)
    if session is not None:
        session.cancel_auto_stop()
    return session


def set_session_status(guild_id: int, status: str) -> None:
    session = active_sessions.get(guild_id)
    if session is not None:
        session.status = status

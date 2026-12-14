from __future__ import annotations

import asyncio
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord

from app.bot.voice_manager import ActiveSession, add_session, get_session, remove_session
from app.config import Settings
from app.recording.recorder import handle_finished_recording
from app.recording.sinks import TimelineAudioSink
from app.storage.session_repo import GuildConfig, SessionRepository

LOGGER = logging.getLogger(__name__)

VOICE_CONNECT_ATTEMPTS = 2
VOICE_CONNECT_TIMEOUT = 15.0
EVENT_EARLY_JOIN_MINUTES = 15
EVENT_LATE_JOIN_MINUTES = 90

RecordableChannel = discord.VoiceChannel | discord.StageChannel

_OPT_OUT_MARKERS = ("#norecord", "[norecord]", "#notranscribe", "[notranscribe]")
_OPT_IN_MARKERS = ("#transcribe", "[transcribe]", "transcriber", "#record", "[record]")


def new_session_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


def _is_recording(voice_client: Any) -> bool:
    return bool(getattr(voice_client, "is_recording", lambda: False)())


def _human_members(voice_channel: Any) -> list[Any]:
    return [member for member in getattr(voice_channel, "members", []) if not getattr(member, "bot", False)]


def _member_display_name(member: Any) -> str:
    return (
        getattr(member, "display_name", None)
        or getattr(member, "global_name", None)
        or getattr(member, "name", None)
        or str(getattr(member, "id", "unknown"))
    )


def _resolve_event_voice_channel(event: Any) -> RecordableChannel | None:
    location = getattr(event, "location", None)
    value = getattr(location, "value", None)
    if isinstance(value, (discord.VoiceChannel, discord.StageChannel)):
        return value
    guild = getattr(event, "guild", None)
    channel_id = getattr(value, "id", None)
    if guild is not None and channel_id is not None:
        channel = guild.get_channel(int(channel_id))
        if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            return channel
    return None


def is_event_eligible(
    event: Any,
    voice_channel_id: int,
    *,
    watch_voice_channel_ids: list[int],
    auto_record_events: bool,
) -> bool:
    """Decide whether a Discord Scheduled Event should be automatically recorded."""
    description = (getattr(event, "description", None) or "").lower()
    if any(marker in description for marker in _OPT_OUT_MARKERS):
        return False
    if any(marker in description for marker in _OPT_IN_MARKERS):
        return True
    if not auto_record_events:
        return False
    if watch_voice_channel_ids:
        return voice_channel_id in watch_voice_channel_ids
    return True


def parse_meeting_start_time(
    raw: str,
    *,
    timezone_name: str = "Europe/Berlin",
    now: datetime | None = None,
) -> datetime:
    """Parse a human-friendly German/ISO start time into a timezone-aware datetime.

    Supported formats:
    - "in 10m", "in 2h", "in 1h30m"
    - "20:00" (today, or tomorrow if already passed)
    - "heute 20:00", "morgen 18:30", "today 20:00", "tomorrow 18:30"
    - "15.12. 19:30", "15.12.2026 19:30"
    - "2026-12-15 19:30"
    """
    try:
        tz = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        tz = timezone.utc

    base = (now.astimezone(tz) if now is not None else datetime.now(tz))
    text = raw.strip()
    lowered = text.lower()

    rel_match = re.fullmatch(
        r"(?:in\s+)?(?:(\d+)\s*h)?\s*(?:(\d+)\s*m(?:in)?)?",
        lowered,
    )
    if rel_match and (rel_match.group(1) or rel_match.group(2)) and lowered.startswith("in"):
        hours = int(rel_match.group(1) or 0)
        minutes = int(rel_match.group(2) or 0)
        delta = timedelta(hours=hours, minutes=minutes)
        if delta.total_seconds() < 60:
            raise ValueError("Startzeit muss mindestens 1 Minute in der Zukunft liegen.")
        return base + delta

    day_word_match = re.fullmatch(r"(heute|today|morgen|tomorrow)\s+(\d{1,2}):(\d{2})", lowered)
    if day_word_match:
        day_word, hh, mm = day_word_match.groups()
        target = base.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        if day_word in {"morgen", "tomorrow"}:
            target += timedelta(days=1)
        if target <= base:
            raise ValueError("Die angegebene Startzeit liegt in der Vergangenheit.")
        return target

    time_only = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if time_only:
        hh, mm = int(time_only.group(1)), int(time_only.group(2))
        target = base.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target <= base:
            target += timedelta(days=1)
        return target

    de_date = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(?:(\d{4}))?\s+(\d{1,2}):(\d{2})", text)
    if de_date:
        day, month, year_s, hh, mm = de_date.groups()
        year = int(year_s) if year_s else base.year
        target = datetime(year, int(month), int(day), int(hh), int(mm), tzinfo=tz)
        if not year_s and target <= base:
            target = target.replace(year=year + 1)
        if target <= base:
            raise ValueError("Die angegebene Startzeit liegt in der Vergangenheit.")
        return target

    iso_match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})[T\s](\d{1,2}):(\d{2})", text)
    if iso_match:
        year, month, day, hh, mm = (int(g) for g in iso_match.groups())
        target = datetime(year, month, day, hh, mm, tzinfo=tz)
        if target <= base:
            raise ValueError("Die angegebene Startzeit liegt in der Vergangenheit.")
        return target

    raise ValueError(
        "Ungültiges Zeitformat. Beispiele: `20:00`, `morgen 19:30`, `in 15m`, `15.12. 18:00`, `2026-12-15 18:00`."
    )


async def cleanup_voice_client(voice_client: Any) -> None:
    if voice_client is None:
        return
    try:
        await voice_client.disconnect(force=True)
    except Exception:
        LOGGER.exception("Failed to disconnect stale voice client.")
        cleanup = getattr(voice_client, "cleanup", None)
        if cleanup is not None:
            try:
                cleanup()
            except Exception:
                LOGGER.exception("Failed to remove stale voice client from cache.")


async def connect_voice_channel(voice_channel: RecordableChannel) -> Any:
    last_error: Exception | None = None
    for attempt in range(1, VOICE_CONNECT_ATTEMPTS + 1):
        try:
            return await voice_channel.connect(
                timeout=VOICE_CONNECT_TIMEOUT,
                reconnect=False,
            )
        except Exception as exc:
            last_error = exc
            await cleanup_voice_client(voice_channel.guild.voice_client)
            if attempt < VOICE_CONNECT_ATTEMPTS:
                LOGGER.warning(
                    "Voice connection attempt %s/%s failed for guild %s; retrying.",
                    attempt,
                    VOICE_CONNECT_ATTEMPTS,
                    voice_channel.guild.id,
                    exc_info=True,
                )
                await asyncio.sleep(1)

    if last_error is not None:
        raise last_error
    raise RuntimeError("Voice connection failed without an exception.")


class SessionController:
    """Coordinates voice recording sessions, Scheduled Events, and auto-leave lifecycle."""

    def __init__(self, bot: discord.Bot, cfg: Settings) -> None:
        self.bot = bot
        self.cfg = cfg
        self.repo = SessionRepository(cfg.database_path)
        self._locks: dict[int, asyncio.Lock] = {}
        self._sinks: dict[int, TimelineAudioSink] = {}
        self._stop_reasons: dict[int, str] = {}
        self._completed_event_ids: set[int] = set()

    def lock_for(self, guild_id: int) -> asyncio.Lock:
        lock = self._locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[guild_id] = lock
        return lock

    def get_effective_guild_config(self, guild_id: int) -> GuildConfig:
        stored = self.repo.get_guild_config(guild_id)
        if stored is not None:
            return stored
        return GuildConfig(
            guild_id=guild_id,
            transcript_channel_id=self.cfg.transcript_channel_id,
            watch_voice_channel_ids=list(self.cfg.watch_voice_channel_ids),
            auto_record_events=self.cfg.auto_record_events,
        )

    def resolve_output_channel(
        self,
        guild: discord.Guild,
        *,
        fallback_channel: Any = None,
    ) -> Any:
        guild_cfg = self.get_effective_guild_config(guild.id)
        if guild_cfg.transcript_channel_id is not None:
            configured = guild.get_channel(guild_cfg.transcript_channel_id)
            if configured is not None:
                return configured
        return fallback_channel

    async def start_session(
        self,
        *,
        guild: discord.Guild,
        voice_channel: RecordableChannel,
        output_channel: Any,
        meeting_name: str,
        started_by: int,
        started_by_name: str,
        scheduled_event_id: int | None = None,
        announce: bool = True,
    ) -> ActiveSession:
        guild_id = guild.id
        lock = self.lock_for(guild_id)

        async with lock:
            if get_session(guild_id) is not None:
                raise RuntimeError("In diesem Server läuft bereits eine Aufnahme.")

            stale_voice_client = guild.voice_client
            if stale_voice_client is not None:
                if _is_recording(stale_voice_client):
                    raise RuntimeError("Ich nehme in diesem Server bereits auf.")
                await cleanup_voice_client(stale_voice_client)

            clean_name = meeting_name.strip() or voice_channel.name or "Meeting"
            session_id = new_session_id()
            output_dir = self.cfg.sessions_dir / str(guild_id) / session_id
            output_dir.mkdir(parents=True, exist_ok=True)

            humans = _human_members(voice_channel)
            participants = {m.id: _member_display_name(m) for m in humans}

            session = ActiveSession(
                guild_id=guild_id,
                voice_channel_id=voice_channel.id,
                voice_channel_name=voice_channel.name,
                text_channel_id=getattr(output_channel, "id", voice_channel.id),
                text_channel_name=getattr(output_channel, "name", voice_channel.name),
                started_by=started_by,
                started_by_name=started_by_name,
                session_id=session_id,
                output_dir=output_dir,
                meeting_name=clean_name,
                scheduled_event_id=scheduled_event_id,
                had_humans=bool(humans),
                participants=participants,
            )

            voice_client = None
            try:
                voice_client = await connect_voice_channel(voice_channel)
                sink = TimelineAudioSink(
                    output_dir,
                    silence_split_seconds=self.cfg.speaker_silence_split_seconds,
                    max_chunk_seconds=self.cfg.max_chunk_seconds,
                )
                add_session(session)
                self._sinks[guild_id] = sink
                self.repo.upsert_session(session)

                async def on_recording_done(finished_sink: TimelineAudioSink) -> None:
                    self._sinks.pop(guild_id, None)
                    reason = self._stop_reasons.pop(guild_id, None)
                    if session.scheduled_event_id is not None:
                        self._completed_event_ids.add(session.scheduled_event_id)
                    await handle_finished_recording(
                        finished_sink,
                        output_channel,
                        session,
                        self.cfg,
                        bot=self.bot,
                        stop_reason=reason,
                    )

                voice_client.start_recording(sink, on_recording_done)
            except Exception:
                self._sinks.pop(guild_id, None)
                remove_session(guild_id)
                await cleanup_voice_client(voice_client or guild.voice_client)
                raise

            # If a Scheduled Event started before anyone joined, set a no-show timeout.
            if not session.had_humans and self.cfg.no_show_timeout_seconds > 0:
                self._schedule_auto_stop(
                    session,
                    delay_seconds=self.cfg.no_show_timeout_seconds,
                    reason="Niemand ist dem Meeting beigetreten.",
                    discard_if_empty=True,
                )

            if announce and output_channel is not None:
                try:
                    await output_channel.send(
                        f"**{session.meeting_name}** — {self.cfg.recording_notice}\n"
                        f"Kanal: {voice_channel.mention} · Stoppt automatisch, sobald alle den Kanal verlassen.",
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                except Exception:
                    LOGGER.exception("Failed to post recording notice for guild %s", guild_id)

            LOGGER.info(
                "Started recording session %s ('%s') in guild=%s channel=%s dave=%s",
                session.session_id,
                session.meeting_name,
                guild_id,
                voice_channel.id,
                getattr(voice_client, "is_dave_connection", lambda: False)(),
            )
            return session

    async def stop_session(
        self,
        guild_id: int,
        *,
        reason: str | None = None,
        discard_if_empty: bool = False,
    ) -> ActiveSession | None:
        session = get_session(guild_id)
        if session is None:
            return None

        if session.status != "recording":
            return session

        session.cancel_auto_stop()
        session.discard_if_empty = discard_if_empty
        session.ended_at = datetime.now(timezone.utc)
        session.status = "stopping"
        if reason:
            self._stop_reasons[guild_id] = reason
        self.repo.update_status(session.guild_id, session.session_id, "stopping")

        guild = self.bot.get_guild(guild_id)
        voice_client = getattr(guild, "voice_client", None) if guild is not None else None

        if voice_client is not None and _is_recording(voice_client):
            try:
                voice_client.stop_recording()
                return session
            except Exception:
                LOGGER.exception("Failed to stop recording cleanly for guild %s", guild_id)

        # Fallback if the voice client disconnected before stop_recording() could run.
        sink = self._sinks.pop(guild_id, None)
        if sink is not None:
            output_channel = guild.get_channel(session.text_channel_id) if guild is not None else None
            asyncio.create_task(
                handle_finished_recording(
                    sink,
                    output_channel,
                    session,
                    self.cfg,
                    bot=self.bot,
                    stop_reason=reason or "Sprachverbindung wurde getrennt.",
                )
            )
        else:
            remove_session(guild_id)
            self.repo.mark_failed(
                session.guild_id,
                session.session_id,
                "Voice connection was lost before stop.",
            )
        return session

    def _schedule_auto_stop(
        self,
        session: ActiveSession,
        *,
        delay_seconds: int,
        reason: str,
        discard_if_empty: bool = False,
    ) -> None:
        session.cancel_auto_stop()

        async def _delayed_stop() -> None:
            try:
                await asyncio.sleep(delay_seconds)
                current = get_session(session.guild_id)
                if current is None or current.session_id != session.session_id:
                    return
                if current.status != "recording":
                    return

                guild = self.bot.get_guild(session.guild_id)
                voice_channel = (
                    guild.get_channel(session.voice_channel_id) if guild is not None else None
                )
                if voice_channel is not None and _human_members(voice_channel):
                    return

                LOGGER.info(
                    "Auto-stopping session %s after %ss empty channel (%s)",
                    session.session_id,
                    delay_seconds,
                    reason,
                )
                await self.stop_session(
                    session.guild_id,
                    reason=reason,
                    discard_if_empty=discard_if_empty,
                )
            except asyncio.CancelledError:
                return
            except Exception:
                LOGGER.exception("Auto-stop task failed for session %s", session.session_id)

        session.auto_stop_task = asyncio.create_task(_delayed_stop())

    async def handle_scheduled_event_update(
        self,
        before: discord.ScheduledEvent | None,
        after: discord.ScheduledEvent,
    ) -> None:
        guild = after.guild
        if guild is None:
            return

        before_status = getattr(before, "status", None)
        after_status = after.status

        # Event just started!
        if (
            after_status == discord.ScheduledEventStatus.active
            and before_status != discord.ScheduledEventStatus.active
        ):
            if get_session(guild.id) is not None:
                return
            if after.id in self._completed_event_ids:
                return

            voice_channel = _resolve_event_voice_channel(after)
            if voice_channel is None:
                return

            guild_cfg = self.get_effective_guild_config(guild.id)
            if not is_event_eligible(
                after,
                voice_channel.id,
                watch_voice_channel_ids=guild_cfg.watch_voice_channel_ids,
                auto_record_events=guild_cfg.auto_record_events,
            ):
                return

            output_channel = self.resolve_output_channel(guild, fallback_channel=voice_channel)
            creator_id = after.creator_id or (self.bot.user.id if self.bot.user else 0)
            creator_name = (
                _member_display_name(after.creator)
                if after.creator is not None
                else "Geplantes Meeting"
            )
            try:
                await self.start_session(
                    guild=guild,
                    voice_channel=voice_channel,
                    output_channel=output_channel,
                    meeting_name=after.name,
                    started_by=creator_id,
                    started_by_name=creator_name,
                    scheduled_event_id=after.id,
                    announce=True,
                )
            except Exception:
                LOGGER.exception(
                    "Could not auto-start recording for scheduled event %s ('%s')",
                    after.id,
                    after.name,
                )
            return

        # If a scheduled event was cancelled/completed before ANY human ever joined, leave cleanly.
        if after_status in {
            discord.ScheduledEventStatus.completed,
            discord.ScheduledEventStatus.canceled,
        }:
            session = get_session(guild.id)
            if (
                session is not None
                and session.scheduled_event_id == after.id
                and session.status == "recording"
                and not session.had_humans
            ):
                await self.stop_session(
                    guild.id,
                    reason="Geplantes Meeting wurde beendet, bevor jemand beigetreten ist.",
                    discard_if_empty=True,
                )

    async def handle_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        guild = member.guild
        if guild is None:
            return

        session = get_session(guild.id)

        # If the bot itself was disconnected unexpectedly while recording, preserve captured audio.
        if self.bot.user is not None and member.id == self.bot.user.id:
            if (
                session is not None
                and session.status == "recording"
                and before.channel is not None
                and after.channel is None
            ):
                LOGGER.warning(
                    "Bot was disconnected from voice during session %s; finalizing audio.",
                    session.session_id,
                )
                await self.stop_session(
                    guild.id,
                    reason="Bot wurde aus dem Sprachkanal getrennt.",
                )
            return

        if member.bot:
            return

        # Case 1: Active session in this guild — track participants and auto-leave when empty.
        if session is not None and session.status == "recording":
            if after.channel is not None and after.channel.id == session.voice_channel_id:
                session.had_humans = True
                session.participants[member.id] = _member_display_name(member)
                session.cancel_auto_stop()

            if (
                before.channel is not None
                and before.channel.id == session.voice_channel_id
                and (after.channel is None or after.channel.id != session.voice_channel_id)
            ):
                if not _human_members(before.channel):
                    grace = max(0, self.cfg.empty_channel_grace_seconds)
                    if grace == 0:
                        await self.stop_session(
                            guild.id,
                            reason="Alle Teilnehmer haben den Sprachkanal verlassen.",
                        )
                    else:
                        self._schedule_auto_stop(
                            session,
                            delay_seconds=grace,
                            reason="Alle Teilnehmer haben den Sprachkanal verlassen.",
                        )
            return

        # Case 2: No active session — if a human joins a channel with an active or imminent Scheduled Event, auto-join!
        if after.channel is not None and (before.channel is None or before.channel.id != after.channel.id):
            if not isinstance(after.channel, (discord.VoiceChannel, discord.StageChannel)):
                return
            await self._maybe_auto_start_for_joined_channel(guild, after.channel, member)

    async def _maybe_auto_start_for_joined_channel(
        self,
        guild: discord.Guild,
        voice_channel: RecordableChannel,
        joining_member: discord.Member,
    ) -> None:
        guild_cfg = self.get_effective_guild_config(guild.id)
        now = datetime.now(timezone.utc)
        early_delta = timedelta(minutes=EVENT_EARLY_JOIN_MINUTES)
        late_delta = timedelta(minutes=EVENT_LATE_JOIN_MINUTES)

        matching_event: discord.ScheduledEvent | None = None
        for event in getattr(guild, "scheduled_events", []):
            if event.id in self._completed_event_ids:
                continue
            event_channel = _resolve_event_voice_channel(event)
            if event_channel is None or event_channel.id != voice_channel.id:
                continue
            if not is_event_eligible(
                event,
                voice_channel.id,
                watch_voice_channel_ids=guild_cfg.watch_voice_channel_ids,
                auto_record_events=guild_cfg.auto_record_events,
            ):
                continue

            if event.status == discord.ScheduledEventStatus.active:
                matching_event = event
                break
            if event.status == discord.ScheduledEventStatus.scheduled and event.start_time is not None:
                start_utc = (
                    event.start_time.astimezone(timezone.utc)
                    if event.start_time.tzinfo is not None
                    else event.start_time.replace(tzinfo=timezone.utc)
                )
                if (start_utc - early_delta) <= now <= (start_utc + late_delta):
                    matching_event = event
                    break

        if matching_event is None:
            return

        output_channel = self.resolve_output_channel(guild, fallback_channel=voice_channel)
        try:
            await self.start_session(
                guild=guild,
                voice_channel=voice_channel,
                output_channel=output_channel,
                meeting_name=matching_event.name,
                started_by=joining_member.id,
                started_by_name=_member_display_name(joining_member),
                scheduled_event_id=matching_event.id,
                announce=True,
            )
        except Exception:
            LOGGER.exception(
                "Could not auto-start recording for joined channel %s (event %s)",
                voice_channel.id,
                matching_event.id,
            )

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from app.bot import session_controller
from app.bot.session_controller import (
    SessionController,
    cleanup_voice_client,
    connect_voice_channel,
    is_event_eligible,
    parse_meeting_start_time,
)
from app.bot.voice_manager import ActiveSession, add_session, get_session, remove_session
from app.config import Settings
from app.storage.session_repo import GuildConfig, SessionRepository


class SessionControllerTests(unittest.IsolatedAsyncioTestCase):
    def test_event_eligibility_rules(self) -> None:
        plain_event = SimpleNamespace(description="Wöchentliches Sync")
        opt_out_event = SimpleNamespace(description="Privat #norecord")
        opt_in_event = SimpleNamespace(description="Mit Transcriber bitte")

        # No watch list -> all events allowed unless #norecord
        self.assertTrue(
            is_event_eligible(plain_event, 100, watch_voice_channel_ids=[], auto_record_events=True)
        )
        self.assertFalse(
            is_event_eligible(opt_out_event, 100, watch_voice_channel_ids=[], auto_record_events=True)
        )
        # Watched channel filter -> only watched channel unless explicitly opted in
        self.assertTrue(
            is_event_eligible(plain_event, 100, watch_voice_channel_ids=[100], auto_record_events=True)
        )
        self.assertFalse(
            is_event_eligible(plain_event, 200, watch_voice_channel_ids=[100], auto_record_events=True)
        )
        self.assertTrue(
            is_event_eligible(opt_in_event, 200, watch_voice_channel_ids=[100], auto_record_events=True)
        )
        # Auto-record disabled -> only explicit opt-in
        self.assertFalse(
            is_event_eligible(plain_event, 100, watch_voice_channel_ids=[100], auto_record_events=False)
        )
        self.assertTrue(
            is_event_eligible(opt_in_event, 100, watch_voice_channel_ids=[100], auto_record_events=False)
        )

    def test_parse_meeting_start_time_formats(self) -> None:
        now = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)  # 16:00 CET

        dt_rel = parse_meeting_start_time("in 30m", timezone_name="Europe/Berlin", now=now)
        self.assertEqual(dt_rel, now + timedelta(minutes=30))

        dt_today = parse_meeting_start_time("20:00", timezone_name="Europe/Berlin", now=now)
        self.assertEqual(dt_today.hour, 20)
        self.assertEqual(dt_today.day, 14)

        dt_passed = parse_meeting_start_time("14:00", timezone_name="Europe/Berlin", now=now)
        self.assertEqual(dt_passed.day, 15)

        dt_morgen = parse_meeting_start_time("morgen 19:30", timezone_name="Europe/Berlin", now=now)
        self.assertEqual((dt_morgen.day, dt_morgen.hour, dt_morgen.minute), (15, 19, 30))

        dt_de = parse_meeting_start_time("20.12. 18:15", timezone_name="Europe/Berlin", now=now)
        self.assertEqual((dt_de.year, dt_de.month, dt_de.day, dt_de.hour, dt_de.minute), (2026, 12, 20, 18, 15))

        dt_iso = parse_meeting_start_time("2026-12-21 10:00", timezone_name="Europe/Berlin", now=now)
        self.assertEqual((dt_iso.year, dt_iso.month, dt_iso.day, dt_iso.hour), (2026, 12, 21, 10))

        with self.assertRaises(ValueError):
            parse_meeting_start_time("irgendwann", timezone_name="Europe/Berlin", now=now)

    def test_guild_config_persistence_in_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = SessionRepository(Path(tmp) / "sessions.sqlite3")
            self.assertIsNone(repo.get_guild_config(42))

            repo.upsert_guild_config(
                GuildConfig(
                    guild_id=42,
                    transcript_channel_id=999,
                    watch_voice_channel_ids=[111, 222],
                    auto_record_events=True,
                )
            )
            loaded = repo.get_guild_config(42)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded.transcript_channel_id, 999)
            self.assertEqual(loaded.watch_voice_channel_ids, [111, 222])
            self.assertTrue(loaded.auto_record_events)

    async def test_failed_connect_cleans_cached_voice_client_before_retry(self) -> None:
        stale_client = Mock()
        stale_client.disconnect = AsyncMock()
        connected_client = Mock()
        guild = Mock(id=123, voice_client=stale_client)

        voice_channel = Mock()
        voice_channel.guild = guild
        voice_channel.connect = AsyncMock(side_effect=[RuntimeError("4006"), connected_client])

        with patch.object(session_controller, "VOICE_CONNECT_ATTEMPTS", 2), patch.object(
            session_controller.asyncio, "sleep", AsyncMock()
        ), patch.object(session_controller.LOGGER, "warning"):
            result = await connect_voice_channel(voice_channel)

        self.assertIs(result, connected_client)
        stale_client.disconnect.assert_awaited_once_with(force=True)
        self.assertEqual(voice_channel.connect.await_count, 2)

    async def test_cleanup_falls_back_when_disconnect_fails(self) -> None:
        voice_client = Mock()
        voice_client.disconnect = AsyncMock(side_effect=RuntimeError("disconnect failed"))
        voice_client.cleanup = Mock()

        with patch.object(session_controller.LOGGER, "exception"):
            await cleanup_voice_client(voice_client)

        voice_client.cleanup.assert_called_once_with()

    async def test_auto_stops_when_last_human_leaves_and_cancels_on_rejoin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Settings(
                data_dir=Path(tmp),
                sessions_dir=Path(tmp) / "sessions",
                models_dir=Path(tmp) / "models",
                database_path=Path(tmp) / "sessions.sqlite3",
                empty_channel_grace_seconds=0,
            )
            voice_channel = Mock()
            voice_channel.id = 500
            voice_channel.members = []  # empty after leave

            guild = Mock(id=777)
            guild.get_channel.return_value = voice_channel

            bot = Mock(user=SimpleNamespace(id=1))
            bot.get_guild.return_value = guild

            controller = SessionController(bot, cfg)
            session = ActiveSession(
                guild_id=777,
                voice_channel_id=500,
                voice_channel_name="Brainstorming",
                text_channel_id=600,
                text_channel_name="transcripts",
                started_by=10,
                started_by_name="Alex",
                session_id="test-session",
                output_dir=Path(tmp) / "out",
                meeting_name="Brainstorming",
                had_humans=True,
            )
            add_session(session)
            try:
                with patch.object(controller, "stop_session", AsyncMock()) as stop_mock:
                    member = SimpleNamespace(id=10, bot=False, display_name="Alex", guild=guild)
                    before = SimpleNamespace(channel=voice_channel)
                    after = SimpleNamespace(channel=None)
                    await controller.handle_voice_state_update(member, before, after)
                    stop_mock.assert_awaited_once()
            finally:
                remove_session(777)

    async def test_scheduled_event_start_triggers_recording_with_event_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Settings(
                data_dir=Path(tmp),
                sessions_dir=Path(tmp) / "sessions",
                models_dir=Path(tmp) / "models",
                database_path=Path(tmp) / "sessions.sqlite3",
                auto_record_events=True,
            )
            voice_channel = Mock(spec=discord.VoiceChannel)
            voice_channel.id = 555
            voice_channel.name = "Brainstorming"

            guild = Mock(id=888)
            guild.get_channel.return_value = voice_channel

            bot = Mock(user=SimpleNamespace(id=1))
            controller = SessionController(bot, cfg)

            before = SimpleNamespace(status=discord.ScheduledEventStatus.scheduled)
            after = SimpleNamespace(
                id=9001,
                guild=guild,
                name="Sprint Planung",
                description="",
                status=discord.ScheduledEventStatus.active,
                location=SimpleNamespace(value=voice_channel),
                creator_id=42,
                creator=SimpleNamespace(display_name="Alex"),
            )

            with patch.object(controller, "start_session", AsyncMock()) as start_mock:
                await controller.handle_scheduled_event_update(before, after)
                start_mock.assert_awaited_once()
                kwargs = start_mock.call_args.kwargs
                self.assertEqual(kwargs["meeting_name"], "Sprint Planung")
                self.assertEqual(kwargs["scheduled_event_id"], 9001)
                self.assertIs(kwargs["voice_channel"], voice_channel)
                self.assertIsNone(get_session(888))

    def test_slash_command_options_are_evaluated_not_stringified(self) -> None:
        from app.bot.commands import register_commands

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Settings(
                data_dir=Path(tmp),
                sessions_dir=Path(tmp) / "sessions",
                models_dir=Path(tmp) / "models",
                database_path=Path(tmp) / "sessions.sqlite3",
            )
            bot = discord.Bot()
            controller = SessionController(bot, cfg)
            register_commands(bot, controller)

            by_name = {cmd.name: cmd for cmd in bot.pending_application_commands}
            self.assertEqual(set(by_name), {"setup", "meeting", "record", "stop", "status"})
            for cmd in by_name.values():
                for opt in cmd.options:
                    self.assertNotIsInstance(
                        opt._raw_type,
                        str,
                        f"Option {cmd.name}.{opt.name} was stringified instead of evaluated",
                    )


if __name__ == "__main__":
    unittest.main()

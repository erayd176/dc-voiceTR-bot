from __future__ import annotations

import logging

import discord

from app.bot.commands import register_commands
from app.bot.session_controller import SessionController
from app.config import settings
from app.recording.audio_utils import cleanup_expired_raw_audio
from app.storage.db import init_db


def create_bot() -> discord.Bot:
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings.ensure_dirs()
    init_db(settings.database_path)

    intents = discord.Intents.default()
    intents.voice_states = True
    intents.scheduled_events = True

    kwargs: dict[str, object] = {"intents": intents}
    if settings.command_guild_ids:
        kwargs["debug_guilds"] = settings.command_guild_ids

    bot = discord.Bot(**kwargs)
    controller = SessionController(bot, settings)
    register_commands(bot, controller)

    @bot.event
    async def on_ready() -> None:
        deleted = cleanup_expired_raw_audio(
            settings.sessions_dir,
            settings.delete_raw_audio_after_days,
        )
        logging.getLogger(__name__).info(
            "Logged in as %s (model=%s, lang=%s). Removed %s expired raw audio files.",
            bot.user,
            settings.whisper_model,
            settings.whisper_language or "auto",
            deleted,
        )

    @bot.event
    async def on_scheduled_event_update(
        before: discord.ScheduledEvent | None,
        after: discord.ScheduledEvent,
    ) -> None:
        await controller.handle_scheduled_event_update(before, after)

    @bot.event
    async def on_voice_state_update(
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        await controller.handle_voice_state_update(member, before, after)

    return bot


def main() -> None:
    bot = create_bot()
    bot.run(settings.require_token())


if __name__ == "__main__":
    main()

import logging
from datetime import datetime, timezone

import discord

from app.bot.permissions import require_recording_permission
from app.bot.session_controller import (
    RecordableChannel,
    SessionController,
    parse_meeting_start_time,
)
from app.bot.voice_manager import get_session
from app.storage.session_repo import GuildConfig
from app.transcription.transcript_builder import format_duration

LOGGER = logging.getLogger(__name__)


def _resolve_voice_channel(
    ctx: discord.ApplicationContext,
    requested_channel: RecordableChannel | None = None,
) -> RecordableChannel | None:
    if requested_channel is not None:
        return requested_channel

    voice_state = getattr(ctx.author, "voice", None)
    voice_channel = getattr(voice_state, "channel", None)
    if voice_channel is not None:
        return voice_channel

    guild = ctx.guild
    if guild is None:
        return None

    member = guild.get_member(ctx.author.id)
    member_voice_state = getattr(member, "voice", None)
    member_voice_channel = getattr(member_voice_state, "channel", None)
    if member_voice_channel is not None:
        return member_voice_channel

    for channel in guild.voice_channels:
        if any(m.id == ctx.author.id for m in channel.members):
            return channel

    for channel in guild.stage_channels:
        if any(m.id == ctx.author.id for m in channel.members):
            return channel

    return None


def register_commands(bot: discord.Bot, controller: SessionController) -> None:
    @bot.slash_command(
        name="setup",
        description="Meeting-Sprachkanal und Transkript-Textkanal konfigurieren",
    )
    async def setup(
        ctx: discord.ApplicationContext,
        voice_channel: discord.Option(
            discord.SlashCommandOptionType.channel,
            "Sprachkanal, in dem geplante Meetings automatisch aufgezeichnet werden",
            channel_types=[discord.ChannelType.voice, discord.ChannelType.stage_voice],
            default=None,
        ),
        transcript_channel: discord.Option(
            discord.SlashCommandOptionType.channel,
            "Textkanal, in dem die fertige .md-Transkriptdatei gepostet wird",
            channel_types=[discord.ChannelType.text],
            default=None,
        ),
        auto_record_events: discord.Option(
            bool,
            "Geplante Discord-Events automatisch aufnehmen",
            default=None,
        ),
        clear_voice_filter: discord.Option(
            bool,
            "Sprachkanal-Filter zurücksetzen (dann gelten alle Sprachkanäle)",
            default=False,
        ),
    ) -> None:
        if not await require_recording_permission(ctx):
            return
        if ctx.guild is None:
            await ctx.respond("Setup funktioniert nur auf einem Server.", ephemeral=True)
            return

        current = controller.get_effective_guild_config(ctx.guild.id)
        updated = GuildConfig(
            guild_id=ctx.guild.id,
            transcript_channel_id=current.transcript_channel_id,
            watch_voice_channel_ids=list(current.watch_voice_channel_ids),
            auto_record_events=current.auto_record_events,
        )

        changed = False
        if clear_voice_filter:
            updated.watch_voice_channel_ids = []
            changed = True
        elif voice_channel is not None:
            updated.watch_voice_channel_ids = [voice_channel.id]
            changed = True

        if transcript_channel is not None:
            updated.transcript_channel_id = transcript_channel.id
            changed = True

        if auto_record_events is not None:
            updated.auto_record_events = auto_record_events
            changed = True

        if changed:
            controller.repo.upsert_guild_config(updated)

        vc_text = (
            ", ".join(f"<#{cid}>" for cid in updated.watch_voice_channel_ids)
            if updated.watch_voice_channel_ids
            else "Alle Sprachkanäle"
        )
        tc_text = (
            f"<#{updated.transcript_channel_id}>"
            if updated.transcript_channel_id is not None
            else "Chat des jeweiligen Sprachkanals"
        )
        header = "Konfiguration gespeichert:" if changed else "Aktuelle Konfiguration:"
        await ctx.respond(
            f"**{header}**\n"
            f"- **Meeting-Sprachkanal:** {vc_text}\n"
            f"- **Transkript-Kanal:** {tc_text}\n"
            f"- **Geplante Events automatisch aufnehmen:** `{'An' if updated.auto_record_events else 'Aus'}`\n"
            f"- **Modell:** `{controller.cfg.whisper_model}` (`{controller.cfg.whisper_language or 'auto'}`)\n\n"
            f"_Tipp: Erstelle einfach ein Discord-Event in diesem Sprachkanal (oder nutze `/meeting`). "
            f"Schreibe `#norecord` in die Event-Beschreibung zum Überspringen oder `#transcribe` für andere Kanäle._",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @bot.slash_command(
        name="meeting",
        description="Geplantes Meeting als Discord-Event erstellen und mit dem Transcriber verknüpfen",
    )
    async def meeting(
        ctx: discord.ApplicationContext,
        name: discord.Option(str, "Name des Meetings (erscheint im Dateinamen & Transkript)"),
        start_time: discord.Option(
            str,
            "Startzeit z.B. '20:00', 'morgen 19:30', 'in 15m', '15.12. 18:00'",
        ),
        channel: discord.Option(
            discord.SlashCommandOptionType.channel,
            "Sprachkanal (Standard: konfigurierter Meeting-Kanal oder dein aktueller Kanal)",
            channel_types=[discord.ChannelType.voice, discord.ChannelType.stage_voice],
            default=None,
        ),
        description: discord.Option(str, "Optionale Beschreibung / Agenda", default=""),
    ) -> None:
        if not await require_recording_permission(ctx):
            return
        if ctx.guild is None:
            await ctx.respond("Meetings können nur auf einem Server geplant werden.", ephemeral=True)
            return

        target_channel = channel
        if target_channel is None:
            guild_cfg = controller.get_effective_guild_config(ctx.guild.id)
            if guild_cfg.watch_voice_channel_ids:
                candidate = ctx.guild.get_channel(guild_cfg.watch_voice_channel_ids[0])
                if isinstance(candidate, (discord.VoiceChannel, discord.StageChannel)):
                    target_channel = candidate
        if target_channel is None:
            target_channel = _resolve_voice_channel(ctx, None)
        if target_channel is None:
            await ctx.respond(
                "Bitte gib einen Sprachkanal über `channel` an oder hinterlege zuerst einen Standard-Kanal mit `/setup`.",
                ephemeral=True,
            )
            return

        try:
            start_dt = parse_meeting_start_time(
                start_time,
                timezone_name=controller.cfg.timezone,
            )
        except ValueError as exc:
            await ctx.respond(str(exc), ephemeral=True)
            return

        await ctx.defer()

        event_description = description.strip()
        if "#transcribe" not in event_description.lower() and "transcriber" not in event_description.lower():
            event_description = (
                f"{event_description}\n\n#transcribe" if event_description else "#transcribe"
            )

        try:
            event = await ctx.guild.create_scheduled_event(
                name=name.strip(),
                description=event_description,
                start_time=start_dt,
                location=target_channel,
            )
        except discord.Forbidden:
            await ctx.respond(
                "Mir fehlt die Berechtigung **Events verwalten** (`Manage Events`) auf diesem Server.",
                ephemeral=True,
            )
            return
        except Exception:
            LOGGER.exception("Failed to create scheduled event in guild %s", ctx.guild.id)
            await ctx.respond("Konnte das Discord-Event nicht erstellen.", ephemeral=True)
            return

        unix_ts = int(start_dt.timestamp())
        await ctx.respond(
            f"Meeting **{event.name}** geplant für <t:{unix_ts}:F> (<t:{unix_ts}:R>) in {target_channel.mention}.\n"
            f"Sobald das Event startet (oder ihr dem Kanal beitretet), nimmt der Transcriber automatisch auf und postet danach die `.md`-Datei.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @bot.slash_command(name="record", description="Meeting-Aufnahme manuell starten")
    async def record(
        ctx: discord.ApplicationContext,
        name: discord.Option(
            str,
            "Meeting-Name für Dateiname und Überschrift",
            default=None,
        ),
        channel: discord.Option(
            discord.SlashCommandOptionType.channel,
            "Sprachkanal (Standard: dein aktueller Sprachkanal)",
            channel_types=[discord.ChannelType.voice, discord.ChannelType.stage_voice],
            default=None,
        ),
    ) -> None:
        if not await require_recording_permission(ctx):
            return
        if ctx.guild is None:
            await ctx.respond("Aufnahmen funktionieren nur auf einem Server.", ephemeral=True)
            return

        voice_channel = _resolve_voice_channel(ctx, channel)
        if voice_channel is None:
            await ctx.respond(
                "Ich konnte deinen Sprachkanal nicht erkennen. Tritt einem Kanal bei oder gib `channel` an.",
                ephemeral=True,
            )
            return

        if controller.lock_for(ctx.guild.id).locked():
            await ctx.respond("In diesem Server startet bereits eine Aufnahme.", ephemeral=True)
            return

        await ctx.defer()

        meeting_name = (name or "").strip() or voice_channel.name
        output_channel = controller.resolve_output_channel(ctx.guild, fallback_channel=ctx.channel)

        try:
            session = await controller.start_session(
                guild=ctx.guild,
                voice_channel=voice_channel,
                output_channel=output_channel,
                meeting_name=meeting_name,
                started_by=ctx.author.id,
                started_by_name=getattr(ctx.author, "display_name", str(ctx.author.id)),
                announce=False,
            )
        except RuntimeError as exc:
            await ctx.respond(str(exc), ephemeral=True)
            return
        except Exception:
            LOGGER.exception("Failed to start recording for guild %s", ctx.guild.id)
            await ctx.respond(
                "Aufnahme konnte nicht gestartet werden. Prüfe, ob ich dem Sprachkanal beitreten darf.",
                ephemeral=True,
            )
            return

        await ctx.respond(
            f"**{session.meeting_name}** — {controller.cfg.recording_notice}\n"
            f"Kanal: {voice_channel.mention} · Stoppt automatisch, sobald alle gehen, oder mit `/stop`.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @bot.slash_command(name="stop", description="Laufende Aufnahme sofort beenden und transkribieren")
    async def stop(ctx: discord.ApplicationContext) -> None:
        if not await require_recording_permission(ctx):
            return
        if ctx.guild is None:
            await ctx.respond("Aufnahmen können nur auf einem Server gestoppt werden.", ephemeral=True)
            return

        session = get_session(ctx.guild.id)
        if session is None:
            await ctx.respond("Aktuell läuft keine Aufnahme.", ephemeral=True)
            return

        if session.status != "recording":
            await ctx.respond(
                f"Aufnahme **{session.meeting_name}** ist bereits im Status `{session.status}`.",
                ephemeral=True,
            )
            return

        await controller.stop_session(ctx.guild.id, reason="Manuell über /stop beendet.")
        await ctx.respond(
            f"Aufnahme **{session.meeting_name}** beendet. Transkript wird jetzt erstellt...",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @bot.slash_command(name="status", description="Aktuellen Aufnahme-Status und Konfiguration anzeigen")
    async def status(ctx: discord.ApplicationContext) -> None:
        if ctx.guild is None:
            await ctx.respond("Status ist nur auf einem Server verfügbar.", ephemeral=True)
            return

        session = get_session(ctx.guild.id)
        if session is not None:
            elapsed_s = (datetime.now(timezone.utc) - session.started_at).total_seconds()
            participants = (
                ", ".join(sorted(session.participants.values(), key=str.casefold))
                if session.participants
                else "noch niemand"
            )
            await ctx.respond(
                f"**Aktive Aufnahme:** {session.meeting_name}\n"
                f"- **Status:** `{session.status}`\n"
                f"- **Kanal:** <#{session.voice_channel_id}>\n"
                f"- **Dauer:** {format_duration(elapsed_s)}\n"
                f"- **Teilnehmer:** {participants}",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        guild_cfg = controller.get_effective_guild_config(ctx.guild.id)
        latest = controller.repo.latest_for_guild(ctx.guild.id)
        vc_text = (
            ", ".join(f"<#{cid}>" for cid in guild_cfg.watch_voice_channel_ids)
            if guild_cfg.watch_voice_channel_ids
            else "Alle Sprachkanäle"
        )
        tc_text = (
            f"<#{guild_cfg.transcript_channel_id}>"
            if guild_cfg.transcript_channel_id is not None
            else "Chat des jeweiligen Sprachkanals"
        )
        lines = [
            "**Keine aktive Aufnahme.**",
            f"- **Meeting-Kanal:** {vc_text}",
            f"- **Transkript-Kanal:** {tc_text}",
            f"- **Modell:** `{controller.cfg.whisper_model}` (`{controller.cfg.whisper_language or 'auto'}`)",
        ]
        if latest is not None:
            lines.append(
                f"- **Letztes Meeting:** {latest.get('meeting_name') or latest['session_id']} (`{latest['status']}`)"
            )

        await ctx.respond(
            "\n".join(lines),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

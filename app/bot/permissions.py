from __future__ import annotations

import discord

from app.config import settings


def user_can_manage_recordings(ctx: discord.ApplicationContext) -> bool:
    if not settings.enforce_permissions:
        return True

    guild = ctx.guild
    author = ctx.author
    if getattr(author, "id", None) in set(settings.manager_user_ids):
        return True

    if guild is not None and getattr(guild, "owner_id", None) == getattr(author, "id", None):
        return True

    permissions = getattr(author, "guild_permissions", None)
    if permissions is not None and (
        permissions.administrator or permissions.manage_guild or permissions.manage_channels
    ):
        return True

    roles = getattr(author, "roles", [])
    allowed_role_ids = set(settings.manager_role_ids)
    allowed_role_names = {name.lower() for name in settings.manager_role_names}
    for role in roles:
        if getattr(role, "id", None) in allowed_role_ids:
            return True
        if getattr(role, "name", "").lower() in allowed_role_names:
            return True

    return False


async def require_recording_permission(ctx: discord.ApplicationContext) -> bool:
    if user_can_manage_recordings(ctx):
        return True
    await ctx.respond(
        "You do not have permission to control recordings.",
        ephemeral=True,
    )
    return False

"""
utils/guilds.py  —  Questions several cogs ask about servers and members.
"""

from __future__ import annotations

import logging

import discord

from config import ADMIN_ROLE_IDS

log = logging.getLogger("bot.guilds")


def is_admin(member: discord.abc.User) -> bool:
    """Has one of ADMIN_ROLE_IDS, or Discord's own Administrator permission."""
    if not isinstance(member, discord.Member):
        return False
    return member.guild_permissions.administrator or any(
        role.id in ADMIN_ROLE_IDS for role in member.roles
    )


def can_post(channel: discord.abc.GuildChannel) -> bool:
    perms = channel.permissions_for(channel.guild.me)
    # Embed Links matters as much as Send Messages: without it an embed
    # posts as an empty message.
    return perms.view_channel and perms.send_messages and perms.embed_links


def resolve_destinations(
    bot: discord.Client, channel_id: int
) -> list[discord.abc.Messageable]:
    """Where a scheduled post goes.

    With a channel ID, that channel and nothing else. With 0, each guild's
    default (system) channel, falling back to the first text channel the bot
    can actually post in.
    """
    if channel_id:
        channel = bot.get_channel(channel_id)
        if channel is None:
            log.error("Channel %s not found — check its ID in the settings", channel_id)
            return []
        if not can_post(channel):
            log.error("Can't post in #%s: needs Send Messages and Embed Links", channel)
            return []
        return [channel]

    destinations: list[discord.abc.Messageable] = []
    for guild in bot.guilds:
        channel = guild.system_channel
        if channel is None or not can_post(channel):
            channel = next((c for c in guild.text_channels if can_post(c)), None)
        if channel is None:
            log.warning("No postable channel found in guild %s", guild.name)
            continue
        destinations.append(channel)
    return destinations

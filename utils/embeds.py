"""
utils/embeds.py  —  Reusable Discord Embed factory helpers.
"""

from __future__ import annotations

from typing import Optional

import discord

from config import Colors


def _base(
    *,
    title: str,
    description: str = "",
    color: int,
    footer: str = "",
    thumbnail: str = "",
    image: str = "",
    timestamp: bool = True,
) -> discord.Embed:
    embed = discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow() if timestamp else None,
    )
    if footer:
        embed.set_footer(text=footer)
    if thumbnail:
        embed.set_thumbnail(url=thumbnail)
    if image:
        embed.set_image(url=image)
    return embed


# ── Generic helpers ────────────────────────────────────────────────────────────

def success(title: str, description: str = "", **kwargs) -> discord.Embed:
    return _base(title=f"✅  {title}", description=description, color=Colors.SUCCESS, **kwargs)


def error(title: str, description: str = "", **kwargs) -> discord.Embed:
    return _base(title=f"❌  {title}", description=description, color=Colors.ERROR, **kwargs)


def warning(title: str, description: str = "", **kwargs) -> discord.Embed:
    return _base(title=f"⚠️  {title}", description=description, color=Colors.WARNING, **kwargs)


def info(title: str, description: str = "", **kwargs) -> discord.Embed:
    return _base(title=f"ℹ️  {title}", description=description, color=Colors.INFO, **kwargs)


# ── Minecraft event embeds ─────────────────────────────────────────────────────

def mc_player_join(player: str, online: int, max_players: int) -> discord.Embed:
    embed = _base(
        title="📥  Player Joined",
        description=f"**{player}** joined the Minecraft server!",
        color=Colors.JOIN,
        footer=f"Players online: {online}/{max_players}",
    )
    embed.set_thumbnail(url=f"https://mc-heads.net/avatar/{player}/64")
    return embed


def mc_player_leave(player: str, online: int, max_players: int) -> discord.Embed:
    embed = _base(
        title="📤  Player Left",
        description=f"**{player}** left the Minecraft server.",
        color=Colors.LEAVE,
        footer=f"Players online: {online}/{max_players}",
    )
    embed.set_thumbnail(url=f"https://mc-heads.net/avatar/{player}/64")
    return embed


def mc_achievement(player: str, achievement: str) -> discord.Embed:
    embed = _base(
        title="🏆  Achievement Unlocked!",
        description=f"**{player}** earned the advancement **{achievement}**!",
        color=Colors.ACHIEVEMENT,
    )
    embed.set_thumbnail(url=f"https://mc-heads.net/avatar/{player}/64")
    return embed


def mc_server_status(
    *,
    ip: str,
    port: int,
    online: bool,
    player_count: int,
    max_players: int,
    player_names: list[str],
    version: str,
    motd: str,
    tps: Optional[float] = None,
    latency: Optional[float] = None,
) -> discord.Embed:
    status_icon = "🟢" if online else "🔴"
    embed = _base(
        title=f"{status_icon}  Minecraft Server Status",
        description=f"`{ip}:{port}`",
        color=Colors.MINECRAFT if online else Colors.ERROR,
        footer="Last checked",
    )
    embed.add_field(name="Status",   value="Online" if online else "Offline", inline=True)
    embed.add_field(name="Version",  value=version or "Unknown",              inline=True)
    embed.add_field(name="Players",  value=f"{player_count}/{max_players}",   inline=True)

    if tps is not None:
        tps_icon = "🟢" if tps >= 18 else "🟡" if tps >= 12 else "🔴"
        embed.add_field(name="TPS", value=f"{tps_icon} {tps:.1f}", inline=True)

    if latency is not None:
        embed.add_field(name="Latency", value=f"{latency:.0f} ms", inline=True)

    if motd:
        embed.add_field(name="MOTD", value=motd[:200], inline=False)

    if player_names:
        names = ", ".join(f"`{n}`" for n in player_names[:20])
        if len(player_names) > 20:
            names += f" … +{len(player_names) - 20} more"
        embed.add_field(name="Online Players", value=names, inline=False)

    return embed


# ── Music embeds ──────────────────────────────────────────────────────────────

def music_now_playing(
    title: str,
    url: str,
    duration: str,
    requester: discord.Member,
    thumbnail: str = "",
) -> discord.Embed:
    embed = _base(
        title="🎵  Now Playing",
        color=Colors.MUSIC,
        thumbnail=thumbnail,
    )
    embed.add_field(name="Track",     value=f"[{title}]({url})",     inline=False)
    embed.add_field(name="Duration",  value=duration,                inline=True)
    embed.add_field(name="Requested", value=requester.mention,       inline=True)
    return embed


def music_queued(
    title: str,
    url: str,
    position: int,
    requester: discord.Member,
) -> discord.Embed:
    embed = _base(
        title="📋  Added to Queue",
        color=Colors.MUSIC,
    )
    embed.add_field(name="Track",    value=f"[{title}]({url})",  inline=False)
    embed.add_field(name="Position", value=f"#{position}",       inline=True)
    embed.add_field(name="By",       value=requester.mention,    inline=True)
    return embed


# ── Discord server status embed ───────────────────────────────────────────────

def discord_server_status(guild: discord.Guild) -> discord.Embed:
    bots    = sum(1 for m in guild.members if m.bot)
    humans  = guild.member_count - bots
    online  = sum(
        1 for m in guild.members
        if m.status != discord.Status.offline and not m.bot
    )
    embed = _base(
        title=f"📊  {guild.name} — Server Health",
        color=Colors.STATUS,
        thumbnail=guild.icon.url if guild.icon else "",
    )
    embed.add_field(name="Members",       value=f"{humans} humans / {bots} bots", inline=True)
    embed.add_field(name="Online Now",    value=str(online),                       inline=True)
    embed.add_field(name="Channels",      value=str(len(guild.channels)),          inline=True)
    embed.add_field(name="Roles",         value=str(len(guild.roles)),             inline=True)
    embed.add_field(name="Boost Level",   value=f"Level {guild.premium_tier}",     inline=True)
    embed.add_field(name="Boosts",        value=str(guild.premium_subscription_count), inline=True)
    embed.add_field(
        name="Created",
        value=f"<t:{int(guild.created_at.timestamp())}:R>",
        inline=False,
    )
    return embed


# ── Bridge embed ─────────────────────────────────────────────────────────────

def bridge_to_mc(author: discord.Member, content: str) -> discord.Embed:
    return _base(
        title="💬  Discord → Minecraft",
        description=f"**{author.display_name}**: {content}",
        color=Colors.BRIDGE,
        footer="Bridge message",
    )


def bridge_from_mc(player: str, content: str) -> discord.Embed:
    embed = _base(
        title="⛏️  Minecraft → Discord",
        description=f"**{player}**: {content}",
        color=Colors.BRIDGE,
        footer="Bridge message",
    )
    embed.set_thumbnail(url=f"https://mc-heads.net/avatar/{player}/32")
    return embed


# ── Quotes ───────────────────────────────────────────────────────────────────

def quote_card(
    number: int, content: str, author: str, jump_url: str, said_at: int, avatar: str = ""
) -> discord.Embed:
    embed = _base(
        title=f"💬  Quote #{number}",
        description=f"{content}\n\n— **{discord.utils.escape_markdown(author)}**, "
                    f"<t:{said_at}:D> · [original]({jump_url})",
        color=Colors.QUOTE,
        thumbnail=avatar,
        timestamp=False,
    )
    return embed


# ── Free games ───────────────────────────────────────────────────────────────

def free_game(
    title: str, url: str, description: str, store: str, worth: str, ends: str, image: str
) -> discord.Embed:
    embed = _base(
        title=f"🎁  {title}"[:256],
        description=description,
        color=Colors.FREE_GAME,
        footer="via GamerPower.com",
        image=image,
        timestamp=False,
    )
    embed.url = url or None
    embed.add_field(name="Where", value=store, inline=True)
    embed.add_field(name="Usually", value=worth, inline=True)
    embed.add_field(name="Free until", value=ends, inline=True)
    return embed


# ── Game night ───────────────────────────────────────────────────────────────

def game_night(description: str, *, title: str = "Game Night Vote") -> discord.Embed:
    return _base(
        title=f"🎲  {title}",
        description=description,
        color=Colors.GAME_NIGHT,
        timestamp=False,
    )

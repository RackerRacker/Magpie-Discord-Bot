"""
cogs/utility.py  —  Utility Cog
═══════════════════════════════════════════════════════════════
Features:
  • !status       — Combined Discord server health + MC server embed
  • !cleanup [n]  — Bulk-delete the last n bot messages in a channel
  • !ping         — Show bot latency
  • !help         — Custom rich help menu
  • !uptime       — Show how long the bot has been running
  • !serverinfo   — Detailed Discord guild information
  • !userinfo     — Information about a user
═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord.ext import commands

from config import ADMIN_ROLE_IDS, CLEANUP_MAX_MESSAGES, COMMAND_PREFIX, MINECRAFT_ENABLED
from utils.embeds import discord_server_status, error, info, success, warning

log = logging.getLogger("bot.utility")


class Utility(commands.Cog):
    """🔧 Utility commands for server management and information."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot        = bot
        self._start_time = discord.utils.utcnow()

    # ── !ping ─────────────────────────────────────────────────────────────────

    @commands.command(name="ping")
    async def ping(self, ctx: commands.Context) -> None:
        """Show the bot's current websocket latency."""
        latency_ms = round(self.bot.latency * 1000)
        icon  = "🟢" if latency_ms < 100 else "🟡" if latency_ms < 250 else "🔴"
        color = 0x2ECC71 if latency_ms < 100 else 0xF39C12 if latency_ms < 250 else 0xE74C3C
        embed = discord.Embed(
            title=f"{icon}  Pong!",
            description=f"WebSocket latency: **{latency_ms} ms**",
            color=color,
        )
        await ctx.send(embed=embed)

    # ── !uptime ───────────────────────────────────────────────────────────────

    @commands.command(name="uptime")
    async def uptime(self, ctx: commands.Context) -> None:
        """Show how long the bot has been online."""
        delta = discord.utils.utcnow() - self._start_time
        hours, rem = divmod(int(delta.total_seconds()), 3600)
        mins,  sec = divmod(rem, 60)
        embed = discord.Embed(
            title="⏱️  Uptime",
            description=f"**{hours}h {mins}m {sec}s**",
            color=0x3498DB,
            timestamp=self._start_time,
        )
        embed.set_footer(text="Bot started at")
        await ctx.send(embed=embed)

    # ── !status ───────────────────────────────────────────────────────────────

    @commands.command(name="status")
    @commands.guild_only()
    async def status(self, ctx: commands.Context) -> None:
        """
        Show a combined health embed:
          • Discord server member count, channels, boost level, online members
          • Minecraft server online status (only when MINECRAFT_ENABLED)
        """
        async with ctx.typing():
            # Discord side
            await ctx.send(embed=discord_server_status(ctx.guild))

            # Minecraft side — delegate to the Minecraft cog's status command
            mc_cog = self.bot.get_cog("Minecraft")
            if mc_cog:
                await mc_cog.mc_status_cmd(ctx)
            elif MINECRAFT_ENABLED:      # should be loaded but isn't
                await ctx.send(embed=warning("MC Status", "Minecraft cog is not loaded."))

    # ── !serverinfo ───────────────────────────────────────────────────────────

    @commands.command(name="serverinfo", aliases=["si"])
    @commands.guild_only()
    async def server_info(self, ctx: commands.Context) -> None:
        """Show detailed information about this Discord server."""
        g = ctx.guild
        embed = discord.Embed(title=g.name, color=0x2C3E50)
        if g.icon:
            embed.set_thumbnail(url=g.icon.url)
        embed.add_field(name="Owner",        value=str(g.owner),              inline=True)
        embed.add_field(name="Members",      value=str(g.member_count),       inline=True)
        embed.add_field(name="Channels",     value=str(len(g.channels)),      inline=True)
        embed.add_field(name="Roles",        value=str(len(g.roles)),         inline=True)
        embed.add_field(name="Emojis",       value=str(len(g.emojis)),        inline=True)
        embed.add_field(name="Boost Level",  value=f"Level {g.premium_tier}", inline=True)
        embed.add_field(name="Boosts",       value=str(g.premium_subscription_count), inline=True)
        embed.add_field(
            name="Verification",
            value=str(g.verification_level).title(),
            inline=True,
        )
        embed.add_field(
            name="Created",
            value=f"<t:{int(g.created_at.timestamp())}:F>",
            inline=False,
        )
        embed.set_footer(text=f"Guild ID: {g.id}")
        await ctx.send(embed=embed)

    # ── !userinfo ─────────────────────────────────────────────────────────────

    @commands.command(name="userinfo", aliases=["ui", "whois"])
    async def user_info(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Show information about a user.  Usage: !userinfo [@user]"""
        member = member or ctx.author
        roles  = [r.mention for r in reversed(member.roles) if r.name != "@everyone"]

        embed = discord.Embed(
            title=f"👤  {member}",
            color=member.top_role.color,
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Display Name", value=member.display_name, inline=True)
        embed.add_field(name="ID",           value=str(member.id),      inline=True)
        embed.add_field(name="Bot?",         value="Yes" if member.bot else "No", inline=True)
        embed.add_field(
            name="Joined Server",
            value=f"<t:{int(member.joined_at.timestamp())}:R>" if member.joined_at else "Unknown",
            inline=True,
        )
        embed.add_field(
            name="Account Created",
            value=f"<t:{int(member.created_at.timestamp())}:R>",
            inline=True,
        )
        embed.add_field(
            name=f"Roles ({len(roles)})",
            value=" ".join(roles[:15]) or "None",
            inline=False,
        )
        await ctx.send(embed=embed)

    # ── !cleanup ──────────────────────────────────────────────────────────────

    @commands.command(name="cleanup", aliases=["purge", "clear"])
    @commands.has_any_role(*ADMIN_ROLE_IDS)
    @commands.guild_only()
    async def cleanup(self, ctx: commands.Context, amount: int = 10) -> None:
        """
        [Admin] Delete the last <amount> bot messages in this channel.
        Usage: !cleanup 25

        Only deletes messages sent by THIS bot to avoid accidental
        removal of user messages.  Capped at CLEANUP_MAX_MESSAGES.
        """
        amount = min(amount, CLEANUP_MAX_MESSAGES)

        # We need to search through message history to find bot messages
        bot_messages = []
        async for message in ctx.channel.history(limit=min(amount * 5, 500)):
            if message.author == self.bot.user:
                bot_messages.append(message)
            if len(bot_messages) >= amount:
                break

        if not bot_messages:
            await ctx.send(embed=info("Cleanup", "No bot messages found to delete."), delete_after=5)
            return

        # Bulk-delete messages under 14 days old; individually delete older ones
        try:
            await ctx.channel.delete_messages(bot_messages)
        except discord.errors.HTTPException:
            # Fallback: delete one-by-one (for messages > 14 days old)
            for msg in bot_messages:
                try:
                    await msg.delete()
                except discord.HTTPException:
                    pass

        confirm = await ctx.send(
            embed=success("Cleanup Complete", f"Deleted **{len(bot_messages)}** bot message(s)."),
        )
        # Auto-delete the confirmation message after 5 s
        await confirm.delete(delay=5)
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass

    # ── !help ─────────────────────────────────────────────────────────────────

    @commands.command(name="help", aliases=["commands", "h"])
    async def help_menu(self, ctx: commands.Context, cog_name: Optional[str] = None) -> None:
        """Show the help menu.  Usage: !help [music | announce | quotes | freegames | gamenight | utility]"""
        prefix = COMMAND_PREFIX

        if cog_name:
            cog_name_clean = cog_name.lower().capitalize()
            cog = self.bot.get_cog(cog_name_clean)
            if not cog:
                await ctx.send(embed=error("Unknown Module", f"No module named `{cog_name}`."))
                return
            embed = discord.Embed(
                title=f"📖  {cog_name_clean} Commands",
                color=0x3498DB,
            )
            for cmd in cog.get_commands():
                embed.add_field(
                    name=f"`{prefix}{cmd.name}`",
                    value=cmd.help or "No description.",
                    inline=False,
                )
            await ctx.send(embed=embed)
            return

        # Main help overview
        embed = discord.Embed(
            title="🐦‍⬛  Magpie Help",
            description=(
                f"Prefix: `{prefix}`\n"
                f"Use `{prefix}help <module>` for details on a module.\n"
            ),
            color=0x3498DB,
        )
        embed.add_field(
            name="🎵  Music",
            value=(
                f"`{prefix}play` `{prefix}playlist` `{prefix}shuffle` `{prefix}skip`\n"
                f"`{prefix}stop` `{prefix}pause` `{prefix}resume` `{prefix}queue`\n"
                f"`{prefix}volume` `{prefix}loop` `{prefix}nowplaying` `{prefix}leave`"
            ),
            inline=False,
        )
        embed.add_field(
            name="📢  Daily Brief",
            value=(
                f"`{prefix}weather` `{prefix}news` `{prefix}announce` `{prefix}nextbrief`"
            ),
            inline=False,
        )
        embed.add_field(
            name="🎲  Friends & Games",
            value=(
                f"`{prefix}quote` `{prefix}quotes` `{prefix}delquote`\n"
                f"`{prefix}freegames` `{prefix}gamenight`\n"
                "*Right-click a message → Apps → **Save quote** to keep it*"
            ),
            inline=False,
        )
        if self.bot.get_cog("Minecraft"):
            embed.add_field(
                name="⛏️  Minecraft",
                value=(
                    f"`{prefix}mcstatus` `{prefix}tps` `{prefix}players`\n"
                    f"`{prefix}rcon` *(admin)*"
                ),
                inline=False,
            )
        embed.add_field(
            name="🔧  Utility",
            value=(
                f"`{prefix}status` `{prefix}ping` `{prefix}uptime`\n"
                f"`{prefix}serverinfo` `{prefix}userinfo`\n"
                f"`{prefix}cleanup` *(admin)*"
            ),
            inline=False,
        )
        if self.bot.get_cog("Bridge"):
            embed.add_field(
                name="🌉  Bridge",
                value=(
                    f"`{prefix}bridge on/off` — toggle Discord→MC bridge\n"
                    f"*(Messages in the bridge channel are forwarded automatically)*"
                ),
                inline=False,
            )
        embed.set_footer(text="Magpie  •  Powered by discord.py & yt-dlp")
        await ctx.send(embed=embed)


# ── Setup ─────────────────────────────────────────────────────────────────────

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Utility(bot))

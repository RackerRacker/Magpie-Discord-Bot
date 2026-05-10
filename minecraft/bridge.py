"""
minecraft/bridge.py  —  Discord -> Minecraft Bridge Cog
═══════════════════════════════════════════════════════════════
Division of labour after installing the Discord Integration mod:

  Discord Integration mod  →  MC chat, join/leave, advancements,
                               deaths, and server start/stop are
                               ALL posted to Discord automatically
                               via webhook.  No bot code needed.

  This cog  →  Listens to human messages in BRIDGE_CHANNEL_ID and
               forwards them INTO Minecraft via RCON (/say).
               This covers the one direction the mod doesn't handle
               when webhook mode is active (webhook messages are
               bot messages, so the mod ignores them to avoid loops).

Guard against double-posts:
  The mod posts to DISCORD_INTEGRATION_CHANNEL_ID via webhook.
  Our on_message listener skips any message whose author is a bot
  (webhooks appear as bots), so there is no echo loop.

Commands:
  !bridge           — Show bridge status
  !bridge on/off    — [Admin] Toggle forwarding
  !bridge say <msg> — [Admin] Send a message directly to MC chat
═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import logging

import discord
from discord.ext import commands
from mcrcon import MCRcon

from config import (
    ADMIN_ROLE_IDS,
    BRIDGE_CHANNEL_ID,
    DISCORD_INTEGRATION_CHANNEL_ID,
    MC_SERVER_IP,
    RCON_PASSWORD,
    RCON_PORT,
)
from utils.embeds import error, info, success, warning, bridge_to_mc

log = logging.getLogger("bot.bridge")


class Bridge(commands.Cog):
    """Discord -> Minecraft chat bridge (powered by RCON)."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot      = bot
        self._enabled = True

    # ── RCON helper ───────────────────────────────────────────────────────────

    def _send_to_mc(self, message: str) -> None:
        """Forward a message to Minecraft via RCON /say."""
        with MCRcon(MC_SERVER_IP, RCON_PASSWORD, port=RCON_PORT) as rcon:
            rcon.command(f"say {message}")

    # ── Discord -> MC listener ────────────────────────────────────────────────

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """
        Forward human messages from BRIDGE_CHANNEL_ID into Minecraft.

        Skipped automatically:
          • Bot / webhook messages  (this covers all mod webhook posts —
            no special filter needed, bots are bots)
          • Command invocations (start with the command prefix)
          • Messages outside the bridge channel
          • Bridge is toggled off
        """
        if not self._enabled:
            return
        if message.author.bot:
            # This implicitly ignores the Discord Integration mod's webhook posts
            # since webhooks are identified as bots by discord.py
            return
        if message.channel.id != BRIDGE_CHANNEL_ID:
            return
        if message.content.startswith(self.bot.command_prefix):
            return

        display_name = message.author.display_name
        content      = message.clean_content[:200]
        mc_line      = f"[Discord] {display_name}: {content}"

        try:
            self._send_to_mc(mc_line)
            await message.channel.send(
                embed=bridge_to_mc(message.author, content),
                delete_after=30,
            )
        except Exception as exc:
            log.warning("Bridge Discord->MC failed: %s", exc)
            await message.channel.send(
                embed=error("Bridge Error", f"Could not forward to Minecraft:\n```{exc}```"),
                delete_after=15,
            )

    # ── Commands ──────────────────────────────────────────────────────────────

    @commands.group(name="bridge", invoke_without_command=True)
    async def bridge_group(self, ctx: commands.Context) -> None:
        """Manage the Discord -> Minecraft chat bridge."""
        state = "🟢 **Enabled**" if self._enabled else "🔴 **Disabled**"
        embed = info(
            "Bridge Status",
            (
                f"Current state: {state}\n\n"
                f"**What this bridge does:**\n"
                f"Forwards messages typed in <#{BRIDGE_CHANNEL_ID}> to Minecraft chat via RCON.\n\n"
                f"**What the Discord Integration mod does:**\n"
                f"The mod handles MC -> Discord automatically (chat, join/leave, advancements).\n\n"
                f"`!bridge on`  — Enable forwarding\n"
                f"`!bridge off` — Disable forwarding\n"
            ),
        )
        await ctx.send(embed=embed)

    @bridge_group.command(name="on", aliases=["enable"])
    @commands.has_any_role(*ADMIN_ROLE_IDS)
    async def bridge_on(self, ctx: commands.Context) -> None:
        """[Admin] Enable Discord -> Minecraft message forwarding."""
        self._enabled = True
        await ctx.send(embed=success("Bridge Enabled", "Messages will now be forwarded to Minecraft."))

    @bridge_group.command(name="off", aliases=["disable"])
    @commands.has_any_role(*ADMIN_ROLE_IDS)
    async def bridge_off(self, ctx: commands.Context) -> None:
        """[Admin] Disable Discord -> Minecraft message forwarding."""
        self._enabled = False
        await ctx.send(embed=warning("Bridge Disabled", "Message forwarding has been paused."))

    @bridge_group.command(name="say")
    @commands.has_any_role(*ADMIN_ROLE_IDS)
    async def bridge_say(self, ctx: commands.Context, *, message: str) -> None:
        """[Admin] Send a message directly to Minecraft chat.  Usage: !bridge say Hello!"""
        try:
            self._send_to_mc(message)
            await ctx.send(embed=success("Sent to MC", f"**Message:** {message}"))
        except Exception as exc:
            await ctx.send(embed=error("RCON Error", str(exc)[:300]))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Bridge(bot))

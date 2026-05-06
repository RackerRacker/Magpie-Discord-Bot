"""
cogs/bridge.py  —  Discord ↔ Minecraft Chat Bridge Cog
═══════════════════════════════════════════════════════════════
How it works:

  Discord → Minecraft
  ───────────────────
  When a human sends a message in BRIDGE_CHANNEL_ID, the bot:
    1. Filters out commands and bot messages
    2. Forwards the text to Minecraft via RCON: /say [Discord] Player: message
    3. Posts a styled embed in the same channel to confirm delivery

  Minecraft → Discord
  ───────────────────
  This direction is harder without a plugin, because vanilla Minecraft
  doesn't push chat events via RCON. Two options are supported:

  Option A (recommended): Log-file tailing
    The background task in cogs/minecraft.py can be extended to also
    forward chat lines from latest.log to BRIDGE_CHANNEL_ID.

  Option B: Minecraft plugin
    Install a plugin such as DiscordSRV, EssentialsX, or a custom
    Bukkit/Paper plugin that calls a webhook URL.
    Set that webhook URL to the Discord channel's webhook and messages
    will arrive natively — no bot forwarding needed.

  This cog implements Option A (log tailing) as a secondary task here,
  activated only when MC_LOG_PATH is configured in config.py.

Commands:
  !bridge on   — Enable the Discord→MC bridge for this session
  !bridge off  — Disable it
  !bridge status — Show whether the bridge is active
═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import logging
import os
import re
from typing import Optional

import discord
from discord.ext import commands, tasks
from mcrcon import MCRcon

from config import (
    BRIDGE_CHANNEL_ID,
    LOG_CHANNEL_ID,
    MC_LOG_PATH,
    MC_POLL_INTERVAL,
    MC_SERVER_IP,
    RCON_PASSWORD,
    RCON_PORT,
    ADMIN_ROLE_IDS,
)
from utils.embeds import bridge_from_mc, bridge_to_mc, error, info, success, warning

log = logging.getLogger("bot.bridge")

# Regex to capture MC chat lines from the server log
# Vanilla format: [HH:MM:SS] [Server thread/INFO]: <PlayerName> message
_RE_MC_CHAT = re.compile(
    r"\[[\d:]+\] \[Server thread/INFO\]: <(\w+)> (.+)"
)


class Bridge(commands.Cog):
    """🌉  Discord ↔ Minecraft real-time chat bridge."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot           = bot
        self._enabled:  bool = True     # Can be toggled with !bridge on/off
        self._log_offset: int = 0       # Byte offset for log tail (MC→Discord)

        if MC_LOG_PATH and os.path.isfile(MC_LOG_PATH):
            # Prime the offset so we don't replay old chat on startup
            self._log_offset = os.path.getsize(MC_LOG_PATH)
            self.mc_to_discord_task.change_interval(seconds=MC_POLL_INTERVAL)
            self.mc_to_discord_task.start()

    def cog_unload(self) -> None:
        if self.mc_to_discord_task.is_running():
            self.mc_to_discord_task.cancel()

    # ── RCON helper ───────────────────────────────────────────────────────────

    def _send_to_mc(self, minecraft_message: str) -> None:
        """Send a /say message to Minecraft via RCON."""
        with MCRcon(MC_SERVER_IP, RCON_PASSWORD, port=RCON_PORT) as rcon:
            # tellraw gives nicer formatting but requires JSON; /say is universal
            rcon.command(f"say {minecraft_message}")

    # ── Discord → Minecraft (on_message listener) ─────────────────────────────

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """
        Intercept messages in the bridge channel and forward them to MC.
        Skips:
          • Bot messages (including this bot)
          • Messages starting with the command prefix
          • Messages outside the bridge channel
        """
        if not self._enabled:
            return
        if message.author.bot:
            return
        if message.channel.id != BRIDGE_CHANNEL_ID:
            return
        if message.content.startswith(self.bot.command_prefix):
            return

        display_name = message.author.display_name
        content      = message.clean_content[:200]  # MC chat is width-limited

        mc_line = f"[Discord] {display_name}: {content}"

        try:
            self._send_to_mc(mc_line)
            # Post a styled confirmation embed back in the bridge channel
            await message.channel.send(
                embed=bridge_to_mc(message.author, content),
                delete_after=30,
            )
        except Exception as exc:
            log.warning("Bridge Discord→MC failed: %s", exc)
            await message.channel.send(
                embed=error("Bridge Error", f"Could not forward to Minecraft:\n```{exc}```"),
                delete_after=15,
            )

    # ── Minecraft → Discord (log-tail task) ──────────────────────────────────

    @tasks.loop(seconds=MC_POLL_INTERVAL)
    async def mc_to_discord_task(self) -> None:
        """
        Tail latest.log for new player chat lines and forward them to
        the bridge channel in Discord.
        Only runs when MC_LOG_PATH is configured.
        """
        if not self._enabled:
            return

        channel = self.bot.get_channel(BRIDGE_CHANNEL_ID)
        if channel is None:
            return

        try:
            file_size = os.path.getsize(MC_LOG_PATH)
            if file_size < self._log_offset:
                self._log_offset = 0   # log rotated
            if file_size == self._log_offset:
                return

            with open(MC_LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                f.seek(self._log_offset)
                new_lines = f.readlines()
                self._log_offset = f.tell()

            for line in new_lines:
                m = _RE_MC_CHAT.search(line)
                if m:
                    player, text = m.group(1), m.group(2)
                    log.debug("MC→Discord bridge: <%s> %s", player, text)
                    await channel.send(embed=bridge_from_mc(player, text))

        except OSError as exc:
            log.warning("Bridge MC→Discord log read failed: %s", exc)

    @mc_to_discord_task.before_loop
    async def before_mc_bridge(self) -> None:
        await self.bot.wait_until_ready()

    # ── Commands ──────────────────────────────────────────────────────────────

    @commands.group(name="bridge", invoke_without_command=True)
    async def bridge_group(self, ctx: commands.Context) -> None:
        """Manage the Discord ↔ Minecraft chat bridge."""
        state = "🟢 **Enabled**" if self._enabled else "🔴 **Disabled**"
        embed = info(
            "Bridge Status",
            (
                f"Current state: {state}\n\n"
                f"• `!bridge on`  — Enable forwarding\n"
                f"• `!bridge off` — Disable forwarding\n\n"
                f"Bridge channel: <#{BRIDGE_CHANNEL_ID}>"
            ),
        )
        await ctx.send(embed=embed)

    @bridge_group.command(name="on", aliases=["enable"])
    @commands.has_any_role(*ADMIN_ROLE_IDS)
    async def bridge_on(self, ctx: commands.Context) -> None:
        """[Admin] Enable the Discord ↔ Minecraft bridge."""
        self._enabled = True
        await ctx.send(embed=success("Bridge Enabled", "Messages will now be forwarded to Minecraft."))

    @bridge_group.command(name="off", aliases=["disable"])
    @commands.has_any_role(*ADMIN_ROLE_IDS)
    async def bridge_off(self, ctx: commands.Context) -> None:
        """[Admin] Disable the Discord ↔ Minecraft bridge."""
        self._enabled = False
        await ctx.send(embed=warning("Bridge Disabled", "Message forwarding has been paused."))

    @bridge_group.command(name="say")
    @commands.has_any_role(*ADMIN_ROLE_IDS)
    async def bridge_say(self, ctx: commands.Context, *, message: str) -> None:
        """[Admin] Send a custom message to Minecraft chat directly.  Usage: !bridge say Hello!"""
        try:
            self._send_to_mc(message)
            await ctx.send(embed=success("Sent to MC", f"**Message:** {message}"))
        except Exception as exc:
            await ctx.send(embed=error("RCON Error", str(exc)[:300]))


# ── Setup ─────────────────────────────────────────────────────────────────────

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Bridge(bot))

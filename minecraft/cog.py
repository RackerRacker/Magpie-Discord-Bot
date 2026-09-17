"""
minecraft/cog.py  —  Minecraft Integration Cog
═══════════════════════════════════════════════════════════════
With the Discord Integration mod (ErdbeerbaerLP) installed on the
Minecraft server, the mod now owns ALL event relay:

  ✅  Mod handles  ->  player join / leave messages
  ✅  Mod handles  ->  chat relay (MC <-> Discord)
  ✅  Mod handles  ->  advancements / death messages
  ✅  Mod handles  ->  server start / stop announcements

This cog's background task is therefore simplified to:
  • Detect server going online / offline (for !status embed accuracy)
  • Maintain an internal player list so !players always works

Commands:
  !mcstatus   — Full server status embed (version, TPS, players, latency)
  !tps        — Quick TPS readout via RCON
  !players    — Current online player list
  !rcon <cmd> — [Admin] Run any RCON command
═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import logging
import re
from typing import Optional

import discord
from discord.ext import commands, tasks
from mcstatus import JavaServer

from utils.presence import presence
from mcrcon import MCRcon

from config import (
    ADMIN_ROLE_IDS,
    LOG_CHANNEL_ID,
    MC_POLL_INTERVAL,
    MC_SERVER_IP,
    MC_SERVER_PORT,
    RCON_PASSWORD,
    RCON_PORT,
)
from utils.embeds import error, info, mc_server_status, warning

log = logging.getLogger("bot.minecraft")

# ── TPS parsing (Paper / Forge / vanilla) ─────────────────────────────────────
_RE_TPS   = re.compile(r"Mean TPS: ([\d.]+)")
_RE_TPS_P = re.compile(r"§\w*(\d+\.\d+) TPS")


def _parse_tps(raw: str) -> Optional[float]:
    for pattern in (_RE_TPS, _RE_TPS_P):
        m = pattern.search(raw)
        if m:
            return float(m.group(1))
    m2 = re.search(r"TPS.*?:\s*([\d.]+)", raw)
    if m2:
        return float(m2.group(1))
    return None


class Minecraft(commands.Cog):
    """Minecraft server monitoring and management commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot          = bot
        self._online_set: set[str] = set()
        self._server_up:  bool     = False
        self.monitor_task.change_interval(seconds=MC_POLL_INTERVAL)
        self.monitor_task.start()

    def cog_unload(self) -> None:
        self.monitor_task.cancel()

    # ── Helpers ───────────────────────────────────────────────────────────────

    async def _get_log_channel(self) -> Optional[discord.TextChannel]:
        ch = self.bot.get_channel(LOG_CHANNEL_ID)
        if ch is None:
            log.warning("Log channel %d not found — check LOG_CHANNEL_ID in config.py", LOG_CHANNEL_ID)
        return ch

    def _rcon_command(self, command: str) -> str:
        with MCRcon(MC_SERVER_IP, RCON_PASSWORD, port=RCON_PORT) as rcon:
            return rcon.command(command)

    def _query_server(self):
        try:
            server = JavaServer.lookup(f"{MC_SERVER_IP}:{MC_SERVER_PORT}")
            try:
                status  = server.query()
                latency = server.ping()
                return status, latency, "query"
            except Exception:
                status  = server.status()
                return status, status.latency, "status"
        except Exception as exc:
            log.debug("MC server unreachable: %s", exc)
            return None, None, None

    # ── Background task ───────────────────────────────────────────────────────

    @tasks.loop(seconds=MC_POLL_INTERVAL)
    async def monitor_task(self) -> None:
        """
        Polls the MC server every MC_POLL_INTERVAL seconds.

        Responsibilities (post Discord Integration mod):
          • Post to LOG_CHANNEL when the server goes offline or comes back online
            as a safety net (the mod also does this, but may miss edge cases).
          • Keep self._online_set up to date so !players is always accurate.

        NOT handled here (mod owns these now):
          • Player join / leave embeds
          • Advancement / death announcements
          • Chat relay
        """
        channel = await self._get_log_channel()
        mc_status, latency, mode = self._query_server()

        if mc_status is None:
            await presence(self.bot).set_minecraft(None, None, up=False)
            if self._server_up and channel:
                await channel.send(
                    embed=discord.Embed(
                        title="Server Offline",
                        description="The Minecraft server appears to be offline.",
                        color=0xE74C3C,
                    )
                )
            self._server_up = False
            self._online_set.clear()
            return

        if not self._server_up and channel:
            await channel.send(
                embed=discord.Embed(
                    title="Server Online",
                    description="The Minecraft server is back online!",
                    color=0x2ECC71,
                )
            )
        self._server_up = True

        # Refresh internal player list for !players command
        if mode == "query":
            self._online_set = set(mc_status.players.names)
        else:
            sample = mc_status.players.sample or []
            self._online_set = {p.name for p in sample}

        # Feed the status line. It only shows while no music is playing, and
        # only actually calls Discord when the count changes.
        await presence(self.bot).set_minecraft(
            getattr(mc_status.players, "online", None),
            getattr(mc_status.players, "max", None),
            up=True,
        )

    @monitor_task.before_loop
    async def before_monitor(self) -> None:
        await self.bot.wait_until_ready()

    # ── Commands ──────────────────────────────────────────────────────────────

    @commands.command(name="mcstatus", aliases=["mcs"])
    async def mc_status_cmd(self, ctx: commands.Context) -> None:
        """Show the Minecraft server's live status as a rich embed."""
        async with ctx.typing():
            mc, latency, mode = self._query_server()

        if mc is None:
            await ctx.send(
                embed=mc_server_status(
                    ip=MC_SERVER_IP, port=MC_SERVER_PORT,
                    online=False, player_count=0, max_players=0,
                    player_names=[], version="N/A", motd="Server offline",
                )
            )
            return

        if mode == "query":
            player_names = mc.players.names
            player_count = len(player_names)
            max_players  = mc.players.max
            version      = mc.software.version if hasattr(mc, "software") else "Unknown"
            motd         = mc.motd if hasattr(mc, "motd") else ""
        else:
            sample       = mc.players.sample or []
            player_names = [p.name for p in sample]
            player_count = mc.players.online
            max_players  = mc.players.max
            version      = mc.version.name
            motd         = str(mc.motd) if mc.motd else ""

        tps: Optional[float] = None
        try:
            raw_tps = self._rcon_command("tps") or self._rcon_command("forge tps")
            tps = _parse_tps(raw_tps)
        except Exception:
            pass

        await ctx.send(
            embed=mc_server_status(
                ip=MC_SERVER_IP, port=MC_SERVER_PORT,
                online=True,
                player_count=player_count,
                max_players=max_players,
                player_names=player_names,
                version=version,
                motd=motd,
                tps=tps,
                latency=latency,
            )
        )

    @commands.command(name="tps")
    async def tps_cmd(self, ctx: commands.Context) -> None:
        """Show the server's current TPS via RCON."""
        try:
            raw = self._rcon_command("tps") or self._rcon_command("forge tps")
            tps = _parse_tps(raw)
        except Exception as exc:
            await ctx.send(embed=error("RCON Error", str(exc)[:200]))
            return

        if tps is None:
            await ctx.send(embed=warning("TPS Unknown", f"Raw response:\n```{raw}```"))
            return

        icon  = "🟢" if tps >= 18 else "🟡" if tps >= 12 else "🔴"
        color = 0x2ECC71 if tps >= 18 else 0xF39C12 if tps >= 12 else 0xE74C3C
        embed = discord.Embed(
            title=f"{icon}  Server TPS",
            description=f"Current TPS: **{tps:.1f} / 20.0**",
            color=color,
        )
        embed.add_field(name="Health", value="Good" if tps >= 18 else "Degraded" if tps >= 12 else "Poor")
        await ctx.send(embed=embed)

    @commands.command(name="players", aliases=["online"])
    async def players_cmd(self, ctx: commands.Context) -> None:
        """Show who's currently online on the Minecraft server."""
        if not self._online_set:
            await ctx.send(embed=info("Players", "No players online (or server is offline)."))
            return
        names = ", ".join(f"`{p}`" for p in sorted(self._online_set))
        embed = discord.Embed(
            title=f"Online Players ({len(self._online_set)})",
            description=names,
            color=0x5B8C3E,
        )
        await ctx.send(embed=embed)

    @commands.command(name="rcon")
    @commands.has_any_role(*ADMIN_ROLE_IDS)
    async def rcon_cmd(self, ctx: commands.Context, *, command: str) -> None:
        """[Admin] Execute an RCON command on the MC server.  Usage: !rcon say Hello!"""
        try:
            response = self._rcon_command(command)
        except Exception as exc:
            await ctx.send(embed=error("RCON Failed", str(exc)[:300]))
            return

        embed = discord.Embed(
            title="RCON Response",
            description=f"**Command:** `{command}`\n**Response:**\n```{response[:900] or '(no output)'}```",
            color=0x2C3E50,
        )
        await ctx.send(embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Minecraft(bot))

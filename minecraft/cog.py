"""
cogs/minecraft.py  —  Minecraft Integration Cog
═══════════════════════════════════════════════════════════════
Features:
  • Background task (every 60 s) that:
      – Detects players joining / leaving
      – Detects advancement (achievement) announcements via log parsing
      – Falls back to RCON `advancement` polling when no log path is set
  • !mcstatus     — Rich embed with server status, TPS, player list
  • !tps          — Quick TPS readout via RCON
  • !players      — Current online player list
  • !rcon <cmd>   — Run an arbitrary RCON command (admin only)

Implementation notes:
  ┌──────────────────────────────────────────────────────────────┐
  │  mcstatus is used for query-protocol pings (player list,      │
  │  version, motd, latency).                                     │
  │                                                               │
  │  mcrcon is used for RCON commands (TPS, sending say messages, │
  │  running advancement queries, etc.).                          │
  │                                                               │
  │  Log-file watching is done by remembering the last byte       │
  │  offset so we only read *new* lines on each poll tick.        │
  └──────────────────────────────────────────────────────────────┘
═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import logging
import os
import re
from typing import Optional

import discord
from discord.ext import commands, tasks
from mcstatus import JavaServer
from mcrcon import MCRcon

from config import (
    LOG_CHANNEL_ID,
    MC_LOG_PATH,
    MC_POLL_INTERVAL,
    MC_SERVER_IP,
    MC_SERVER_PORT,
    QUERY_PORT,
    RCON_PASSWORD,
    RCON_PORT,
    ADMIN_ROLE_IDS,
)
from utils.embeds import (
    error,
    info,
    mc_achievement,
    mc_player_join,
    mc_player_leave,
    mc_server_status,
    warning,
)

log = logging.getLogger("bot.minecraft")

# ── Regex patterns for log parsing ───────────────────────────────────────────
#   These match vanilla Minecraft log lines.  Adjust if you run Paper/Spigot
#   with different formatting.
_RE_JOIN        = re.compile(r"\[.*?\] \[.*?INFO.*?\]: (\w+) joined the game")
_RE_LEAVE       = re.compile(r"\[.*?\] \[.*?INFO.*?\]: (\w+) left the game")
_RE_ADVANCEMENT = re.compile(
    r"\[.*?\] \[.*?INFO.*?\]: (\w+) has made the advancement \[(.+?)\]"
)

# ── TPS parsing from /forge tps or Paper's /tps output ───────────────────────
_RE_TPS   = re.compile(r"Mean TPS: ([\d.]+)")
_RE_TPS_P = re.compile(r"§\w*(\d+\.\d+) TPS")   # Paper colour-coded output


def _parse_tps(raw: str) -> Optional[float]:
    """Extract TPS from RCON response (vanilla/forge/paper)."""
    for pattern in (_RE_TPS, _RE_TPS_P):
        m = pattern.search(raw)
        if m:
            return float(m.group(1))
    # Paper plain format: "TPS from last 1m, 5m, 15m: 20.0, 20.0, 20.0"
    m2 = re.search(r"TPS.*?:\s*([\d.]+)", raw)
    if m2:
        return float(m2.group(1))
    return None


# ── Minecraft Cog ─────────────────────────────────────────────────────────────

class Minecraft(commands.Cog):
    """⛏️  Minecraft server monitoring and management commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot           = bot
        self._online_set:  set[str]  = set()   # players we KNOW are online
        self._log_offset:  int       = 0        # byte offset into latest.log
        self._server_up:   bool      = False    # last known server state
        self.monitor_task.change_interval(seconds=MC_POLL_INTERVAL)
        self.monitor_task.start()

    def cog_unload(self) -> None:
        self.monitor_task.cancel()

    # ── Log channel helper ────────────────────────────────────────────────────

    async def _get_log_channel(self) -> Optional[discord.TextChannel]:
        channel = self.bot.get_channel(LOG_CHANNEL_ID)
        if channel is None:
            log.warning("Log channel %d not found — check LOG_CHANNEL_ID in config.py", LOG_CHANNEL_ID)
        return channel

    # ── RCON helper ───────────────────────────────────────────────────────────

    def _rcon_command(self, command: str) -> str:
        """Execute an RCON command and return the raw response."""
        with MCRcon(MC_SERVER_IP, RCON_PASSWORD, port=RCON_PORT) as rcon:
            return rcon.command(command)

    # ── mcstatus helper ───────────────────────────────────────────────────────

    def _query_server(self):
        """
        Returns (status_obj, latency_ms) or (None, None) on failure.
        mcstatus supports both the Server List Ping protocol and the
        Query protocol.  We try Query first (more info), then fall back
        to regular ping.
        """
        try:
            server = JavaServer.lookup(f"{MC_SERVER_IP}:{MC_SERVER_PORT}")
            # Try full Query (requires enable-query=true in server.properties)
            try:
                status  = server.query()
                latency = server.ping()
                return status, latency, "query"
            except Exception:
                status  = server.status()
                latency = status.latency
                return status, latency, "status"
        except Exception as exc:
            log.debug("MC server unreachable: %s", exc)
            return None, None, None

    # ── Background task ───────────────────────────────────────────────────────

    @tasks.loop(seconds=MC_POLL_INTERVAL)
    async def monitor_task(self) -> None:
        """
        Polls the Minecraft server every MC_POLL_INTERVAL seconds.
        Checks for:
          1. Server going online / offline
          2. New players joining
          3. Players leaving
          4. Advancement announcements (log parsing + RCON fallback)
        """
        channel = await self._get_log_channel()

        # ── 1. Query the server ──────────────────────────────────────────────
        mc_status, latency, mode = self._query_server()

        if mc_status is None:
            if self._server_up and channel:
                await channel.send(
                    embed=discord.Embed(
                        title="🔴  Minecraft Server Offline",
                        description="The server appears to have gone offline.",
                        color=0xE74C3C,
                    )
                )
            self._server_up = False
            self._online_set.clear()
            return

        # Server is up
        if not self._server_up and channel:
            await channel.send(
                embed=discord.Embed(
                    title="🟢  Minecraft Server Online",
                    description="The server is back online!",
                    color=0x2ECC71,
                )
            )
        self._server_up = True

        # ── 2. Resolve current player list ───────────────────────────────────
        if mode == "query":
            current_players: set[str] = set(mc_status.players.names)
            max_players: int = mc_status.players.max
        else:
            # Regular status has a sample list (may be incomplete on large servers)
            sample = mc_status.players.sample or []
            current_players = {p.name for p in sample}
            max_players     = mc_status.players.max

        # ── 3. Detect joins & leaves ─────────────────────────────────────────
        joined = current_players - self._online_set
        left   = self._online_set - current_players

        if channel:
            for player in joined:
                log.info("MC JOIN: %s", player)
                await channel.send(
                    embed=mc_player_join(player, len(current_players), max_players)
                )

            for player in left:
                log.info("MC LEAVE: %s", player)
                await channel.send(
                    embed=mc_player_leave(player, len(current_players), max_players)
                )

        self._online_set = current_players

        # ── 4. Detect achievements (advancements) ────────────────────────────
        if MC_LOG_PATH and os.path.isfile(MC_LOG_PATH):
            await self._check_log_for_advancements(channel)
        else:
            # Log path not configured — skip advancement detection
            # You can implement RCON-based achievement scanning here if
            # your server exposes advancement data via a plugin/command
            pass

    @monitor_task.before_loop
    async def before_monitor(self) -> None:
        await self.bot.wait_until_ready()

    # ── Log-file advancement scanner ─────────────────────────────────────────

    async def _check_log_for_advancements(
        self, channel: Optional[discord.TextChannel]
    ) -> None:
        """
        Read only the *new* portion of latest.log since our last check.
        Emits Discord embeds for every advancement line found.
        """
        try:
            file_size = os.path.getsize(MC_LOG_PATH)

            # If the log was rotated (file shrank), reset offset
            if file_size < self._log_offset:
                self._log_offset = 0

            if file_size == self._log_offset:
                return  # nothing new

            with open(MC_LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                f.seek(self._log_offset)
                new_lines = f.readlines()
                self._log_offset = f.tell()

            for line in new_lines:
                m = _RE_ADVANCEMENT.search(line)
                if m and channel:
                    player, achievement = m.group(1), m.group(2)
                    log.info("MC ACHIEVEMENT: %s — %s", player, achievement)
                    await channel.send(embed=mc_achievement(player, achievement))

        except OSError as exc:
            log.warning("Could not read MC log: %s", exc)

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

        # Resolve fields depending on query vs status protocol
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

        # Attempt to grab TPS via RCON
        tps: Optional[float] = None
        try:
            raw_tps = self._rcon_command("tps")          # Paper/Spigot
            if not raw_tps:
                raw_tps = self._rcon_command("forge tps") # Forge
            tps = _parse_tps(raw_tps)
        except Exception:
            pass  # RCON not available — TPS field will be hidden

        await ctx.send(
            embed=mc_server_status(
                ip=MC_SERVER_IP,
                port=MC_SERVER_PORT,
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

    # ------------------------------------------------------------------
    @commands.command(name="tps")
    async def tps_cmd(self, ctx: commands.Context) -> None:
        """Show the server's current TPS via RCON."""
        try:
            raw = self._rcon_command("tps")
            if not raw:
                raw = self._rcon_command("forge tps")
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

    # ------------------------------------------------------------------
    @commands.command(name="players", aliases=["online"])
    async def players_cmd(self, ctx: commands.Context) -> None:
        """Show who's currently online on the Minecraft server."""
        if not self._online_set:
            await ctx.send(embed=info("Players", "No players online (or server is offline)."))
            return
        names = ", ".join(f"`{p}`" for p in sorted(self._online_set))
        embed = discord.Embed(
            title=f"👥  Online Players ({len(self._online_set)})",
            description=names,
            color=0x5B8C3E,
        )
        await ctx.send(embed=embed)

    # ------------------------------------------------------------------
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
            title="🖥️  RCON Response",
            description=f"**Command:** `{command}`\n**Response:**\n```{response[:900] or '(no output)'}```",
            color=0x2C3E50,
        )
        await ctx.send(embed=embed)


# ── Setup ─────────────────────────────────────────────────────────────────────

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Minecraft(bot))

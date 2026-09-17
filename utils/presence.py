"""
utils/presence.py  —  Bot presence (the status line under Scooby's name)
═══════════════════════════════════════════════════════════════
Keeps the bot's Discord activity describing what it's actually doing:

    🎵 playing   →  "Listening to  Never Gonna Give You Up"
    ⛏ idle       →  "Watching  3/20 on the server"
    otherwise    →  "Watching  Minecraft | !help"

Why a manager rather than change_presence() calls scattered about:

  • Presence is per-BOT, not per-guild. Two guilds playing music at once
    still share one status line, so somebody has to decide what wins.
    Music beats the Minecraft player count, which beats the default.
  • change_presence is rate limited. Every update goes through _apply(),
    which does nothing when the computed activity is unchanged — so the
    60-second Minecraft poll only produces traffic when a player joins
    or leaves.
  • Cogs shouldn't import each other (or main.py) just to update a
    status line. They call presence(self.bot) and stay decoupled.

Attach nothing by hand: presence(bot) lazily creates and caches the
manager on the bot object the first time anything asks for it.
═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import logging
from typing import Optional

import discord

from config import PRESENCE_DEFAULT_TEXT, PRESENCE_ENABLED

log = logging.getLogger("bot.presence")

# Discord truncates activity names past 128 characters.
_MAX_NAME = 128


class Presence:
    """Decides, and applies, the bot's single status line."""

    def __init__(self, bot: discord.Client) -> None:
        self.bot = bot
        self._now_playing: dict[int, str] = {}      # guild_id → track title
        self._mc: Optional[str] = None              # rendered Minecraft summary
        self._applied: Optional[tuple[int, str]] = None

    # ── Sources ──────────────────────────────────────────────────────────────

    async def set_music(self, guild_id: int, title: str) -> None:
        self._now_playing[guild_id] = title
        await self._apply()

    async def clear_music(self, guild_id: int) -> None:
        """Drop one guild's track; another guild's music still shows."""
        self._now_playing.pop(guild_id, None)
        await self._apply()

    async def set_minecraft(
        self, online: Optional[int], max_players: Optional[int], up: bool
    ) -> None:
        if not up:
            self._mc = None
        elif online is None:
            self._mc = None
        else:
            total = f"/{max_players}" if max_players else ""
            self._mc = f"{online}{total} on the server"
        await self._apply()

    # ── Resolution ───────────────────────────────────────────────────────────

    def _activity(self) -> tuple[int, str]:
        """(ActivityType, name) for the highest-priority active source."""
        if self._now_playing:
            # Most recently started track wins; dicts keep insertion order.
            title = list(self._now_playing.values())[-1]
            others = len(self._now_playing) - 1
            name = f"{title} (+{others} more)" if others else title
            return int(discord.ActivityType.listening), name[:_MAX_NAME]

        if self._mc:
            return int(discord.ActivityType.watching), self._mc[:_MAX_NAME]

        return int(discord.ActivityType.watching), PRESENCE_DEFAULT_TEXT[:_MAX_NAME]

    async def _apply(self) -> None:
        if not PRESENCE_ENABLED:
            return

        desired = self._activity()
        if desired == self._applied:
            return          # nothing changed — don't spend a rate-limit slot

        kind, name = desired
        try:
            await self.bot.change_presence(
                activity=discord.Activity(type=discord.ActivityType(kind), name=name)
            )
            self._applied = desired
            log.debug("Presence → %s %s", discord.ActivityType(kind).name, name)
        except discord.HTTPException as exc:
            # A failed status line should never take a command down with it.
            log.warning("Could not update presence: %s", exc)

    async def refresh(self) -> None:
        """Re-apply from scratch — used on ready and after a reconnect."""
        self._applied = None
        await self._apply()


def presence(bot: discord.Client) -> Presence:
    """The bot's presence manager, created on first use."""
    manager = getattr(bot, "_presence_manager", None)
    if manager is None:
        manager = Presence(bot)
        bot._presence_manager = manager      # type: ignore[attr-defined]
    return manager

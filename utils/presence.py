"""
utils/presence.py  —  Bot presence (the status line under Magpie's name)
═══════════════════════════════════════════════════════════════
Keeps the bot's Discord activity describing what it's actually doing:

    🎵 playing   →  "Listening to  Never Gonna Give You Up"
    ⛏ idle       →  "Watching  3/20 on the server"
                 →  "Watching  nervous cyclists"
                 →  "Listening to  the dawn chorus"

Idle lines rotate every PRESENCE_ROTATE_MINUTES. The Minecraft player
count joins that rotation while the server is up, so the status line
alternates between jokes and something true rather than pinning itself
to either.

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

import asyncio
import logging
from typing import Optional

import discord

from config import (
    PRESENCE_DEFAULT_TEXT,
    PRESENCE_ENABLED,
    PRESENCE_IDLE_MESSAGES,
    PRESENCE_ROTATE_MINUTES,
)

log = logging.getLogger("bot.presence")

# Discord truncates activity names past 128 characters.
_MAX_NAME = 128

_VERBS = {
    "playing":   discord.ActivityType.playing,
    "watching":  discord.ActivityType.watching,
    "listening": discord.ActivityType.listening,
    "competing": discord.ActivityType.competing,
    "custom":    discord.ActivityType.custom,       # the text alone, no verb
}


def _verb(name: str) -> discord.ActivityType:
    """Map a config verb to an ActivityType, tolerating a typo."""
    resolved = _VERBS.get(name.lower())
    if resolved is None:
        log.warning("Unknown presence verb %r — falling back to 'watching'", name)
        return discord.ActivityType.watching
    return resolved


class Presence:
    """Decides, and applies, the bot's single status line."""

    def __init__(self, bot: discord.Client) -> None:
        self.bot = bot
        self._now_playing: dict[int, str] = {}      # guild_id → track title
        self._mc: Optional[str] = None              # rendered Minecraft summary
        self._applied: Optional[tuple[int, str]] = None
        self._idle_index = 0
        self._rotation: Optional[asyncio.Task] = None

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
            # Reads correctly with or without Discord's "Watching" prefix.
            self._mc = f"{online}{total} players online"
        await self._apply()

    # ── Resolution ───────────────────────────────────────────────────────────

    def _idle_pool(self) -> list[tuple[discord.ActivityType, str]]:
        """Idle lines, with the live player count folded in when there is one."""
        pool: list[tuple[discord.ActivityType, str]] = []
        if self._mc:
            pool.append((discord.ActivityType.watching, self._mc))
        pool.extend((_verb(verb), text) for verb, text in PRESENCE_IDLE_MESSAGES)
        if not pool:
            pool.append((discord.ActivityType.watching, PRESENCE_DEFAULT_TEXT))
        return pool

    def _activity(self) -> tuple[int, str]:
        """(ActivityType, name) for the highest-priority active source."""
        if self._now_playing:
            # Most recently started track wins; dicts keep insertion order.
            title = list(self._now_playing.values())[-1]
            others = len(self._now_playing) - 1
            name = f"{title} (+{others} more)" if others else title
            return int(discord.ActivityType.listening), name[:_MAX_NAME]

        pool = self._idle_pool()
        kind, text = pool[self._idle_index % len(pool)]
        return int(kind), text[:_MAX_NAME]

    async def _apply(self) -> None:
        if not PRESENCE_ENABLED:
            return

        desired = self._activity()
        if desired == self._applied:
            return          # nothing changed — don't spend a rate-limit slot

        kind, name = discord.ActivityType(desired[0]), desired[1]
        if kind is discord.ActivityType.custom:
            activity = discord.CustomActivity(name=name)
        else:
            activity = discord.Activity(type=kind, name=name)

        try:
            await self.bot.change_presence(activity=activity)
            self._applied = desired
            log.debug("Presence → %s %s", kind.name, name)
        except Exception as exc:
            # A failed status line should never take a command, the player or
            # the rotation down with it. A closing gateway socket raises plain
            # connection errors here rather than discord ones.
            log.warning("Could not update presence: %s", exc)

    async def refresh(self) -> None:
        """Re-apply from scratch — used on ready and after a reconnect."""
        self._applied = None
        await self._apply()
        self.start_rotation()

    # ── Idle rotation ────────────────────────────────────────────────────────

    def start_rotation(self) -> None:
        """Begin cycling idle lines. Safe to call repeatedly."""
        if not PRESENCE_ENABLED or PRESENCE_ROTATE_MINUTES <= 0:
            return
        if self._rotation and not self._rotation.done():
            return
        self._rotation = asyncio.create_task(self._rotate())

    def stop_rotation(self) -> None:
        if self._rotation:
            self._rotation.cancel()
            self._rotation = None

    async def _rotate(self) -> None:
        """Advance the idle line on a timer.

        The index advances even while music is playing; _apply() then sees an
        unchanged activity and sends nothing, so the rotation simply resumes
        wherever it got to once the music stops.
        """
        try:
            while True:
                await asyncio.sleep(PRESENCE_ROTATE_MINUTES * 60)
                self._idle_index += 1
                await self._apply()
        except asyncio.CancelledError:
            raise
        except Exception as exc:                      # never let the task die quietly
            log.error("Presence rotation stopped: %s", exc, exc_info=exc)


def presence(bot: discord.Client) -> Presence:
    """The bot's presence manager, created on first use."""
    manager = getattr(bot, "_presence_manager", None)
    if manager is None:
        manager = Presence(bot)
        bot._presence_manager = manager      # type: ignore[attr-defined]
    return manager

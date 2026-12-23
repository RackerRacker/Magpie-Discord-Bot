"""
freegames/cog.py  —  Free game alerts
═══════════════════════════════════════════════════════════════
  • Posts when a full game goes free on Epic or Steam.
  • !freegames  — what's free right now.

Source: gamerpower.com, which is free and needs no key. The first check on a
new database only takes note of what's already free, so setting the bot up
doesn't post a week of old news at once.
═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import datetime
import html
import logging
import re
from dataclasses import dataclass
from typing import Optional

import aiohttp
import discord
from discord.ext import commands, tasks

from config import (
    ANNOUNCE_CHANNEL_ID,
    FREEGAMES_CHANNEL_ID,
    FREEGAMES_CHECK_HOURS,
    FREEGAMES_ENABLED,
)
from utils.embeds import error, free_game, info
from utils.guilds import resolve_destinations
from utils.store import database

log = logging.getLogger("bot.freegames")

FEED_URL = "https://www.gamerpower.com/api/filter?platform=epic-games-store.steam&type=game"
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=20)

# "Bunnyhop (Epic Games) Giveaway" → "Bunnyhop"
_TITLE_NOISE = re.compile(r"\s*(\([^)]*\))?\s*(Key\s+)?Giveaway\s*$", re.IGNORECASE)


@dataclass
class Giveaway:
    id:          int
    title:       str
    url:         str
    description: str
    store:       str
    worth:       str
    ends:        str
    image:       str

    @classmethod
    def from_feed(cls, item: dict) -> "Giveaway":
        title = html.unescape(item["title"])
        description = html.unescape(item.get("description") or "")
        worth = item.get("worth") or "N/A"
        store = "Epic Games" if "Epic" in item.get("platforms", "") else "Steam"
        if "key" in title.lower():
            store += " (key from another site)"
        return cls(
            id=int(item["id"]),
            title=_TITLE_NOISE.sub("", title) or title,
            url=item.get("open_giveaway_url") or item.get("gamerpower_url") or "",
            description=description if len(description) <= 300 else description[:299] + "…",
            store=store,
            worth=worth if worth != "N/A" else "Unknown",
            ends=_end_date(item.get("end_date")),
            image=item.get("image") or "",
        )

    def embed(self) -> discord.Embed:
        return free_game(
            self.title, self.url, self.description, self.store, self.worth, self.ends, self.image
        )


def _end_date(raw: Optional[str]) -> str:
    """The feed gives no timezone, so show the date and not a false hour."""
    try:
        end = datetime.datetime.strptime(raw or "", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return "Not stated"
    return f"{end.day} {end:%B}"


async def fetch_giveaways(session: aiohttp.ClientSession) -> list[Giveaway]:
    async with session.get(FEED_URL, timeout=HTTP_TIMEOUT) as resp:
        resp.raise_for_status()
        payload = await resp.json()
    # With nothing to report the feed sends a status object, not an empty list.
    if not isinstance(payload, list):
        return []
    return [Giveaway.from_feed(item) for item in payload]


class Freegames(commands.Cog):
    """🎁 Free games on Epic and Steam."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.db = database()

    async def cog_load(self) -> None:
        self.session = aiohttp.ClientSession()
        if FREEGAMES_ENABLED:
            self.check_feed.change_interval(hours=FREEGAMES_CHECK_HOURS)
            self.check_feed.start()

    async def cog_unload(self) -> None:
        self.check_feed.cancel()
        await self.session.close()

    @tasks.loop(hours=3)                        # replaced in cog_load from config
    async def check_feed(self) -> None:
        try:
            await self._announce_new()
        except Exception as exc:                # anything escaping ends the loop
            log.error("Free game check failed: %s", exc)

    @check_feed.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()

    async def _announce_new(self) -> None:
        giveaways = await fetch_giveaways(self.session)
        seen = {row["id"] for row in self.db.execute("SELECT id FROM seen_giveaways")}
        if not seen:
            self._mark_seen(giveaways)
            log.info("Free games: noted %d already running", len(giveaways))
            return

        fresh = [g for g in giveaways if g.id not in seen]
        if not fresh:
            return
        channels = resolve_destinations(self.bot, FREEGAMES_CHANNEL_ID or ANNOUNCE_CHANNEL_ID)
        for giveaway in fresh:
            sent = False
            for channel in channels:
                try:
                    await channel.send(embed=giveaway.embed())
                    sent = True
                except Exception as exc:
                    log.error("Could not post '%s' to #%s: %s", giveaway.title, channel, exc)
            if sent:                            # otherwise try again next time
                self._mark_seen([giveaway])

    def _mark_seen(self, giveaways: list[Giveaway]) -> None:
        with self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO seen_giveaways (id) VALUES (?)",
                [(g.id,) for g in giveaways],
            )

    @commands.command(name="freegames", aliases=["free"])
    async def free_games(self, ctx: commands.Context) -> None:
        """What's free on Epic and Steam right now.  Usage: !freegames"""
        async with ctx.typing():
            try:
                giveaways = await fetch_giveaways(self.session)
            except Exception as exc:
                log.error("Free games command failed: %s", exc)
                await ctx.send(embed=error("Free Games Unavailable", "The feed isn't answering."))
                return
        if not giveaways:
            await ctx.send(embed=info("Free Games", "Nothing is free right now."))
            return
        lines = [
            f"**[{g.title}]({g.url})** · {g.store} · until {g.ends}" for g in giveaways[:15]
        ]
        embed = info("Free Games", "\n".join(lines))
        embed.set_footer(text="via GamerPower.com")
        await ctx.send(embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Freegames(bot))

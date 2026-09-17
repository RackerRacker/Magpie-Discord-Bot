"""
cogs/announce.py  —  Daily Announcement Cog
═══════════════════════════════════════════════════════════════
Features:
  • One post a day with the day's weather for each configured city and
    the top headlines for each configured news topic.
  • !announce  — post the brief right now (admin only), for testing or
    when someone missed it.
  • !weather   — just the weather section.
  • !news      — just the headlines.

Data sources (both free, neither needs an API key or signup):
  • Weather — Open-Meteo. Every city is fetched in a single request by
    passing comma-separated coordinates, so the daily post costs one
    call against a 10k/day allowance.
  • News — Google News RSS. Each topic is a search query with a
    "when:1d" recency filter, parsed with the stdlib XML parser.
    It's an unofficial feed: treat a failure as normal and keep the
    rest of the brief working.

Design notes:
  • Scheduling uses discord.ext.tasks with a `time=`, which fires once
    per day in the given timezone and handles DST — no cron needed.
  • ZoneInfo needs a tz database. Linux images ship one; Windows does
    not, hence the tzdata dependency in requirements.txt.
  • The weather and news sections are built independently, so one
    source being down still leaves a useful post.
═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Optional
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord.ext import commands, tasks

from config import (
    ADMIN_ROLE_IDS,
    ANNOUNCE_CHANNEL_ID,
    ANNOUNCE_ENABLED,
    ANNOUNCE_HOUR,
    ANNOUNCE_MINUTE,
    ANNOUNCE_TIMEZONE,
    NEWS_ARTICLES_PER_TOPIC,
    NEWS_TOPICS,
    WEATHER_LOCATIONS,
    WEATHER_UNITS,
)
from utils.embeds import error, info

log = logging.getLogger("bot.announce")

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
GOOGLE_NEWS_URL = "https://news.google.com/rss/search"

# Google News serves a generic page to unknown clients.
_USER_AGENT = "Mozilla/5.0 (compatible; DiscordBot/1.0)"

HTTP_TIMEOUT = aiohttp.ClientTimeout(total=20)

# WMO weather interpretation codes → (emoji, description).
# Open-Meteo reports conditions as these numbers; the full table is at
# https://open-meteo.com/en/docs under "Weather variable documentation".
WMO_CODES: dict[int, tuple[str, str]] = {
    0:  ("☀️", "Clear"),
    1:  ("🌤️", "Mainly clear"),
    2:  ("⛅", "Partly cloudy"),
    3:  ("☁️", "Overcast"),
    45: ("🌫️", "Fog"),
    48: ("🌫️", "Freezing fog"),
    51: ("🌦️", "Light drizzle"),
    53: ("🌦️", "Drizzle"),
    55: ("🌧️", "Heavy drizzle"),
    56: ("🌧️", "Freezing drizzle"),
    57: ("🌧️", "Freezing drizzle"),
    61: ("🌦️", "Light rain"),
    63: ("🌧️", "Rain"),
    65: ("🌧️", "Heavy rain"),
    66: ("🌨️", "Freezing rain"),
    67: ("🌨️", "Freezing rain"),
    71: ("🌨️", "Light snow"),
    73: ("🌨️", "Snow"),
    75: ("❄️", "Heavy snow"),
    77: ("❄️", "Snow grains"),
    80: ("🌦️", "Light showers"),
    81: ("🌧️", "Showers"),
    82: ("⛈️", "Violent showers"),
    85: ("🌨️", "Snow showers"),
    86: ("❄️", "Heavy snow showers"),
    95: ("⛈️", "Thunderstorm"),
    96: ("⛈️", "Thunderstorm with hail"),
    99: ("⛈️", "Thunderstorm with hail"),
}


def _describe(code: Optional[int]) -> tuple[str, str]:
    return WMO_CODES.get(code, ("🌡️", "Unknown"))


# ── Data models ───────────────────────────────────────────────────────────────

@dataclass
class CityForecast:
    name:      str
    code:      Optional[int]
    high:      Optional[float]
    low:       Optional[float]
    rain_odds: Optional[int]
    sunrise:   str
    sunset:    str


@dataclass
class Headline:
    title:  str
    url:    str
    source: str


# ── Fetchers ──────────────────────────────────────────────────────────────────

async def fetch_weather(session: aiohttp.ClientSession) -> list[CityForecast]:
    """One request covering every configured city.

    Open-Meteo accepts comma-separated coordinate lists and returns one
    result block per location, in the order requested.
    """
    if not WEATHER_LOCATIONS:
        return []

    params = {
        "latitude":  ",".join(str(lat) for _, lat, _ in WEATHER_LOCATIONS),
        "longitude": ",".join(str(lon) for _, _, lon in WEATHER_LOCATIONS),
        "daily": ("weather_code,temperature_2m_max,temperature_2m_min,"
                  "precipitation_probability_max,sunrise,sunset"),
        "timezone": ANNOUNCE_TIMEZONE,
        "forecast_days": 1,
        "temperature_unit": WEATHER_UNITS,
    }

    async with session.get(OPEN_METEO_URL, params=params, timeout=HTTP_TIMEOUT) as resp:
        resp.raise_for_status()
        payload = await resp.json()

    # A single location returns an object; several return a list.
    blocks = payload if isinstance(payload, list) else [payload]

    forecasts: list[CityForecast] = []
    for (name, _, _), block in zip(WEATHER_LOCATIONS, blocks):
        daily = block.get("daily") or {}

        def first(key: str):
            values = daily.get(key) or []
            return values[0] if values else None

        forecasts.append(
            CityForecast(
                name=name,
                code=first("weather_code"),
                high=first("temperature_2m_max"),
                low=first("temperature_2m_min"),
                rain_odds=first("precipitation_probability_max"),
                sunrise=(first("sunrise") or "")[-5:],     # "2026-09-16T06:12" → "06:12"
                sunset=(first("sunset") or "")[-5:],
            )
        )
    return forecasts


async def fetch_headlines(
    session: aiohttp.ClientSession, query: str, locale: str, limit: int
) -> list[Headline]:
    """Pull one topic's headlines from Google News RSS."""
    url = f"{GOOGLE_NEWS_URL}?q={urllib.parse.quote(query)}&{locale}"

    async with session.get(
        url, headers={"User-Agent": _USER_AGENT}, timeout=HTTP_TIMEOUT
    ) as resp:
        resp.raise_for_status()
        raw = await resp.read()

    root = ET.fromstring(raw)

    headlines: list[Headline] = []
    for item in root.findall(".//item")[:limit]:
        title = (item.findtext("title") or "").strip()
        source_el = item.find("source")
        source = (source_el.text or "").strip() if source_el is not None else ""
        # Google appends " - Publisher" to every title; drop the duplication.
        if source and title.endswith(f" - {source}"):
            title = title[: -(len(source) + 3)]
        headlines.append(
            Headline(title=title, url=(item.findtext("link") or "").strip(), source=source)
        )
    return headlines


# ── Embed builders ────────────────────────────────────────────────────────────

def _weather_embed(forecasts: list[CityForecast], tz: ZoneInfo) -> discord.Embed:
    unit = "°F" if WEATHER_UNITS == "fahrenheit" else "°C"
    today = datetime.datetime.now(tz).strftime("%A %d %B %Y")

    embed = discord.Embed(
        title="🌏  Weather Today",
        description=today,
        color=0x3498DB,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )

    for city in forecasts:
        emoji, description = _describe(city.code)
        high = f"{city.high:.0f}{unit}" if city.high is not None else "?"
        low = f"{city.low:.0f}{unit}" if city.low is not None else "?"
        rain = f"{city.rain_odds}%" if city.rain_odds is not None else "?"
        embed.add_field(
            name=f"{emoji}  {city.name}",
            value=(
                f"**{low} – {high}** · {description}\n"
                f"Rain {rain} · ☀ {city.sunrise} · 🌇 {city.sunset}"
            ),
            inline=True,
        )

    embed.set_footer(text="Open-Meteo")
    return embed


def _topic_embed(label: str, headlines: list[Headline]) -> discord.Embed:
    """One embed per topic.

    Headlines go in the description, not in fields: Google News redirect
    URLs run to ~450 characters each, and a field caps at 1024, which
    silently truncated a five-story topic down to two.
    """
    if not headlines:
        body = "_No stories found in the last 24 hours._"
    else:
        lines = []
        for i, item in enumerate(headlines, 1):
            title = item.title if len(item.title) <= 110 else item.title[:107] + "…"
            suffix = f" — *{item.source}*" if item.source else ""
            lines.append(f"`{i}.` [{title}]({item.url}){suffix}")
        body = "\n".join(lines)

    return discord.Embed(
        title=label,
        description=body[:4096],
        color=0xE67E22,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )


def _embed_length(embed: discord.Embed) -> int:
    """Characters Discord counts toward its per-message budget."""
    total = len(embed.title or "") + len(embed.description or "")
    total += sum(len(f.name or "") + len(f.value or "") for f in embed.fields)
    if embed.footer and embed.footer.text:
        total += len(embed.footer.text)
    if embed.author and embed.author.name:
        total += len(embed.author.name)
    return total


def pack_embeds(
    embeds: list[discord.Embed], char_limit: int = 5800, per_message: int = 10
) -> list[list[discord.Embed]]:
    """Split embeds into messages Discord will accept.

    A message allows at most 10 embeds and 6000 characters *summed across
    them*. Five topics of five stories is roughly 11k characters of URL, so
    the brief has to span messages. 5800 leaves headroom.
    """
    messages: list[list[discord.Embed]] = []
    current: list[discord.Embed] = []
    running = 0

    for embed in embeds:
        size = _embed_length(embed)
        if current and (running + size > char_limit or len(current) >= per_message):
            messages.append(current)
            current, running = [], 0
        current.append(embed)
        running += size

    if current:
        messages.append(current)
    return messages


# ── Cog ───────────────────────────────────────────────────────────────────────

class Announce(commands.Cog):
    """📢 Daily weather and news brief."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.tz = ZoneInfo(ANNOUNCE_TIMEZONE)
        self._session: Optional[aiohttp.ClientSession] = None

        # tasks.loop's time= is read at decoration time, so the schedule is
        # built here from config instead.
        self.daily_announcement.change_interval(
            time=datetime.time(hour=ANNOUNCE_HOUR, minute=ANNOUNCE_MINUTE, tzinfo=self.tz)
        )
        if ANNOUNCE_ENABLED:
            self.daily_announcement.start()
        else:
            log.info("Daily announcement disabled (ANNOUNCE_ENABLED=false)")

    async def cog_load(self) -> None:
        self._session = aiohttp.ClientSession()

    async def cog_unload(self) -> None:
        self.daily_announcement.cancel()
        if self._session:
            await self._session.close()

    # ── Destination ──────────────────────────────────────────────────────────

    @staticmethod
    def _can_post(channel: discord.TextChannel) -> bool:
        perms = channel.permissions_for(channel.guild.me)
        # Embed Links matters as much as Send Messages: without it the brief
        # posts as an empty message.
        return perms.send_messages and perms.embed_links

    def resolve_destinations(self) -> list[discord.TextChannel]:
        """Where the daily brief goes.

        With ANNOUNCE_CHANNEL_ID set, that channel and nothing else. With it
        left at 0, each guild's default (system) channel, falling back to the
        first text channel the bot can actually post in.
        """
        if ANNOUNCE_CHANNEL_ID:
            channel = self.bot.get_channel(ANNOUNCE_CHANNEL_ID)
            if channel is None:
                log.error(
                    "Announcement channel %s not found — check ANNOUNCE_CHANNEL_ID",
                    ANNOUNCE_CHANNEL_ID,
                )
                return []
            return [channel]

        destinations: list[discord.TextChannel] = []
        for guild in self.bot.guilds:
            channel = guild.system_channel
            if channel is None or not self._can_post(channel):
                channel = next(
                    (c for c in guild.text_channels if self._can_post(c)), None
                )
            if channel is None:
                log.warning("No postable channel found in guild %s", guild.name)
                continue
            destinations.append(channel)
        return destinations

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    # ── Section builders ─────────────────────────────────────────────────────

    async def build_weather(self) -> discord.Embed:
        forecasts = await fetch_weather(self.session)
        if not forecasts:
            return error("Weather Unavailable", "No cities are configured.")
        return _weather_embed(forecasts, self.tz)

    async def build_news(self) -> list[discord.Embed]:
        """Fetch every topic concurrently; a failed topic stays empty."""
        async def one(label: str, query: str, locale: str) -> tuple[str, list[Headline]]:
            try:
                return label, await fetch_headlines(
                    self.session, query, locale, NEWS_ARTICLES_PER_TOPIC
                )
            except Exception as exc:
                log.error("News fetch failed for %s: %s", label, exc)
                return label, []

        results = await asyncio.gather(
            *(one(label, query, locale) for label, (query, locale) in NEWS_TOPICS.items())
        )
        embeds = [_topic_embed(label, headlines) for label, headlines in results]
        if embeds:
            embeds[-1].set_footer(text="Google News")
        return embeds

    async def build_brief(self) -> list[discord.Embed]:
        """Both sections, each independent of the other's failure."""
        embeds: list[discord.Embed] = []

        try:
            embeds.append(await self.build_weather())
        except Exception as exc:
            log.error("Weather section failed: %s", exc)
            embeds.append(error("Weather Unavailable", str(exc)[:200]))

        try:
            embeds.extend(await self.build_news())
        except Exception as exc:
            log.error("News section failed: %s", exc)
            embeds.append(error("News Unavailable", str(exc)[:200]))

        return embeds

    async def send_brief(self, destination: discord.abc.Messageable) -> int:
        """Post the brief, split across as many messages as Discord needs."""
        embeds = await self.build_brief()
        messages = pack_embeds(embeds)
        for batch in messages:
            await destination.send(embeds=batch)
        return len(messages)

    # ── Scheduled post ───────────────────────────────────────────────────────

    @tasks.loop(time=datetime.time(hour=7))     # replaced in __init__ from config
    async def daily_announcement(self) -> None:
        destinations = self.resolve_destinations()
        if not destinations:
            log.error("Daily announcement has nowhere to post")
            return

        for channel in destinations:
            try:
                sent = await self.send_brief(channel)
                log.info(
                    "Posted daily announcement to #%s (%d message(s))",
                    getattr(channel, "name", channel.id), sent,
                )
            except discord.HTTPException as exc:
                log.error("Could not post to #%s: %s", getattr(channel, "name", channel.id), exc)

    @daily_announcement.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()

    @daily_announcement.error
    async def _on_error(self, exc: BaseException) -> None:
        # Without this the loop dies silently on an unhandled error.
        log.error("Daily announcement loop errored: %s", exc, exc_info=exc)

    # ── Commands ─────────────────────────────────────────────────────────────

    @commands.command(name="announce", aliases=["brief"])
    @commands.has_any_role(*ADMIN_ROLE_IDS)
    async def announce_now(self, ctx: commands.Context) -> None:
        """Post the daily brief right now.  Usage: !announce"""
        async with ctx.typing():
            await self.send_brief(ctx.channel)

    @commands.command(name="weather", aliases=["forecast"])
    async def weather_now(self, ctx: commands.Context) -> None:
        """Today's weather for the configured cities.  Usage: !weather"""
        async with ctx.typing():
            try:
                embed = await self.build_weather()
            except Exception as exc:
                log.error("Weather command failed: %s", exc)
                embed = error("Weather Unavailable", str(exc)[:200])
        await ctx.send(embed=embed)

    @commands.command(name="news", aliases=["headlines"])
    async def news_now(self, ctx: commands.Context) -> None:
        """Today's headlines for the configured topics.  Usage: !news"""
        async with ctx.typing():
            embeds = await self.build_news()
        for batch in pack_embeds(embeds):
            await ctx.send(embeds=batch)

    @commands.command(name="nextbrief")
    async def next_brief(self, ctx: commands.Context) -> None:
        """When the next daily announcement is due.  Usage: !nextbrief"""
        if not self.daily_announcement.is_running():
            await ctx.send(embed=info(
                "Daily Brief Off",
                "Not scheduled — set `ANNOUNCE_CHANNEL_ID` in config to enable it.",
            ))
            return

        nxt = self.daily_announcement.next_iteration
        when = nxt.astimezone(self.tz).strftime("%A %d %B, %H:%M %Z") if nxt else "unknown"

        destinations = self.resolve_destinations()
        where = ", ".join(f"#{c.name}" for c in destinations) if destinations else "nowhere"
        await ctx.send(embed=info("Next Daily Brief", f"{when}\nPosting to {where}"))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Announce(bot))

"""
cogs/music.py  —  Music Cog
═══════════════════════════════════════════════════════════════
Features:
  • !play <url|search>  — Add a song to the queue (YouTube via yt-dlp)
  • !playlist <url>     — Queue a whole playlist/album (YouTube or Spotify)
  • !shuffle            — Shuffle the pending queue
  • !skip               — Skip the current song
  • !stop               — Stop playback and clear the queue
  • !pause / !resume    — Pause/resume playback
  • !queue              — Display the current queue
  • !volume <0-100>     — Adjust the volume
  • !nowplaying         — Show the currently playing track
  • !leave              — Disconnect the bot from voice
  • Button-based player — Persistent controls on the Now Playing message
    (pause/resume, skip, loop, stop, view queue, shuffle, add a song or
    playlist via modal)
  • "Queue this" context menu — Right-click any message to queue a link in it

Design notes:
  • Each Discord guild gets its own GuildMusicState instance so
    queues are fully isolated across multiple servers.
  • yt-dlp is used for audio extraction (no Lavalink server needed).
    If you later want Lavalink, swap in wavelink — the command API
    surface can stay almost identical.
  • Auto-cleanup deletes command invocation messages after CLEANUP_DELAY
    seconds (configurable in config.py).
  • Playlists are queued *lazily*: only the track title/duration is read
    up front, and the stream URL is resolved right before the track
    plays (with the next one prefetched during playback). Resolving 100
    stream URLs eagerly would take minutes and most of them would expire
    before the queue reached them.
  • Spotify never streams its own audio — the API is only used to read a
    playlist's track list, and each track is then matched on YouTube.
    Without SPOTIFY_CLIENT_ID/SECRET the rest of the cog works fine.
  • The MusicControls view is registered once as a persistent view
    (see main.py's setup_hook) so buttons keep working across bot
    restarts. Because of that, its callbacks read interaction.guild_id
    rather than capturing a guild id at construction time.
═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import random
import re
import socket
import time
from collections import deque
from dataclasses import dataclass, field
from itertools import islice
from typing import Optional
from urllib.parse import parse_qs, urlparse

import aiohttp
import discord
import yt_dlp
from discord import app_commands
from discord.ext import commands

from config import (
    CLEANUP_DELAY,
    DEFAULT_VOLUME,
    PLAYLIST_MAX_TRACKS,
    QUEUE_MAX_SIZE,
    SPOTIFY_CLIENT_ID,
    SPOTIFY_CLIENT_SECRET,
    SPOTIFY_ENABLED,
    VOICE_TIMEOUT,
)

try:                                     # Optional — only needed for Spotify links
    import spotipy
    from spotipy.cache_handler import MemoryCacheHandler
    from spotipy.oauth2 import SpotifyClientCredentials
except ImportError:                      # pragma: no cover - optional dependency
    spotipy = None
    SpotifyClientCredentials = None
    MemoryCacheHandler = None
from utils.embeds import error, info, music_now_playing, music_queued, success, warning
from utils.presence import presence

log = logging.getLogger("bot.music")

# ── yt-dlp options ────────────────────────────────────────────────────────────
YTDL_FORMAT_OPTIONS: dict = {
    "format": "bestaudio/best",
    "outtmpl": "%(extractor)s-%(id)s-%(title)s.%(ext)s",
    "restrictfilenames": True,
    "noplaylist": True,
    "nocheckcertificate": True,
    "ignoreerrors": False,
    "logtostderr": False,
    "quiet": True,
    "no_warnings": True,
    "default_search": "auto",
    "source_address": "0.0.0.0",
    "cookiesfrombrowser": None,      # Set to ("chrome",) etc. if age-gating is an issue
    # Real media sites only. The "generic" extractor fetches any address it's
    # given and follows redirects, which would let a member point the bot at
    # devices on its own network. See also _require_public_link.
    "allowed_extractors": ["default", "-generic"],
}

FFMPEG_OPTIONS: dict = {
    "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn",
}

ytdl = yt_dlp.YoutubeDL(YTDL_FORMAT_OPTIONS)

# Playlist enumeration uses a second option set: playlists are allowed, and
# "extract_flat" makes yt-dlp list entries without hitting every video page
# (a 100-track playlist resolves in about a second instead of minutes).
YTDL_PLAYLIST_OPTIONS: dict = {
    **YTDL_FORMAT_OPTIONS,
    "noplaylist":   False,
    "extract_flat": "in_playlist",
    "ignoreerrors": True,             # skip private/deleted entries instead of failing
    "playlistend":  PLAYLIST_MAX_TRACKS,
}

# Crude URL matcher used by the "Queue this" context menu command to pull a
# link out of an arbitrary message.
_URL_RE = re.compile(r"https?://\S+")

# open.spotify.com/playlist/<id>, /album/<id>, /track/<id> (with optional
# /intl-xx/ locale segment) as well as the spotify:playlist:<id> URI form.
_SPOTIFY_RE = re.compile(
    r"(?:https?://open\.spotify\.com/(?:intl-[\w-]+/)?|spotify:)"
    r"(playlist|album|track)[/:]([A-Za-z0-9]+)"
)

# A track that ends sooner than this didn't really play: its stream is dead.
_MIN_PLAY_SECONDS = 5

# Longest wait for a new stream link to start working (YouTube needs about 5s).
_MAX_LINK_WAIT = 15

_spotify_client: "Optional[spotipy.Spotify]" = None


def _get_spotify() -> "Optional[spotipy.Spotify]":
    """Lazily build the Spotify client, or return None if it's unavailable.

    Client-credentials flow: app-level auth only, so it can read public
    playlists/albums but never touches a user account.
    """
    global _spotify_client
    if _spotify_client is not None:
        return _spotify_client
    if spotipy is None or not SPOTIFY_ENABLED:
        return None
    _spotify_client = spotipy.Spotify(
        client_credentials_manager=SpotifyClientCredentials(
            client_id=SPOTIFY_CLIENT_ID,
            client_secret=SPOTIFY_CLIENT_SECRET,
            # Keep the access token in memory. By default spotipy writes it to
            # a .cache file in the working directory, which is a bearer token
            # sitting in the repo root (and baked into the Docker image).
            cache_handler=MemoryCacheHandler(),
        ),
        requests_timeout=10,
    )
    return _spotify_client


# ── Data models ───────────────────────────────────────────────────────────────

@dataclass
class Track:
    """Holds metadata for a single queued track.

    Tracks queued from a playlist start out *unresolved*: `url` is empty
    and `query` holds the search term or page URL to resolve later. See
    `_resolve_track`.
    """
    title:     str
    url:       str                    # stream URL ("" until resolved)
    webpage:   str                    # original webpage URL
    duration:  str                    # human-readable (e.g. "3:45")
    thumbnail: str
    requester: discord.Member
    query:     Optional[str] = None   # lookup term for unresolved tracks
    seconds:   Optional[int] = None   # length, when known
    ready_at:  float = 0.0            # Unix time the stream link starts working
    # Guards against the prefetcher and the player resolving the same
    # track at once when a song ends mid-prefetch.
    _lock:     asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)

    @property
    def resolved(self) -> bool:
        return bool(self.url)


@dataclass
class GuildMusicState:
    """Isolated per-guild playback state."""
    queue:               deque[Track]      = field(default_factory=deque)
    current:             Optional[Track]   = None
    voice_client:        Optional[discord.VoiceClient] = None
    volume:              float             = DEFAULT_VOLUME / 100
    is_looping:          bool              = False
    skip_requested:      bool              = False   # a skip overrides looping once
    # Bumped by !stop and !leave. A lookup that started under an older number
    # belongs to a session someone has since ended, so its result is dropped.
    session:             int               = 0
    pending_lookups:     int               = 0       # holds off the idle disconnect
    started_at:          float             = 0.0     # time.monotonic() of the last start
    dead_loops:          int               = 0       # loop replays that ended at once
    now_playing_channel: Optional[discord.abc.Messageable] = None
    now_playing_message: Optional[discord.Message] = None
    _timeout_task:       Optional[asyncio.Task] = field(default=None, repr=False)
    # Serialises _advance so two near-simultaneous !play commands can't
    # both decide the player is idle and start a track each.
    _advance_lock:       asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


# ── Helper: render the queue ─────────────────────────────────────────────────

def _track_label(track: Track) -> str:
    """Linked title and duration, bounded so one odd track can't fill the embed."""
    title = track.title if len(track.title) <= 90 else track.title[:89] + "…"
    linked = f"[{title}]({track.webpage})" if len(track.webpage) <= 200 else title
    return f"{linked} — {track.duration}"


def _queue_description(state: GuildMusicState, limit: int = 15) -> str:
    """The !queue listing.

    This goes in the embed description (4096 characters) because a field
    holds only 1024, which about nine linked tracks overrun.
    """
    lines: list[str] = []
    if state.current:
        lines += ["**▶  Now Playing**", _track_label(state.current), ""]
    if state.queue:
        lines.append("**Up Next**")

    length = sum(len(line) + 1 for line in lines)
    shown = 0
    for track in islice(state.queue, limit):
        line = f"`{shown + 1}.` {_track_label(track)} — {track.requester.mention}"
        if length + len(line) + 1 > 4000:      # leaves room for the "more" line
            break
        lines.append(line)
        length += len(line) + 1
        shown += 1

    if len(state.queue) > shown:
        lines.append(f"… and {len(state.queue) - shown} more")
    return "\n".join(lines)


# ── Helper: resolve a URL or search term into a Track ────────────────────────

def _format_duration(seconds: Optional[int]) -> str:
    if not seconds:
        return "Live / Unknown"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _track_from_data(data: dict, query: str, requester: discord.Member) -> Track:
    """Build a fully-resolved Track out of a yt-dlp info dict."""
    return Track(
        title=data.get("title", "Unknown"),
        url=data.get("url") or data.get("formats", [{}])[0].get("url", ""),
        webpage=data.get("webpage_url", query),
        duration=_format_duration(data.get("duration")),
        thumbnail=data.get("thumbnail", ""),
        requester=requester,
        seconds=int(data["duration"]) if data.get("duration") else None,
        ready_at=data.get("available_at") or 0.0,
    )


async def _extract_track(query: str, requester: discord.Member) -> Track:
    """Run yt-dlp in a thread-pool to avoid blocking the event loop."""
    loop = asyncio.get_event_loop()

    def _do_extract():
        # Prefix bare strings with ytsearch: so yt-dlp treats them as searches
        search = query if query.startswith("http") else f"ytsearch:{query}"
        info_dict = ytdl.extract_info(search, download=False)
        if "entries" in info_dict:              # search result list
            info_dict = info_dict["entries"][0]
        return info_dict

    data = await loop.run_in_executor(None, _do_extract)
    return _track_from_data(data, query, requester)


async def _resolve_track(track: Track) -> None:
    """Fill in the stream URL of a lazily-queued playlist track, in place.

    Mutates rather than replaces the Track so the object already sitting
    in the queue (or in state.current) stays valid.
    """
    async with track._lock:
        if track.resolved or not track.query:
            return
        fresh = await _extract_track(track.query, track.requester)
        track.url       = fresh.url
        track.ready_at  = fresh.ready_at
        track.title     = fresh.title or track.title
        track.webpage   = fresh.webpage
        track.thumbnail = fresh.thumbnail or track.thumbnail
        if fresh.duration != "Live / Unknown":
            track.duration = fresh.duration
            track.seconds  = fresh.seconds
        track.query = None


# -- Playlist sources --------------------------------------------------------

def _is_playlist_url(query: str) -> bool:
    """True for links !play should expand into a whole playlist by itself.

    A watch URL that merely *carries* a list (.../watch?v=X&list=Y) plays
    just that video - that's what someone sharing a single song from a
    playlist expects. `!playlist` forces the full list either way.
    """
    if not query.startswith("http"):
        return False
    if _SPOTIFY_RE.search(query):
        return True
    parsed = urlparse(query)
    # A youtu.be short link, short or livestream names one video in its path.
    if parsed.hostname == "youtu.be" or parsed.path.startswith(("/shorts/", "/live/", "/embed/")):
        return False
    if "/playlist" in parsed.path or "/album/" in parsed.path or "/sets/" in parsed.path:
        return True
    params = parse_qs(parsed.query)
    return "list" in params and "v" not in params


async def _extract_playlist(
    url: str, requester: discord.Member, limit: int
) -> tuple[Optional[str], list[Track]]:
    """Enumerate a yt-dlp-supported playlist into unresolved Tracks."""
    loop = asyncio.get_event_loop()

    def _do_extract():
        options = {**YTDL_PLAYLIST_OPTIONS, "playlistend": limit}
        with yt_dlp.YoutubeDL(options) as downloader:
            return downloader.extract_info(url, download=False)

    data = await loop.run_in_executor(None, _do_extract)
    if not data:
        raise RuntimeError("Couldn't read anything from that link.")

    entries = [entry for entry in (data.get("entries") or []) if entry]
    if not entries:                       # a plain video after all
        return None, [_track_from_data(data, url, requester)]

    tracks: list[Track] = []
    for entry in entries[:limit]:
        page = entry.get("url") or entry.get("webpage_url") or ""
        if not page and entry.get("id"):
            page = f"https://www.youtube.com/watch?v={entry['id']}"
        if not page:
            continue
        tracks.append(
            Track(
                title=entry.get("title") or "Unknown",
                url="",                   # resolved just before playback
                webpage=page,
                duration=_format_duration(entry.get("duration")),
                thumbnail=entry.get("thumbnail") or "",
                requester=requester,
                query=page,
            )
        )

    return data.get("title") or "Playlist", tracks


def _spotify_track_fields(item: dict) -> tuple[str, str, Optional[int]]:
    """(youtube search query, display title, duration in seconds)."""
    name    = item.get("name") or "Unknown"
    artists = ", ".join(a["name"] for a in item.get("artists") or [] if a.get("name"))
    label   = f"{artists} - {name}" if artists else name
    query   = f"{artists} {name}".strip() or name
    ms      = item.get("duration_ms") or 0
    return query, label, (ms // 1000) or None


async def _extract_spotify(
    url: str, requester: discord.Member, limit: int
) -> tuple[Optional[str], list[Track]]:
    """Read a Spotify playlist/album/track list and turn it into Tracks.

    Spotify's own audio can't be streamed by a bot, so every entry is
    queued as an unresolved YouTube search ("artist title") instead.
    """
    match = _SPOTIFY_RE.search(url)
    if not match:
        raise RuntimeError("That doesn't look like a Spotify link.")

    client = _get_spotify()
    if client is None:
        if spotipy is None:
            raise RuntimeError(
                "Spotify support needs the `spotipy` package - run `pip install spotipy`."
            )
        raise RuntimeError(
            "Spotify links aren't configured - set SPOTIFY_CLIENT_ID and "
            "SPOTIFY_CLIENT_SECRET (free, from developer.spotify.com/dashboard)."
        )

    kind, spotify_id = match.group(1), match.group(2)
    loop = asyncio.get_event_loop()

    def _do_fetch() -> tuple[Optional[str], list[dict]]:
        if kind == "track":
            return None, [client.track(spotify_id)]

        items: list[dict] = []
        if kind == "playlist":
            name = client.playlist(spotify_id, fields="name").get("name") or "Spotify playlist"
            page = client.playlist_items(
                spotify_id, limit=min(100, limit), additional_types=("track",)
            )
            while page:
                for row in page.get("items") or []:
                    entry = row.get("track")
                    if entry and entry.get("type") == "track":
                        items.append(entry)
                if len(items) >= limit or not page.get("next"):
                    break
                page = client.next(page)
        else:                                    # album
            name = client.album(spotify_id).get("name") or "Spotify album"
            page = client.album_tracks(spotify_id, limit=min(50, limit))
            while page:
                items.extend(row for row in (page.get("items") or []) if row)
                if len(items) >= limit or not page.get("next"):
                    break
                page = client.next(page)
        return name, items[:limit]

    try:
        name, raw_items = await loop.run_in_executor(None, _do_fetch)
    except Exception as exc:
        # spotipy raises SpotifyException, but it's an optional import here,
        # so identify the failure by its http_status attribute instead.
        status = getattr(exc, "http_status", None)
        if status in (401, 403):
            raise RuntimeError(
                "Spotify won't share this playlist's track list with the bot — its API "
                "restricts playlist contents to apps with extended access. Album and "
                "track links work, and YouTube playlists work fully."
            ) from exc
        if status == 404:
            raise RuntimeError(
                "Spotify won't share that playlist — its own editorial playlists (the "
                "`37i9…` ones) are off-limits to apps. Try an album link, or the same "
                "playlist on YouTube."
            ) from exc
        raise

    tracks: list[Track] = []
    for item in raw_items:
        if not item:
            continue
        query, label, seconds = _spotify_track_fields(item)
        tracks.append(
            Track(
                title=label,
                url="",
                webpage=(item.get("external_urls") or {}).get("spotify", url),
                duration=_format_duration(seconds),
                thumbnail="",
                requester=requester,
                query=query,
            )
        )

    if not tracks:
        raise RuntimeError("That Spotify link has no playable tracks.")
    return name, tracks


async def _require_public_link(url: str) -> None:
    """Refuse links that lead into the network the bot runs on."""
    try:
        host = urlparse(url).hostname
        if not host:
            raise ValueError("no host")
        found = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, ValueError) as exc:
        raise RuntimeError("That link doesn't lead anywhere.") from exc
    # split("%"): IPv6 link-local addresses can carry a "%eth0" suffix.
    if not all(ipaddress.ip_address(info[4][0].split("%")[0]).is_global for info in found):
        raise RuntimeError("That link isn't a public website.")


async def _expand_short_link(url: str) -> str:
    """Follow SoundCloud's phone share links, which yt-dlp can't read itself."""
    if urlparse(url).hostname != "on.soundcloud.com":
        return url
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.get(url, allow_redirects=False) as resp:
            target = resp.headers.get("Location", "")
    if urlparse(target).hostname not in ("soundcloud.com", "m.soundcloud.com"):
        raise RuntimeError("That SoundCloud link doesn't lead to a song.")
    return target


async def _collect_tracks(
    query: str,
    requester: discord.Member,
    *,
    force_playlist: bool = False,
    limit: int = PLAYLIST_MAX_TRACKS,
) -> tuple[Optional[str], list[Track]]:
    """Resolve any user input into (playlist name or None, tracks).

    The name is None for a single song, which is how callers choose
    between the "queued" and the "added N tracks" response.
    """
    if _SPOTIFY_RE.search(query):
        return await _extract_spotify(query, requester, limit)
    if not query.startswith("http"):          # search words, even after !playlist
        return None, [await _extract_track(query, requester)]
    await _require_public_link(query)
    query = await _expand_short_link(query)
    if force_playlist or _is_playlist_url(query):
        return await _extract_playlist(query, requester, limit)
    return None, [await _extract_track(query, requester)]


# ── Queueing results ─────────────────────────────────────────────────────────

class QueueError(Exception):
    """A request that can't be queued, worded for the person who made it."""

    def __init__(self, title: str, message: str) -> None:
        super().__init__(message)
        self.title = title


@dataclass
class Queued:
    """What Music.queue_request did, for each front end to describe."""
    name:       Optional[str]      # playlist name, None for a single song
    tracks:     list[Track]
    added:      int
    dropped:    int
    position:   int                # queue position of the last track added
    starts_now: bool               # nothing was playing or waiting before it

    def summary(self) -> str:
        """One line for the button and right-click replies."""
        if self.name is None:
            title = self.tracks[0].title
            if self.starts_now:
                return f"Now playing **{title}**."
            return f"Queued **{title}** (position #{self.position})."
        reply = f"Queued **{self.added}** track{'s' if self.added != 1 else ''} from **{self.name}**."
        return reply + (f" ({self.dropped} didn't fit.)" if self.dropped else "")


# ── Button-based player controls ──────────────────────────────────────────────

class AddSongModal(discord.ui.Modal, title="Add a song"):
    """Modal opened by the ➕ button so people can queue a song without
    leaving the voice channel or typing a command.

    A playlist or album link pasted here is expanded the same way
    !play would expand it."""

    query: discord.ui.TextInput = discord.ui.TextInput(
        label="Song, playlist or album URL",
        placeholder="Never gonna give you up",
        max_length=200,
    )

    def __init__(self, cog: "Music") -> None:
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)

        await _queue_from_interaction(self.cog, interaction, str(self.query))


class MusicControls(discord.ui.View):
    """Persistent playback controls attached to the Now Playing message.

    Registered once via bot.add_view(MusicControls(music_cog)) in
    main.py's setup_hook so it keeps responding after a bot restart.
    Callbacks read interaction.guild_id rather than a captured guild id,
    since a single persistent view instance serves every guild.
    """

    def __init__(self, cog: "Music") -> None:
        super().__init__(timeout=None)
        self.cog = cog

    async def _state(self, interaction: discord.Interaction) -> GuildMusicState:
        return self.cog._get_state(interaction.guild_id)

    async def _guard(self, interaction: discord.Interaction) -> bool:
        """Only let people in the bot's voice channel control playback."""
        problem = self.cog._control_problem(interaction.guild_id, interaction.user)
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return False
        return True

    async def _refresh(self, interaction: discord.Interaction) -> None:
        """Re-render the embed (pause icon, loop state) in place."""
        state = await self._state(interaction)
        if state.current:
            embed = music_now_playing(
                state.current.title, state.current.webpage,
                state.current.duration, state.current.requester,
                state.current.thumbnail,
            )
            await interaction.response.edit_message(embed=embed, view=self.cog._controls(state))
        else:
            await interaction.response.edit_message(
                embed=info("Queue Empty", "Nothing left to play."), view=None
            )

    # ── Row 0 — playback transport ────────────────────────────────────────────

    @discord.ui.button(emoji="⏸️", style=discord.ButtonStyle.primary, custom_id="music:pause", row=0)
    async def pause_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard(interaction):
            return
        state = await self._state(interaction)
        if state.voice_client.is_playing():
            state.voice_client.pause()
        elif state.voice_client.is_paused():
            state.voice_client.resume()
        await self._refresh(interaction)

    @discord.ui.button(emoji="⏭️", style=discord.ButtonStyle.secondary, custom_id="music:skip", row=0)
    async def skip_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard(interaction):
            return
        skipped = self.cog._skip(interaction.guild_id)
        await interaction.response.send_message(
            "Skipped." if skipped else "Nothing is playing.", ephemeral=True, delete_after=3
        )

    @discord.ui.button(emoji="🔁", style=discord.ButtonStyle.secondary, custom_id="music:loop", row=0)
    async def loop_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard(interaction):
            return
        state = await self._state(interaction)
        state.is_looping = not state.is_looping
        await self._refresh(interaction)

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, custom_id="music:stop", row=0)
    async def stop_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard(interaction):
            return
        await self.cog._stop(interaction.guild_id)
        await interaction.response.edit_message(
            embed=success("Stopped", "Playback stopped and queue cleared."), view=None
        )

    @discord.ui.button(emoji="📋", style=discord.ButtonStyle.secondary, custom_id="music:queue", row=0)
    async def queue_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        state = await self._state(interaction)
        if not state.queue:
            await interaction.response.send_message("Queue is empty.", ephemeral=True, delete_after=5)
            return
        # deque doesn't support slicing, hence islice.
        lines = [
            f"`{i}.` {t.title} — {t.requester.mention}"
            for i, t in enumerate(islice(state.queue, 10), 1)
        ]
        if len(state.queue) > 10:
            lines.append(f"… and {len(state.queue) - 10} more")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    # ── Row 1 — add songs ─────────────────────────────────────────────────────

    @discord.ui.button(emoji="➕", label="Add song", style=discord.ButtonStyle.secondary, custom_id="music:add", row=1)
    async def add_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(AddSongModal(self.cog))

    @discord.ui.button(emoji="🔀", label="Shuffle", style=discord.ButtonStyle.secondary, custom_id="music:shuffle", row=1)
    async def shuffle_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard(interaction):
            return
        shuffled = self.cog._shuffle(interaction.guild_id)
        if not shuffled:
            await interaction.response.send_message(
                "Not enough tracks queued to shuffle.", ephemeral=True, delete_after=5
            )
            return
        await interaction.response.send_message(
            f"🔀 Shuffled **{shuffled}** tracks.", ephemeral=True, delete_after=5
        )


# ── Cog ───────────────────────────────────────────────────────────────────────

class Music(commands.Cog):
    """🎵 Music commands powered by yt-dlp."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot   = bot
        self._states: dict[int, GuildMusicState] = {}   # guild_id → state

    async def cog_load(self) -> None:
        # Register the "Queue this" message context menu command.
        self.bot.tree.add_command(self._queue_this_ctx)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self._queue_this_ctx.name, type=self._queue_this_ctx.type)

    async def cog_check(self, ctx: commands.Context) -> bool:
        if ctx.guild is None:
            raise commands.NoPrivateMessage()
        return True

    # ── State helpers ─────────────────────────────────────────────────────────

    def _get_state(self, guild_id: int) -> GuildMusicState:
        if guild_id not in self._states:
            self._states[guild_id] = GuildMusicState()
        return self._states[guild_id]

    # ── Playback core ─────────────────────────────────────────────────────────

    def _play_next(self, guild_id: int) -> None:
        """Called as an after-play callback; runs in the voice thread.

        Playlist tracks may still need their stream URL looked up, which
        is async, so the actual work happens in `_advance` on the bot's
        event loop.
        """
        state = self._get_state(guild_id)
        if state.is_looping and state.current and not state.skip_requested:
            self._requeue_loop(state)
        state.skip_requested = False
        asyncio.run_coroutine_threadsafe(self._advance(guild_id), self.bot.loop)

    def _requeue_loop(self, state: GuildMusicState) -> None:
        """Put the looping track back, unless its stream is dead.

        A stream that ends straight away has usually expired, so the first
        time that happens it's looked up again. If the new one dies too, the
        loop gives up rather than restarting forever.
        """
        track = state.current
        expected = min(_MIN_PLAY_SECONDS, track.seconds or _MIN_PLAY_SECONDS)
        # The margin keeps a genuine 2-second clip from looking like a failure.
        if time.monotonic() - state.started_at >= expected * 0.8:
            state.dead_loops = 0
        else:
            state.dead_loops += 1
            if state.dead_loops > 1:
                log.warning("Loop stopped: '%s' won't play", track.title)
                state.dead_loops = 0
                state.is_looping = False
                return
            track.url, track.query = "", track.webpage
        state.queue.appendleft(track)

    def _end_session(self, state: GuildMusicState) -> None:
        """Forget everything queued, playing, or still being looked up."""
        state.session += 1
        state.queue.clear()
        state.current        = None
        state.is_looping     = False
        state.skip_requested = False
        state.dead_loops     = 0

    async def _stop(self, guild_id: int) -> None:
        state = self._get_state(guild_id)
        self._end_session(state)
        if state.voice_client:
            state.voice_client.stop()
        await presence(self.bot).clear_music(guild_id)
        await self._schedule_timeout(guild_id)

    def _shuffle(self, guild_id: int) -> int:
        """Shuffle the pending queue. Returns its length, 0 if too short."""
        state = self._get_state(guild_id)
        if len(state.queue) < 2:
            return 0
        pending = list(state.queue)
        random.shuffle(pending)
        state.queue = deque(pending)
        self._prefetch_next(guild_id)
        return len(pending)

    def _control_problem(self, guild_id: int, member: discord.abc.User) -> Optional[str]:
        """Why this person can't control playback, or None if they can.

        Applies to the buttons and the typed commands alike. When nobody is
        listening there's nobody to disturb, so anyone may take over.
        """
        vc = self._get_state(guild_id).voice_client
        if not vc:
            return "Nothing is playing."
        voice = getattr(member, "voice", None)
        if voice and voice.channel == vc.channel:
            return None
        if any(not listener.bot for listener in vc.channel.members):
            return "Join the voice channel to control playback."
        return None

    def _controls(self, state: GuildMusicState) -> MusicControls:
        """Player buttons drawn to match the current pause and loop state."""
        view = MusicControls(self)
        if state.voice_client and state.voice_client.is_paused():
            view.pause_btn.emoji = "▶️"
        if state.is_looping:
            view.loop_btn.style = discord.ButtonStyle.success
        return view

    async def _notify(self, state: GuildMusicState, embed: discord.Embed) -> None:
        """Post a short-lived notice; failing to must not stall the player."""
        if not state.now_playing_channel:
            return
        try:
            await state.now_playing_channel.send(embed=embed, delete_after=15)
        except discord.HTTPException as exc:
            log.warning("Could not post player notice: %s", exc)

    def _skip(self, guild_id: int) -> Optional[Track]:
        """End the current track, playing or paused. Returns it, or None.

        Stopping the player triggers _play_next via the after-callback.
        """
        state = self._get_state(guild_id)
        vc = state.voice_client
        if not state.current or not vc or not (vc.is_playing() or vc.is_paused()):
            return None
        skipped = state.current
        state.skip_requested = True
        vc.stop()
        return skipped

    async def _advance(self, guild_id: int) -> None:
        """Pop the next playable track, resolving it first if needed."""
        state = self._get_state(guild_id)

        async with state._advance_lock:
            # Resolving a track awaits, so another caller may have started
            # playback while this one was waiting for the lock.
            vc = state.voice_client
            if vc and (vc.is_playing() or vc.is_paused()):
                return

            while state.queue:
                track = state.queue.popleft()
                session = state.session
                # Claimed before the wait below, so a second !play in the
                # meantime knows it's joining a queue.
                state.current = track
                try:
                    await _resolve_track(track)
                    # YouTube answers 403 to a link used too soon after it's made.
                    wait = min(track.ready_at - time.time(), _MAX_LINK_WAIT)
                    if wait > 0:
                        await asyncio.sleep(wait)
                except Exception as exc:
                    log.error("Could not resolve '%s': %s", track.title, exc)

                if state.session != session:
                    # !stop or !leave during the lookup. The queue now holds
                    # only what was added since, so carry on with that.
                    continue

                if not track.resolved:
                    # Dead link / region-locked / removed video: tell the
                    # channel once and move on rather than killing the queue.
                    await self._notify(
                        state, warning("Skipped", f"Couldn't play **{track.title}**.")
                    )
                    continue

                if not state.voice_client or not state.voice_client.is_connected():
                    # Kicked or dropped from voice. Keep the queue so the next
                    # !play picks it up, and fall through to the idle state:
                    # leaving `current` set would make the player look busy.
                    state.queue.appendleft(track)
                    break

                try:
                    self._start_stream(guild_id)
                except Exception as exc:
                    log.error("Could not start '%s': %s", track.title, exc, exc_info=exc)
                    await self._notify(
                        state, error("Playback Failed", f"Couldn't start **{track.title}**.")
                    )
                    break
                self._prefetch_next(guild_id)
                await presence(self.bot).set_music(guild_id, track.title)
                return

            state.current = None
            await presence(self.bot).clear_music(guild_id)
            await self._schedule_timeout(guild_id)

    async def _resume_if_idle(self, guild_id: int) -> None:
        """Restart a queue left waiting by a dropped voice connection."""
        state = self._get_state(guild_id)
        if state.queue and not state.current:
            await self._advance(guild_id)

    def _prefetch_next(self, guild_id: int) -> None:
        """Resolve the upcoming track while the current one plays.

        Without this there's a second or two of silence between every
        playlist track while yt-dlp looks the next one up.
        """
        state = self._get_state(guild_id)
        if not state.queue or state.queue[0].resolved:
            return

        upcoming = state.queue[0]

        async def _run() -> None:
            try:
                await _resolve_track(upcoming)
            except Exception as exc:
                # _advance retries and reports; a failed prefetch is free to ignore.
                log.warning("Prefetch failed for '%s': %s", upcoming.title, exc)

        asyncio.create_task(_run())

    def _enqueue(self, state: GuildMusicState, tracks: list[Track]) -> tuple[int, int]:
        """Append tracks up to QUEUE_MAX_SIZE. Returns (added, dropped)."""
        space = max(0, QUEUE_MAX_SIZE - len(state.queue))
        state.queue.extend(tracks[:space])
        return min(space, len(tracks)), max(0, len(tracks) - space)

    def _start_stream(self, guild_id: int) -> None:
        state = self._get_state(guild_id)
        if not state.voice_client or not state.current:
            return

        source = discord.FFmpegPCMAudio(state.current.url, **FFMPEG_OPTIONS)
        source = discord.PCMVolumeTransformer(source, volume=state.volume)

        def after(exc):
            if exc:
                log.error("Playback error in guild %d: %s", guild_id, exc)
            self._play_next(guild_id)

        state.started_at = time.monotonic()
        state.voice_client.play(source, after=after)
        # Post/refresh the persistent Now Playing message with controls.
        # _start_stream is called from both async (play command, modal) and
        # sync (after-callback) contexts, so always hop through the loop.
        asyncio.run_coroutine_threadsafe(self._send_player_message(guild_id), self.bot.loop)

    async def _send_player_message(self, guild_id: int) -> None:
        """Send a fresh Now Playing message with controls, replacing any
        previous one so there's only ever one active player message."""
        state = self._get_state(guild_id)
        if not state.current or not state.now_playing_channel:
            return

        if state.now_playing_message:
            try:
                await state.now_playing_message.delete()
            except discord.HTTPException:
                pass

        embed = music_now_playing(
            state.current.title, state.current.webpage,
            state.current.duration, state.current.requester,
            state.current.thumbnail,
        )
        state.now_playing_message = await state.now_playing_channel.send(
            embed=embed, view=self._controls(state)
        )

    async def _schedule_timeout(self, guild_id: int) -> None:
        state = self._get_state(guild_id)
        if state._timeout_task:
            state._timeout_task.cancel()

        async def _timeout():
            await asyncio.sleep(VOICE_TIMEOUT)
            while state.pending_lookups:       # someone's song is on its way
                await asyncio.sleep(1)
            # `current` is also set while paused or between tracks.
            if state.voice_client and not state.current:
                await state.voice_client.disconnect()
                state.voice_client = None
                log.info("Auto-disconnected from voice in guild %d (timeout)", guild_id)

        state._timeout_task = asyncio.create_task(_timeout())

    # ── Pre-command checks ────────────────────────────────────────────────────

    async def _join(self, member: discord.abc.User, state: GuildMusicState) -> None:
        """Join the member's voice channel, or raise QueueError."""
        voice = getattr(member, "voice", None)
        if not voice or not voice.channel:
            raise QueueError("Voice Required", "Join a voice channel first!")

        vc = state.voice_client
        if vc and vc.is_connected():
            if vc.channel != voice.channel:
                # Don't pull the music away from people who are listening.
                if state.current and any(not m.bot for m in vc.channel.members):
                    raise QueueError(
                        "Already Playing", f"I'm playing in {vc.channel.mention}. Join me there!"
                    )
                await vc.move_to(voice.channel)
            return

        try:
            state.voice_client = await voice.channel.connect(timeout=10.0)
        except (asyncio.TimeoutError, discord.ClientException) as exc:
            # ClientException: discord.py is still reconnecting the old session.
            log.warning("Could not join voice: %s", exc)
            raise QueueError(
                "Connection Failed", "Could not join the voice channel. Try again in a moment."
            ) from exc

    async def queue_request(
        self,
        guild_id: int,
        member: discord.abc.User,
        channel: discord.abc.Messageable,
        query: str,
        *,
        force_playlist: bool = False,
    ) -> Queued:
        """Join voice, look the request up and queue it.

        The one path behind !play, !playlist, the Add song button and the
        "Queue this" menu. The caller must follow up with _resume_if_idle,
        after posting its own reply so the player message lands below it.
        """
        state = self._get_state(guild_id)
        session = state.session
        state.pending_lookups += 1
        queued = False
        try:
            await self._join(member, state)
            state.now_playing_channel = channel

            if len(state.queue) >= QUEUE_MAX_SIZE:
                await self._resume_if_idle(guild_id)
                raise QueueError("Queue Full", f"Max {QUEUE_MAX_SIZE} songs allowed.")

            try:
                name, tracks = await _collect_tracks(query, member, force_playlist=force_playlist)
            except Exception as exc:
                log.error("Extraction failed for '%s': %s", query, exc)
                raise QueueError("Couldn't Find That", str(exc)[:200]) from exc

            if state.session != session or not state.voice_client:
                raise QueueError("Cancelled", "Playback was stopped before that was ready.")
            if not tracks:
                raise QueueError("Nothing Found", "That link has no playable tracks.")

            # Tracks left over from a dropped connection play before new ones.
            starts_now = not state.current and not state.queue
            added, dropped = self._enqueue(state, tracks)
            queued = True
            return Queued(name, tracks, added, dropped, len(state.queue), starts_now)
        finally:
            state.pending_lookups -= 1
            if not queued and state.voice_client and not state.current:
                await self._schedule_timeout(guild_id)

    async def _may_control(self, ctx: commands.Context) -> bool:
        """The typed commands' version of the buttons' guard."""
        problem = self._control_problem(ctx.guild.id, ctx.author)
        if problem is None:
            return True
        msg = await ctx.send(embed=warning("Can't Do That", problem))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))
        return False

    # ── Auto-cleanup helper ───────────────────────────────────────────────────

    async def _autoclean(self, *messages: discord.Message) -> None:
        if CLEANUP_DELAY <= 0:
            return
        await asyncio.sleep(CLEANUP_DELAY)
        for msg in messages:
            try:
                await msg.delete()
            except discord.HTTPException:
                pass

    # ── Commands ──────────────────────────────────────────────────────────────

    async def _queue_query(
        self, ctx: commands.Context, query: str, *, force_playlist: bool
    ) -> None:
        """Shared body of !play and !playlist.

        Everything is pushed onto the queue and playback is kicked off
        through _advance, so a playlist's first track takes the same
        lazy-resolution path as the rest of it.
        """
        async with ctx.typing():
            try:
                result = await self.queue_request(
                    ctx.guild.id, ctx.author, ctx.channel, query, force_playlist=force_playlist
                )
            except QueueError as exc:
                msg = await ctx.send(embed=error(exc.title, str(exc)))
                self.bot.loop.create_task(self._autoclean(ctx.message, msg))
                return

        if result.name is None:                # single song
            if result.starts_now:
                await self._resume_if_idle(ctx.guild.id)   # posts the player message itself
                self.bot.loop.create_task(self._autoclean(ctx.message))
                return
            track = result.tracks[0]
            msg = await ctx.send(
                embed=music_queued(track.title, track.webpage, result.position, ctx.author)
            )
        else:                                  # playlist / album
            added = result.added
            description = f"Added **{added}** track{'s' if added != 1 else ''} from **{result.name}**."
            if result.dropped:
                description += f"\n{result.dropped} didn't fit — queue holds {QUEUE_MAX_SIZE}."
            preview = "\n".join(
                f"`{i}.` {t.title}" for i, t in enumerate(result.tracks[:min(added, 5)], 1)
            )
            embed = success("Playlist Queued", description)
            if preview:
                if added > 5:
                    preview += f"\n… and {added - 5} more"
                embed.add_field(name="Up Next", value=preview[:1024], inline=False)
            embed.set_footer(text=f"Requested by {ctx.author.display_name}")
            msg = await ctx.send(embed=embed)

        await self._resume_if_idle(ctx.guild.id)
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    @commands.command(name="play", aliases=["p"])
    async def play(self, ctx: commands.Context, *, query: str) -> None:
        """Play a song or add it to the queue.  Usage: !play <URL or search terms>

        A playlist/album link (YouTube, Spotify, SoundCloud set…) is
        expanded automatically; a plain video link inside a playlist is
        not — use !playlist for that.
        """
        await self._queue_query(ctx, query, force_playlist=False)

    # ------------------------------------------------------------------
    @commands.command(name="playlist", aliases=["pl", "album"])
    async def playlist(self, ctx: commands.Context, *, url: str) -> None:
        """Queue an entire playlist or album.  Usage: !playlist <URL>

        Works with YouTube playlists, Spotify playlists/albums (matched
        to YouTube audio) and anything else yt-dlp can enumerate.
        """
        await self._queue_query(ctx, url, force_playlist=True)

    # ------------------------------------------------------------------
    @commands.command(name="shuffle", aliases=["mix"])
    async def shuffle(self, ctx: commands.Context) -> None:
        """Shuffle the pending queue (the current song keeps playing)."""
        if not await self._may_control(ctx):
            return
        shuffled = self._shuffle(ctx.guild.id)
        if not shuffled:
            msg = await ctx.send(embed=warning("Nothing to Shuffle", "Queue too short."))
            self.bot.loop.create_task(self._autoclean(ctx.message, msg))
            return

        msg = await ctx.send(embed=success("Shuffled", f"Mixed up **{shuffled}** tracks."))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ------------------------------------------------------------------
    @commands.command(name="skip", aliases=["s", "next"])
    async def skip(self, ctx: commands.Context) -> None:
        """Skip the current song."""
        if not await self._may_control(ctx):
            return
        skipped = self._skip(ctx.guild.id)
        if skipped is None:
            msg = await ctx.send(embed=warning("Not Playing", "Nothing is playing right now."))
            self.bot.loop.create_task(self._autoclean(ctx.message, msg))
            return

        msg = await ctx.send(embed=success("Skipped", f"Skipped **{skipped.title}**"))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ------------------------------------------------------------------
    @commands.command(name="stop")
    async def stop(self, ctx: commands.Context) -> None:
        """Stop playback and clear the entire queue."""
        if not await self._may_control(ctx):
            return
        await self._stop(ctx.guild.id)
        msg = await ctx.send(embed=success("Stopped", "Playback stopped and queue cleared."))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ------------------------------------------------------------------
    @commands.command(name="pause")
    async def pause(self, ctx: commands.Context) -> None:
        """Pause the current song."""
        if not await self._may_control(ctx):
            return
        state = self._get_state(ctx.guild.id)
        if state.voice_client and state.voice_client.is_playing():
            state.voice_client.pause()
            msg = await ctx.send(embed=success("Paused", "Playback paused. Use `!resume` to continue."))
        else:
            msg = await ctx.send(embed=warning("Nothing Playing", "Nothing to pause."))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ------------------------------------------------------------------
    @commands.command(name="resume")
    async def resume(self, ctx: commands.Context) -> None:
        """Resume paused playback."""
        if not await self._may_control(ctx):
            return
        state = self._get_state(ctx.guild.id)
        if state.voice_client and state.voice_client.is_paused():
            state.voice_client.resume()
            msg = await ctx.send(embed=success("Resumed", "Playback resumed!"))
        else:
            msg = await ctx.send(embed=warning("Not Paused", "Nothing is paused."))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ------------------------------------------------------------------
    @commands.command(name="queue", aliases=["q"])
    async def show_queue(self, ctx: commands.Context) -> None:
        """Show the current song queue."""
        state = self._get_state(ctx.guild.id)

        if not state.current and not state.queue:
            msg = await ctx.send(embed=info("Queue Empty", "Nothing in the queue."))
            self.bot.loop.create_task(self._autoclean(ctx.message, msg))
            return

        embed = discord.Embed(
            title="🎶  Music Queue",
            description=_queue_description(state),
            color=0x9B59B6,
        )
        msg = await ctx.send(embed=embed)
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ------------------------------------------------------------------
    @commands.command(name="nowplaying", aliases=["np"])
    async def now_playing(self, ctx: commands.Context) -> None:
        """Show what's currently playing."""
        state = self._get_state(ctx.guild.id)
        if not state.current:
            msg = await ctx.send(embed=info("Nothing Playing", "Queue is empty."))
        else:
            t = state.current
            msg = await ctx.send(
                embed=music_now_playing(t.title, t.webpage, t.duration, t.requester, t.thumbnail)
            )
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ------------------------------------------------------------------
    @commands.command(name="volume", aliases=["vol"])
    async def volume(self, ctx: commands.Context, level: int) -> None:
        """Set the playback volume (0–100).  Usage: !volume 75"""
        if not await self._may_control(ctx):
            return
        state = self._get_state(ctx.guild.id)
        if not 0 <= level <= 100:
            msg = await ctx.send(embed=warning("Invalid Volume", "Enter a value between 0 and 100."))
            self.bot.loop.create_task(self._autoclean(ctx.message, msg))
            return

        state.volume = level / 100
        if state.voice_client and state.voice_client.source:
            state.voice_client.source.volume = state.volume
        msg = await ctx.send(embed=success("Volume Updated", f"Volume set to **{level}%**"))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ------------------------------------------------------------------
    @commands.command(name="leave", aliases=["disconnect", "dc"])
    async def leave(self, ctx: commands.Context) -> None:
        """Disconnect the bot from voice and clear the queue."""
        if not await self._may_control(ctx):
            return
        state = self._get_state(ctx.guild.id)
        # Take the client first: a !play may join again while this one disconnects.
        vc, state.voice_client = state.voice_client, None
        self._end_session(state)
        if vc:
            await vc.disconnect()
        await presence(self.bot).clear_music(ctx.guild.id)
        msg = await ctx.send(embed=success("Disconnected", "Left the voice channel."))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ------------------------------------------------------------------
    @commands.command(name="loop")
    async def loop_track(self, ctx: commands.Context) -> None:
        """Toggle looping of the current track."""
        if not await self._may_control(ctx):
            return
        state = self._get_state(ctx.guild.id)
        state.is_looping = not state.is_looping
        status = "enabled 🔁" if state.is_looping else "disabled ➡️"
        msg = await ctx.send(embed=info("Loop", f"Loop {status}"))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ── Context menu: "Queue this" ───────────────────────────────────────────
    # Defined as a plain function + app_commands.context_menu below and bound
    # here so it can be added/removed from the tree in cog_load/cog_unload.

    @property
    def _queue_this_ctx(self) -> app_commands.ContextMenu:
        return queue_this_message


@app_commands.context_menu(name="Queue this")
async def queue_this_message(interaction: discord.Interaction, message: discord.Message) -> None:
    """Right-click a message containing a link (or plain search text) to
    queue it, without needing to type !play at all."""
    match = _URL_RE.search(message.content or "")
    query = match.group(0) if match else (message.content or "").strip()

    if not query:
        await interaction.response.send_message(
            "That message doesn't have a link or text I can search for.", ephemeral=True
        )
        return

    music_cog: Optional[Music] = interaction.client.get_cog("Music")
    if music_cog is None or interaction.guild_id is None:
        await interaction.response.send_message("Music isn't available here.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    await _queue_from_interaction(music_cog, interaction, query)


async def _queue_from_interaction(
    cog: Music, interaction: discord.Interaction, query: str
) -> None:
    """Queue a request from a button or menu. Expects a deferred interaction."""
    # Leave the player message where it is; only !play moves it.
    channel = cog._get_state(interaction.guild_id).now_playing_channel or interaction.channel
    try:
        result = await cog.queue_request(interaction.guild_id, interaction.user, channel, query)
    except QueueError as exc:
        await interaction.followup.send(str(exc), ephemeral=True)
        return
    await cog._resume_if_idle(interaction.guild_id)
    await interaction.followup.send(result.summary(), ephemeral=True)


# ── Setup ────────────────────────────────────────────────────────────────────

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Music(bot))

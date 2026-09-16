"""
cogs/music.py  —  Music Cog
═══════════════════════════════════════════════════════════════
Features:
  • !play <url|search|playlist>  — Play/queue a song, or expand a
    Spotify or YouTube playlist into individual queue entries
  • !skip / !stop / !pause / !resume / !queue / !volume / !nowplaying / !leave
  • Button-based player — persistent controls on the Now Playing message
  • "Queue this" context menu — right-click any message to queue a link in it

Playlist support:
  • YouTube playlist URLs (anything with ?list=) are expanded via yt-dlp's
    flat extraction (fast — no per-video extraction up front).
  • Spotify track/album/playlist URLs are expanded via the Spotify Web API
    (spotipy) into "<title> <artist>" search strings — Spotify audio itself
    is DRM-protected, so this bot finds the equivalent track on YouTube,
    same as if you'd typed the search manually. Only public playlists work;
    the client-credentials flow used here has no access to private ones.
  • Because expanding a playlist doesn't resolve every entry immediately,
    state.queue holds a mix of fully-resolved Track objects (single-song
    !play, the modal, "Queue this") and lightweight QueueEntry objects
    (playlist items). QueueEntry is only resolved into a Track right
    before it's about to play, in _advance().

Design notes:
  • Each Discord guild gets its own GuildMusicState instance so
    queues are fully isolated across multiple servers.
  • Auto-cleanup deletes command invocation messages after CLEANUP_DELAY
    seconds (configurable in config.py).
═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Optional, Union

import discord
import yt_dlp
from discord import app_commands
from discord.ext import commands

from config import (
    CLEANUP_DELAY,
    DEFAULT_VOLUME,
    PLAYLIST_EXPAND_LIMIT,
    QUEUE_MAX_SIZE,
    SPOTIFY_CLIENT_ID,
    SPOTIFY_CLIENT_SECRET,
    VOICE_TIMEOUT,
)
from utils.embeds import error, info, music_now_playing, music_queued, success, warning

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
}

FFMPEG_OPTIONS: dict = {
    "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn -filter:a 'volume=0.5'",
}

ytdl = yt_dlp.YoutubeDL(YTDL_FORMAT_OPTIONS)

# Separate, flat-extraction client just for expanding YouTube playlists fast
# (no per-video format resolution — just IDs/titles).
_YTDL_FLAT_OPTIONS = {**YTDL_FORMAT_OPTIONS, "noplaylist": False, "extract_flat": "in_playlist"}
_ytdl_flat = yt_dlp.YoutubeDL(_YTDL_FLAT_OPTIONS)

_URL_RE = re.compile(r"https?://\S+")
_YOUTUBE_PLAYLIST_RE = re.compile(r"(?:youtube\.com|youtu\.be).*[?&]list=")
_SPOTIFY_RE = re.compile(r"open\.spotify\.com/(track|album|playlist)/([A-Za-z0-9]+)")

_spotify_client = None  # lazily created — see _get_spotify_client()


# ── Data models ───────────────────────────────────────────────────────────────

@dataclass
class Track:
    """A fully-resolved, ready-to-play track."""
    title:     str
    url:       str                    # stream URL
    webpage:   str                    # original webpage URL
    duration:  str                    # human-readable (e.g. "3:45")
    thumbnail: str
    requester: discord.Member
    source:    str = "youtube"        # "spotify" | "youtube" | "search" — for embed badges


@dataclass
class QueueEntry:
    """A not-yet-resolved playlist item. Resolved into a Track just
    before it's about to play (see Music._advance)."""
    query:     str                    # webpage URL (YouTube) or "title artist" search (Spotify)
    requester: discord.Member
    source:    str = "youtube"


QueueItem = Union[Track, QueueEntry]


@dataclass
class GuildMusicState:
    """Isolated per-guild playback state."""
    queue:               deque[QueueItem]  = field(default_factory=deque)
    current:             Optional[Track]   = None
    voice_client:        Optional[discord.VoiceClient] = None
    volume:              float             = DEFAULT_VOLUME / 100
    is_looping:          bool              = False
    now_playing_channel: Optional[discord.abc.Messageable] = None
    now_playing_message: Optional[discord.Message] = None
    _timeout_task:       Optional[asyncio.Task] = field(default=None, repr=False)


# ── Helper: resolve a URL or search term into a Track ────────────────────────

def _format_duration(seconds: Optional[int]) -> str:
    if not seconds:
        return "Live / Unknown"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


async def _extract_track(query: str, requester: discord.Member, source: str = "youtube") -> Track:
    """Run yt-dlp in a thread-pool to avoid blocking the event loop."""
    loop = asyncio.get_event_loop()

    def _do_extract():
        search = query if query.startswith("http") else f"ytsearch:{query}"
        info_dict = ytdl.extract_info(search, download=False)
        if "entries" in info_dict:
            info_dict = info_dict["entries"][0]
        return info_dict

    data = await loop.run_in_executor(None, _do_extract)

    return Track(
        title=data.get("title", "Unknown"),
        url=data.get("url") or data.get("formats", [{}])[0].get("url", ""),
        webpage=data.get("webpage_url", query),
        duration=_format_duration(data.get("duration")),
        thumbnail=data.get("thumbnail", ""),
        requester=requester,
        source=source,
    )


# ── Playlist expansion ────────────────────────────────────────────────────────

def _get_spotify_client():
    global _spotify_client
    if _spotify_client is None:
        if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
            raise RuntimeError(
                "Spotify links aren't configured — set SPOTIFY_CLIENT_ID and "
                "SPOTIFY_CLIENT_SECRET in config.py (free at developer.spotify.com)."
            )
        import spotipy
        from spotipy.oauth2 import SpotifyClientCredentials
        _spotify_client = spotipy.Spotify(
            auth_manager=SpotifyClientCredentials(
                client_id=SPOTIFY_CLIENT_ID, client_secret=SPOTIFY_CLIENT_SECRET
            )
        )
    return _spotify_client


async def _expand_spotify(url: str) -> list[str]:
    """Turn a Spotify track/album/playlist URL into '<title> <artist>' search strings."""
    loop = asyncio.get_event_loop()
    match = _SPOTIFY_RE.search(url)
    kind, spotify_id = match.group(1), match.group(2)

    def _fetch() -> list[str]:
        sp = _get_spotify_client()
        queries: list[str] = []

        if kind == "track":
            t = sp.track(spotify_id)
            queries.append(f"{t['name']} {t['artists'][0]['name']}")

        elif kind == "album":
            results = sp.album_tracks(spotify_id)
            while results:
                for t in results["items"]:
                    queries.append(f"{t['name']} {t['artists'][0]['name']}")
                    if len(queries) >= PLAYLIST_EXPAND_LIMIT:
                        return queries
                results = sp.next(results) if results.get("next") else None

        elif kind == "playlist":
            results = sp.playlist_items(spotify_id, additional_types=["track"])
            while results:
                for item in results["items"]:
                    t = item.get("track")
                    if t:
                        queries.append(f"{t['name']} {t['artists'][0]['name']}")
                        if len(queries) >= PLAYLIST_EXPAND_LIMIT:
                            return queries
                results = sp.next(results) if results.get("next") else None

        return queries

    return await loop.run_in_executor(None, _fetch)


async def _expand_youtube_playlist(url: str) -> list[str]:
    """Turn a YouTube playlist URL into a list of individual video URLs (fast, flat extraction)."""
    loop = asyncio.get_event_loop()

    def _fetch() -> list[str]:
        info = _ytdl_flat.extract_info(url, download=False)
        entries = info.get("entries") or []
        urls = []
        for e in entries:
            if not e:
                continue
            vid_url = e.get("url")
            if not vid_url or not vid_url.startswith("http"):
                vid_url = f"https://www.youtube.com/watch?v={e.get('id')}"
            urls.append(vid_url)
            if len(urls) >= PLAYLIST_EXPAND_LIMIT:
                break
        return urls

    return await loop.run_in_executor(None, _fetch)


async def _resolve_to_queries(query: str) -> list[tuple[str, str]]:
    """Classify the input and expand it into (query_string, source) pairs.
    A plain search term or single video URL just comes back as one pair."""
    if _SPOTIFY_RE.search(query):
        return [(q, "spotify") for q in await _expand_spotify(query)]
    if _YOUTUBE_PLAYLIST_RE.search(query):
        return [(q, "youtube") for q in await _expand_youtube_playlist(query)]
    source = "youtube" if query.startswith("http") else "search"
    return [(query, source)]


_SOURCE_BADGES = {"spotify": "🟢", "youtube": "▶️", "search": "🔍"}


# ── Button-based player controls ──────────────────────────────────────────────

class AddSongModal(discord.ui.Modal, title="Add a song"):
    query: discord.ui.TextInput = discord.ui.TextInput(
        label="Song, URL, or playlist link",
        placeholder="Never gonna give you up",
        max_length=200,
    )

    def __init__(self, cog: "Music") -> None:
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)

        guild_id = interaction.guild_id
        state = self.cog._get_state(guild_id)

        member = interaction.user
        if not isinstance(member, discord.Member) or not member.voice:
            await interaction.followup.send(
                "Join a voice channel first, then try again.", ephemeral=True
            )
            return

        if not state.voice_client or not state.voice_client.is_connected():
            try:
                state.voice_client = await member.voice.channel.connect(timeout=10.0)
            except asyncio.TimeoutError:
                await interaction.followup.send("Could not join voice channel.", ephemeral=True)
                return

        try:
            queries = await _resolve_to_queries(str(self.query))
        except Exception as exc:
            await interaction.followup.send(f"Couldn't load that: {str(exc)[:150]}", ephemeral=True)
            return

        added, overflow = await self.cog._enqueue(guild_id, queries, member, interaction.channel)

        if len(queries) > 1:
            msg = f"Queued **{added}** track(s) from the playlist."
            if overflow:
                msg += f" ({overflow} dropped — queue full.)"
        elif added:
            msg = "Added to the player."
        else:
            msg = "Couldn't find anything playable for that."
        await interaction.followup.send(msg, ephemeral=True)


class MusicControls(discord.ui.View):
    """Persistent playback controls attached to the Now Playing message."""

    def __init__(self, cog: "Music") -> None:
        super().__init__(timeout=None)
        self.cog = cog

    async def _state(self, interaction: discord.Interaction) -> GuildMusicState:
        return self.cog._get_state(interaction.guild_id)

    async def _guard(self, interaction: discord.Interaction) -> bool:
        state = await self._state(interaction)
        if not state.voice_client:
            await interaction.response.send_message("Nothing is playing.", ephemeral=True)
            return False
        member = interaction.user
        if not isinstance(member, discord.Member) or not member.voice or member.voice.channel != state.voice_client.channel:
            await interaction.response.send_message(
                "Join the voice channel to control playback.", ephemeral=True
            )
            return False
        return True

    async def _refresh(self, interaction: discord.Interaction) -> None:
        state = await self._state(interaction)
        if state.current:
            embed = music_now_playing(
                state.current.title, state.current.webpage,
                state.current.duration, state.current.requester,
                state.current.thumbnail, source=state.current.source,
            )
            paused = bool(state.voice_client and state.voice_client.is_paused())
            self.pause_btn.emoji = "▶️" if paused else "⏸️"
            self.loop_btn.style = (
                discord.ButtonStyle.success if state.is_looping else discord.ButtonStyle.secondary
            )
            await interaction.response.edit_message(embed=embed, view=self)
        else:
            await interaction.response.edit_message(
                embed=info("Queue Empty", "Nothing left to play."), view=None
            )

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
        state = await self._state(interaction)
        state.voice_client.stop()
        await interaction.response.send_message("Skipped.", ephemeral=True, delete_after=3)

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
        state = await self._state(interaction)
        state.queue.clear()
        state.current = None
        state.voice_client.stop()
        await interaction.response.edit_message(
            embed=success("Stopped", "Playback stopped and queue cleared."), view=None
        )

    @discord.ui.button(emoji="📋", style=discord.ButtonStyle.secondary, custom_id="music:queue", row=0)
    async def queue_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        state = await self._state(interaction)
        if not state.queue:
            await interaction.response.send_message("Queue is empty.", ephemeral=True, delete_after=5)
            return
        lines = []
        for i, item in enumerate(list(state.queue)[:10], 1):
            if isinstance(item, QueueEntry):
                label = item.query if len(item.query) <= 60 else item.query[:57] + "…"
                lines.append(f"`{i}.` {label} — {item.requester.mention} _(pending)_")
            else:
                lines.append(f"`{i}.` {item.title} — {item.requester.mention}")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @discord.ui.button(emoji="➕", label="Add song", style=discord.ButtonStyle.secondary, custom_id="music:add", row=1)
    async def add_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(AddSongModal(self.cog))


# ── Cog ───────────────────────────────────────────────────────────────────────

class Music(commands.Cog):
    """🎵 Music commands powered by yt-dlp, with Spotify/YouTube playlist support."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot   = bot
        self._states: dict[int, GuildMusicState] = {}

    async def cog_load(self) -> None:
        self.bot.tree.add_command(queue_this_message)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(queue_this_message.name, type=queue_this_message.type)

    # ── State helpers ─────────────────────────────────────────────────────────

    def _get_state(self, guild_id: int) -> GuildMusicState:
        if guild_id not in self._states:
            self._states[guild_id] = GuildMusicState()
        return self._states[guild_id]

    async def _enqueue(
        self,
        guild_id: int,
        queries: list[str],
        requester: discord.Member,
        channel: discord.abc.Messageable,
    ) -> tuple[int, int]:
        """Shared enqueue logic used by the modal and the context menu command.
        Returns (added, overflow_dropped)."""
        state = self._get_state(guild_id)
        state.now_playing_channel = channel
        if not queries:
            return 0, 0

        playing_already = state.voice_client.is_playing() or state.current is not None
        added = 0

        if not playing_already:
            (first_q, first_src), queries = queries[0], queries[1:]
            try:
                track = await _extract_track(first_q, requester, source=first_src)
                state.current = track
                self._start_stream(guild_id)
                await self._send_player_message(guild_id)
                added += 1
            except Exception as exc:
                log.error("yt-dlp extraction failed: %s", exc)

        room_left = max(QUEUE_MAX_SIZE - len(state.queue), 0)
        to_queue, overflow = queries[:room_left], queries[room_left:]
        for q, src in to_queue:
            state.queue.append(QueueEntry(query=q, requester=requester, source=src))
        added += len(to_queue)

        return added, len(overflow)

    # ── Playback core ─────────────────────────────────────────────────────────

    async def _advance(self, guild_id: int) -> None:
        """Resolve and start the next queue item. Runs as a scheduled coroutine
        from the (sync) after-play callback — see _start_stream."""
        state = self._get_state(guild_id)

        if state.is_looping and state.current:
            state.queue.appendleft(state.current)

        if not state.queue:
            state.current = None
            await self._schedule_timeout(guild_id)
            return

        item = state.queue.popleft()
        if isinstance(item, QueueEntry):
            try:
                track = await _extract_track(item.query, item.requester, source=item.source)
            except Exception as exc:
                log.error("Failed to resolve queued track '%s': %s", item.query, exc)
                await self._advance(guild_id)   # skip the bad entry, try the next one
                return
        else:
            track = item

        state.current = track
        self._start_stream(guild_id)
        await self._send_player_message(guild_id)

    def _start_stream(self, guild_id: int) -> None:
        state = self._get_state(guild_id)
        if not state.voice_client or not state.current:
            return

        source = discord.FFmpegPCMAudio(state.current.url, **FFMPEG_OPTIONS)
        source = discord.PCMVolumeTransformer(source, volume=state.volume)

        def after(exc):
            if exc:
                log.error("Playback error in guild %d: %s", guild_id, exc)
            asyncio.run_coroutine_threadsafe(self._advance(guild_id), self.bot.loop)

        state.voice_client.play(source, after=after)

    async def _send_player_message(self, guild_id: int) -> None:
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
            state.current.thumbnail, source=state.current.source,
        )
        state.now_playing_message = await state.now_playing_channel.send(
            embed=embed, view=MusicControls(self)
        )

    async def _schedule_timeout(self, guild_id: int) -> None:
        state = self._get_state(guild_id)
        if state._timeout_task:
            state._timeout_task.cancel()

        async def _timeout():
            await asyncio.sleep(VOICE_TIMEOUT)
            if state.voice_client and not state.voice_client.is_playing():
                await state.voice_client.disconnect()
                state.voice_client = None
                log.info("Auto-disconnected from voice in guild %d (timeout)", guild_id)

        state._timeout_task = asyncio.create_task(_timeout())

    # ── Pre-command checks ────────────────────────────────────────────────────

    async def _ensure_voice(self, ctx: commands.Context) -> bool:
        state = self._get_state(ctx.guild.id)

        if not ctx.author.voice:
            await ctx.send(embed=error("Voice Required", "Join a voice channel first!"))
            return False

        channel = ctx.author.voice.channel

        if state.voice_client and state.voice_client.is_connected():
            if state.voice_client.channel != channel:
                await state.voice_client.move_to(channel)
        else:
            try:
                state.voice_client = await channel.connect(timeout=10.0)
            except asyncio.TimeoutError:
                await ctx.send(embed=error("Connection Failed", "Could not join voice channel."))
                return False

        return True

    async def _autoclean(self, *messages: discord.Message) -> None:
        if CLEANUP_DELAY <= 0:
            return
        await asyncio.sleep(CLEANUP_DELAY)
        for msg in messages:
            try:
                await msg.delete()
            except discord.HTTPException:
                pass

    # ── Shared play/queue logic ──────────────────────────────────────────────
    # !play, !spotify, and !ytplaylist all funnel through here once they've
    # each done their own up-front validation of what kind of link this is.

    async def _play_common(self, ctx: commands.Context, query: str) -> None:
        if not await self._ensure_voice(ctx):
            return

        state = self._get_state(ctx.guild.id)
        state.now_playing_channel = ctx.channel

        async with ctx.typing():
            try:
                queries = await _resolve_to_queries(query)
            except Exception as exc:
                log.error("Playlist resolution failed: %s", exc)
                msg = await ctx.send(embed=error("Couldn't Load", str(exc)[:200]))
                self.bot.loop.create_task(self._autoclean(ctx.message, msg))
                return

        if not queries:
            msg = await ctx.send(embed=warning("Nothing Found", "No playable tracks found for that link."))
            self.bot.loop.create_task(self._autoclean(ctx.message, msg))
            return

        is_playlist = len(queries) > 1
        playing_already = state.voice_client.is_playing() or state.current is not None

        if not is_playlist:
            # Single song — resolve eagerly for a proper title/embed.
            song_query, song_source = queries[0]
            try:
                track = await _extract_track(song_query, ctx.author, source=song_source)
            except Exception as exc:
                log.error("yt-dlp extraction failed: %s", exc)
                msg = await ctx.send(embed=error("Extraction Failed", str(exc)[:200]))
                self.bot.loop.create_task(self._autoclean(ctx.message, msg))
                return

            if len(state.queue) >= QUEUE_MAX_SIZE and playing_already:
                msg = await ctx.send(embed=warning("Queue Full", f"Max {QUEUE_MAX_SIZE} songs allowed."))
                self.bot.loop.create_task(self._autoclean(ctx.message, msg))
                return

            if playing_already:
                state.queue.append(track)
                msg = await ctx.send(
                    embed=music_queued(track.title, track.webpage, len(state.queue), ctx.author, source=track.source)
                )
                self.bot.loop.create_task(self._autoclean(ctx.message, msg))
            else:
                state.current = track
                self._start_stream(ctx.guild.id)
                await self._send_player_message(ctx.guild.id)
                self.bot.loop.create_task(self._autoclean(ctx.message))
            return

        # Playlist — lazily queue everything, only resolving the first track now
        # if nothing's currently playing (so playback starts without delay).
        remaining = queries
        if not playing_already:
            (first_q, first_src), remaining = queries[0], queries[1:]
            try:
                track = await _extract_track(first_q, ctx.author, source=first_src)
                state.current = track
                self._start_stream(ctx.guild.id)
                await self._send_player_message(ctx.guild.id)
            except Exception as exc:
                log.error("yt-dlp extraction failed on first playlist track: %s", exc)
                # keep going — the rest of the playlist can still queue

        room_left = max(QUEUE_MAX_SIZE - len(state.queue), 0)
        to_queue, overflow = remaining[:room_left], remaining[room_left:]
        for q, src in to_queue:
            state.queue.append(QueueEntry(query=q, requester=ctx.author, source=src))

        added = len(to_queue) + (0 if playing_already else 1)
        source_label = queries[0][1].capitalize()
        desc = f"Queued **{added}** track(s) from the {source_label} playlist."
        if overflow:
            desc += f"\n{len(overflow)} track(s) dropped — queue is full."
        msg = await ctx.send(embed=success("Playlist Added", desc))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ── Commands ──────────────────────────────────────────────────────────────

    @commands.command(name="play", aliases=["p"])
    async def play(self, ctx: commands.Context, *, query: str) -> None:
        """Play a song, add it to the queue, or expand a Spotify/YouTube
        playlist link into individual tracks.  Usage: !play <URL, search, or playlist link>"""
        await self._play_common(ctx, query)

    # ------------------------------------------------------------------
    @commands.command(name="skip", aliases=["s", "next"])
    async def skip(self, ctx: commands.Context) -> None:
        """Skip the current song."""
        state = self._get_state(ctx.guild.id)
        if not state.voice_client or not state.voice_client.is_playing():
            msg = await ctx.send(embed=warning("Not Playing", "Nothing is playing right now."))
            self.bot.loop.create_task(self._autoclean(ctx.message, msg))
            return

        state.voice_client.stop()
        msg = await ctx.send(embed=success("Skipped", f"Skipped **{state.current.title}**"))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ------------------------------------------------------------------
    @commands.command(name="stop")
    async def stop(self, ctx: commands.Context) -> None:
        """Stop playback and clear the entire queue."""
        state = self._get_state(ctx.guild.id)
        if not state.voice_client:
            return

        state.queue.clear()
        state.current = None
        state.voice_client.stop()
        msg = await ctx.send(embed=success("Stopped", "Playback stopped and queue cleared."))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ------------------------------------------------------------------
    @commands.command(name="pause")
    async def pause(self, ctx: commands.Context) -> None:
        """Pause the current song."""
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

        embed = discord.Embed(title="🎶  Music Queue", color=0x9B59B6)

        if state.current:
            embed.add_field(
                name="▶  Now Playing",
                value=f"[{state.current.title}]({state.current.webpage}) — {state.current.duration}",
                inline=False,
            )

        lines = []
        for i, item in enumerate(state.queue, 1):
            if isinstance(item, QueueEntry):
                label = item.query if len(item.query) <= 60 else item.query[:57] + "…"
                badge = _SOURCE_BADGES.get(item.source, "")
                lines.append(f"`{i}.` {badge} {label} — {item.requester.mention} _(pending)_")
            else:
                badge = _SOURCE_BADGES.get(item.source, "")
                lines.append(f"`{i}.` {badge} [{item.title}]({item.webpage}) — {item.duration} — {item.requester.mention}")
            if i >= 15:
                lines.append(f"… and {len(state.queue) - 15} more")
                break

        if lines:
            embed.add_field(name="Up Next", value="\n".join(lines), inline=False)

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
                embed=music_now_playing(t.title, t.webpage, t.duration, t.requester, t.thumbnail, source=t.source)
            )
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ------------------------------------------------------------------
    @commands.command(name="volume", aliases=["vol"])
    async def volume(self, ctx: commands.Context, level: int) -> None:
        """Set the playback volume (0–100).  Usage: !volume 75"""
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
        state = self._get_state(ctx.guild.id)
        if state.voice_client:
            state.queue.clear()
            state.current = None
            await state.voice_client.disconnect()
            state.voice_client = None
        msg = await ctx.send(embed=success("Disconnected", "Left the voice channel."))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))

    # ------------------------------------------------------------------
    @commands.command(name="loop")
    async def loop_track(self, ctx: commands.Context) -> None:
        """Toggle looping of the current track."""
        state = self._get_state(ctx.guild.id)
        state.is_looping = not state.is_looping
        status = "enabled 🔁" if state.is_looping else "disabled ➡️"
        msg = await ctx.send(embed=info("Loop", f"Loop {status}"))
        self.bot.loop.create_task(self._autoclean(ctx.message, msg))


@app_commands.context_menu(name="Queue this")
async def queue_this_message(interaction: discord.Interaction, message: discord.Message) -> None:
    """Right-click a message containing a link (or plain text) to queue it."""
    match = _URL_RE.search(message.content or "")
    query = match.group(0) if match else (message.content or "").strip()

    if not query:
        await interaction.response.send_message(
            "That message doesn't have a link or text I can search for.", ephemeral=True
        )
        return

    if not isinstance(interaction.user, discord.Member) or not interaction.user.voice:
        await interaction.response.send_message(
            "Join a voice channel first, then try again.", ephemeral=True
        )
        return

    await interaction.response.defer(ephemeral=True, thinking=True)

    music_cog: Music = interaction.client.get_cog("Music")
    if music_cog is None:
        await interaction.followup.send("Music cog isn't loaded.", ephemeral=True)
        return

    guild_id = interaction.guild_id
    state = music_cog._get_state(guild_id)

    if not state.voice_client or not state.voice_client.is_connected():
        try:
            state.voice_client = await interaction.user.voice.channel.connect(timeout=10.0)
        except asyncio.TimeoutError:
            await interaction.followup.send("Could not join voice channel.", ephemeral=True)
            return

    try:
        queries = await _resolve_to_queries(query)
    except Exception as exc:
        await interaction.followup.send(f"Couldn't load that: {str(exc)[:150]}", ephemeral=True)
        return

    added, overflow = await music_cog._enqueue(guild_id, queries, interaction.user, interaction.channel)

    if len(queries) > 1:
        msg = f"Queued **{added}** track(s) from the playlist."
        if overflow:
            msg += f" ({overflow} dropped — queue full.)"
    elif added:
        msg = "Added to the player."
    else:
        msg = "Couldn't find anything playable in that message."
    await interaction.followup.send(msg, ephemeral=True)


# ── Setup ────────────────────────────────────────────────────────────────────

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Music(bot))

"""
cogs/music.py  —  Music Cog
═══════════════════════════════════════════════════════════════
Features:
  • !play <url|search>  — Add a song to the queue (YouTube via yt-dlp)
  • !skip               — Skip the current song
  • !stop               — Stop playback and clear the queue
  • !pause / !resume    — Pause/resume playback
  • !queue              — Display the current queue
  • !volume <0-100>     — Adjust the volume
  • !nowplaying         — Show the currently playing track
  • !leave              — Disconnect the bot from voice
  • Button-based player — Persistent controls on the Now Playing message
    (pause/resume, skip, loop, stop, view queue, add a song via modal)
  • "Queue this" context menu — Right-click any message to queue a link in it

Design notes:
  • Each Discord guild gets its own GuildMusicState instance so
    queues are fully isolated across multiple servers.
  • yt-dlp is used for audio extraction (no Lavalink server needed).
    If you later want Lavalink, swap in wavelink — the command API
    surface can stay almost identical.
  • Auto-cleanup deletes command invocation messages after CLEANUP_DELAY
    seconds (configurable in config.py).
  • The MusicControls view is registered once as a persistent view
    (see main.py's setup_hook) so buttons keep working across bot
    restarts. Because of that, its callbacks read interaction.guild_id
    rather than capturing a guild id at construction time.
═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

import discord
import yt_dlp
from discord import app_commands
from discord.ext import commands

from config import (
    CLEANUP_DELAY,
    DEFAULT_VOLUME,
    QUEUE_MAX_SIZE,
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

# Crude URL matcher used by the "Queue this" context menu command to pull a
# link out of an arbitrary message.
_URL_RE = re.compile(r"https?://\S+")


# ── Data models ───────────────────────────────────────────────────────────────

@dataclass
class Track:
    """Holds metadata for a single queued track."""
    title:     str
    url:       str                    # stream URL
    webpage:   str                    # original webpage URL
    duration:  str                    # human-readable (e.g. "3:45")
    thumbnail: str
    requester: discord.Member


@dataclass
class GuildMusicState:
    """Isolated per-guild playback state."""
    queue:               deque[Track]      = field(default_factory=deque)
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

    return Track(
        title=data.get("title", "Unknown"),
        url=data.get("url") or data.get("formats", [{}])[0].get("url", ""),
        webpage=data.get("webpage_url", query),
        duration=_format_duration(data.get("duration")),
        thumbnail=data.get("thumbnail", ""),
        requester=requester,
    )


# ── Button-based player controls ──────────────────────────────────────────────

class AddSongModal(discord.ui.Modal, title="Add a song"):
    """Modal opened by the ➕ button so people can queue a song without
    leaving the voice channel or typing a command."""

    query: discord.ui.TextInput = discord.ui.TextInput(
        label="Song name or URL",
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

        if len(state.queue) >= QUEUE_MAX_SIZE:
            await interaction.followup.send(
                f"Queue is full — max {QUEUE_MAX_SIZE} songs.", ephemeral=True
            )
            return

        try:
            track = await _extract_track(str(self.query), member)
        except Exception as exc:
            log.error("yt-dlp extraction failed (modal): %s", exc)
            await interaction.followup.send(f"Couldn't find that: {str(exc)[:150]}", ephemeral=True)
            return

        if state.voice_client.is_playing() or state.current:
            state.queue.append(track)
            await interaction.followup.send(
                f"Queued **{track.title}** (position #{len(state.queue)}).", ephemeral=True
            )
        else:
            state.current = track
            state.now_playing_channel = interaction.channel
            self.cog._start_stream(guild_id)
            await interaction.followup.send(f"Now playing **{track.title}**.", ephemeral=True)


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
        """Re-render the embed (pause icon, loop state) in place."""
        state = await self._state(interaction)
        if state.current:
            embed = music_now_playing(
                state.current.title, state.current.webpage,
                state.current.duration, state.current.requester,
                state.current.thumbnail,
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
        state = await self._state(interaction)
        state.voice_client.stop()   # triggers _play_next via the after-callback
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
        lines = [f"`{i}.` {t.title} — {t.requester.mention}" for i, t in enumerate(state.queue[:10], 1)]
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    # ── Row 1 — add songs ─────────────────────────────────────────────────────

    @discord.ui.button(emoji="➕", label="Add song", style=discord.ButtonStyle.secondary, custom_id="music:add", row=1)
    async def add_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(AddSongModal(self.cog))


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

    # ── State helpers ─────────────────────────────────────────────────────────

    def _get_state(self, guild_id: int) -> GuildMusicState:
        if guild_id not in self._states:
            self._states[guild_id] = GuildMusicState()
        return self._states[guild_id]

    # ── Playback core ─────────────────────────────────────────────────────────

    def _play_next(self, guild_id: int) -> None:
        """Called as an after-play callback; runs in the event loop thread."""
        state = self._get_state(guild_id)
        if state.is_looping and state.current:
            state.queue.appendleft(state.current)
        if state.queue:
            state.current = state.queue.popleft()
            self._start_stream(guild_id)
        else:
            state.current = None
            asyncio.run_coroutine_threadsafe(
                self._schedule_timeout(guild_id), self.bot.loop
            )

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
        """Join the author's voice channel, or error if they aren't in one."""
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

    @commands.command(name="play", aliases=["p"])
    async def play(self, ctx: commands.Context, *, query: str) -> None:
        """Play a song or add it to the queue.  Usage: !play <URL or search terms>"""
        if not await self._ensure_voice(ctx):
            return

        state = self._get_state(ctx.guild.id)
        state.now_playing_channel = ctx.channel

        if len(state.queue) >= QUEUE_MAX_SIZE:
            msg = await ctx.send(embed=warning("Queue Full", f"Max {QUEUE_MAX_SIZE} songs allowed."))
            self.bot.loop.create_task(self._autoclean(ctx.message, msg))
            return

        async with ctx.typing():
            try:
                track = await _extract_track(query, ctx.author)
            except Exception as exc:
                log.error("yt-dlp extraction failed: %s", exc)
                msg = await ctx.send(embed=error("Extraction Failed", str(exc)[:200]))
                self.bot.loop.create_task(self._autoclean(ctx.message, msg))
                return

        if state.voice_client.is_playing() or state.current:
            state.queue.append(track)
            msg = await ctx.send(
                embed=music_queued(track.title, track.webpage, len(state.queue), ctx.author)
            )
            self.bot.loop.create_task(self._autoclean(ctx.message, msg))
        else:
            state.current = track
            self._start_stream(ctx.guild.id)   # posts the persistent player message itself
            self.bot.loop.create_task(self._autoclean(ctx.message))

    # ------------------------------------------------------------------
    @commands.command(name="skip", aliases=["s", "next"])
    async def skip(self, ctx: commands.Context) -> None:
        """Skip the current song."""
        state = self._get_state(ctx.guild.id)
        if not state.voice_client or not state.voice_client.is_playing():
            msg = await ctx.send(embed=warning("Not Playing", "Nothing is playing right now."))
            self.bot.loop.create_task(self._autoclean(ctx.message, msg))
            return

        state.voice_client.stop()   # triggers _play_next via after-callback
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
        for i, track in enumerate(state.queue, 1):
            lines.append(f"`{i}.` [{track.title}]({track.webpage}) — {track.duration} — {track.requester.mention}")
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
                embed=music_now_playing(t.title, t.webpage, t.duration, t.requester, t.thumbnail)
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
        track = await _extract_track(query, interaction.user)
    except Exception as exc:
        log.error("yt-dlp extraction failed (context menu): %s", exc)
        await interaction.followup.send(f"Couldn't find that: {str(exc)[:150]}", ephemeral=True)
        return

    if state.voice_client.is_playing() or state.current:
        state.queue.append(track)
        await interaction.followup.send(
            f"Queued **{track.title}** (position #{len(state.queue)}).", ephemeral=True
        )
    else:
        state.current = track
        state.now_playing_channel = interaction.channel
        music_cog._start_stream(guild_id)
        await interaction.followup.send(f"Now playing **{track.title}**.", ephemeral=True)


# ── Setup ────────────────────────────────────────────────────────────────────

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Music(bot))

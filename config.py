"""
╔══════════════════════════════════════════════════════════════════════════════╗
║                          config.py  —  CONFIGURATION                        ║
║                                                                              ║
║  ▶  ALL bot settings live here.  Fill in every section marked  ◀ EDIT.     ║
║  ▶  SECRETS (token, passwords, API keys) do NOT go in this file.            ║
║     They are read from the environment: a .env file, `docker run            ║
║     --env-file`, or Docker secrets.  See .env.example and the README.       ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# Load a .env file if one exists. Real environment variables win over it.
load_dotenv()


def _secret(name: str) -> str:
    """Read a secret without ever hard-coding it.

    Looked up in this order, first hit wins:
      1. the environment variable NAME        (.env, --env-file, compose)
      2. a file named by NAME_FILE            (e.g. DISCORD_TOKEN_FILE=/path)
      3. /run/secrets/name                    (Docker / compose secrets)
    Returns "" when none is set, so optional features can switch themselves off.
    """
    value = os.getenv(name, "").strip()
    if value:
        return value
    candidates = [os.getenv(f"{name}_FILE", ""), f"/run/secrets/{name.lower()}"]
    for path in filter(None, candidates):
        try:
            return Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            continue
    return ""

# ══════════════════════════════════════════════════════════════════════════════
# 1.  DISCORD SETTINGS
# ══════════════════════════════════════════════════════════════════════════════

# SECRET — set DISCORD_TOKEN in .env (never here). Required: main.py refuses
# to start without it. Get it from https://discord.com/developers → Bot.
DISCORD_TOKEN: str = _secret("DISCORD_TOKEN")

# ◀ EDIT ▶  The character(s) that prefix every command (e.g. "!", "?", "mc!")
COMMAND_PREFIX: str = "!"

# ◀ EDIT ▶  The numeric ID of the text channel where MC events are logged.
#           Right-click the channel → Copy Channel ID (Developer Mode required).
LOG_CHANNEL_ID: int = int(os.getenv("LOG_CHANNEL_ID", "1501845378905931899"))

# ◀ EDIT ▶  The numeric ID of the text channel used for the Discord↔MC bridge.
#           Messages sent here are forwarded to Minecraft chat via RCON.
BRIDGE_CHANNEL_ID: int = int(os.getenv("BRIDGE_CHANNEL_ID", "1501846493831893022"))

# ◀ EDIT ▶  ID(s) of roles allowed to run privileged commands (!stop, !cleanup…)
ADMIN_ROLE_IDS: list[int] = [
    int(os.getenv("ADMIN_ROLE_ID", "1029705930364960788")),
    # Add more role IDs as needed, e.g.: 987654321098765432
]

# Discord Gateway Intents — only change if you know what you're doing
INTENTS_CONFIG: dict = {
    "message_content": True,   # Required for prefix commands
    "members":         True,   # Required for join/leave events
    "guilds":          True,
    "voice_states":    True,   # Required for music / voice channel tracking
    "presences":       True,
}


# ══════════════════════════════════════════════════════════════════════════════
# 2.  MINECRAFT SERVER SETTINGS
# ══════════════════════════════════════════════════════════════════════════════
#
#   ┌─────────────────┬──────────────────────────────────────────────────────┐
#   │  MC_SERVER_IP   │ Your server's IP address or hostname.                │
#   │                 │ If running locally: "127.0.0.1" or "localhost".      │
#   │                 │ If hosted remotely: e.g. "play.myserver.net".        │
#   ├─────────────────┼──────────────────────────────────────────────────────┤
#   │  MC_SERVER_PORT │ Default Java Edition port is 25565.                  │
#   │                 │ Check server.properties → "server-port".             │
#   ├─────────────────┼──────────────────────────────────────────────────────┤
#   │  QUERY_PORT     │ Must match server.properties → "query.port".         │
#   │                 │ Also set "enable-query=true" in server.properties.   │
#   ├─────────────────┼──────────────────────────────────────────────────────┤
#   │  RCON_PORT      │ Must match server.properties → "rcon.port".          │
#   │                 │ Also set "enable-rcon=true" in server.properties.    │
#   ├─────────────────┼──────────────────────────────────────────────────────┤
#   │  RCON_PASSWORD  │ Must match server.properties → "rcon.password".      │
#   │                 │ Choose a STRONG password — RCON has full server ops! │
#   └─────────────────┴──────────────────────────────────────────────────────┘
#
#   NOTE: MC_LOG_PATH has been removed.
#   Join/leave/advancement/chat events are now handled entirely by the
#   Discord Integration mod (ErdbeerbaerLP).  Our bot only uses mcstatus
#   for server health polling and mcrcon for admin commands.

# Master switch for everything Minecraft: status polling, RCON commands and the
# chat bridge. Off by default; set MINECRAFT_ENABLED=true in .env once there is
# a server to talk to.
MINECRAFT_ENABLED: bool = os.getenv("MINECRAFT_ENABLED", "false").strip().lower() == "true"

# ◀ EDIT ▶
MC_SERVER_IP: str   = os.getenv("MC_SERVER_IP",   "192.168.0.51")
MC_SERVER_PORT: int = int(os.getenv("MC_SERVER_PORT", "23232"))
QUERY_PORT: int     = int(os.getenv("QUERY_PORT",    "23232"))
RCON_PORT: int      = int(os.getenv("RCON_PORT",     "25575"))

# SECRET — set RCON_PASSWORD in .env. Must match rcon.password in
# server.properties. Left blank, RCON commands fail with an auth error.
RCON_PASSWORD: str  = _secret("RCON_PASSWORD")

# How often (seconds) the background task polls the MC server for online/offline status
MC_POLL_INTERVAL: int = 60


# ══════════════════════════════════════════════════════════════════════════════
# 2b.  DISCORD INTEGRATION MOD SETTINGS  (ErdbeerbaerLP)
# ══════════════════════════════════════════════════════════════════════════════
#
#   The Discord Integration Forge mod handles all MC<->Discord event relay
#   (chat, join/leave, advancements, deaths) using its own bot token and
#   webhook.  Configure the mod's TOML file on the Minecraft server, NOT here.
#
#   Mod config location on your MC server:
#     <server root>/config/discordintegration.toml
#
#   Minimum mod config you need to set:
#   ┌──────────────────────┬────────────────────────────────────────────────┐
#   │  botToken            │ Your Discord bot token (same one as this bot,  │
#   │                      │ OR a second dedicated bot — either works).      │
#   ├──────────────────────┼────────────────────────────────────────────────┤
#   │  botChannel          │ The Discord channel ID where MC events appear.  │
#   │                      │ Should match BRIDGE_CHANNEL_ID above.           │
#   ├──────────────────────┼────────────────────────────────────────────────┤
#   │  webhook.enable      │ Set to true to use webhook mode (player faces,  │
#   │                      │ custom names).  The mod creates the webhook.    │
#   └──────────────────────┴────────────────────────────────────────────────┘
#
#   See the full sample config at the bottom of this file.
#
#   DISCORD_INTEGRATION_CHANNEL_ID must match the channel ID you put in
#   the mod's botChannel field.  Our bot uses this to avoid double-posting
#   when it receives webhook messages from the mod in that channel.

# ◀ EDIT ▶  Same value as botChannel in discordintegration.toml
DISCORD_INTEGRATION_CHANNEL_ID: int = int(
    os.getenv("DISCORD_INTEGRATION_CHANNEL_ID", "0")
)


# ══════════════════════════════════════════════════════════════════════════════
# 3.  MUSIC SETTINGS
# ══════════════════════════════════════════════════════════════════════════════

# Maximum songs allowed in a queue per guild
QUEUE_MAX_SIZE: int = 50

# Volume (0–100).  Users can override with !volume <n>
# 100 is the source's full loudness, which is a lot in a voice channel.
DEFAULT_VOLUME: int = 25

# Seconds of inactivity before the bot auto-disconnects from voice
VOICE_TIMEOUT: int = 300

# ── Playlists ─────────────────────────────────────────────────────────────────
#
#   !playlist <url>  queues a whole playlist/album at once.  Sources:
#     • YouTube / SoundCloud / anything yt-dlp understands  — works out of
#       the box, no credentials needed.
#     • Spotify playlists, albums and tracks — Spotify does not allow
#       streaming its audio, so the bot reads the *track list* from the
#       Spotify API and then plays each song from YouTube.  That needs a
#       free app registered at https://developer.spotify.com/dashboard
#       (Client ID + Client Secret; no user login / redirect URI required).

# Hard cap on how many tracks a single playlist may add to the queue.
# QUEUE_MAX_SIZE still applies on top of this.
PLAYLIST_MAX_TRACKS: int = 100

# ◀ EDIT ▶  Spotify app credentials (leave blank to disable Spotify links)
#   Note: Spotify serves album and track contents to client-credentials apps,
#   but refuses playlist contents (401) and blocks its editorial playlists
#   (404). Playlist links need extended quota mode or user OAuth; YouTube
#   playlists have no such limit. See the README.
SPOTIFY_CLIENT_ID: str     = _secret("SPOTIFY_CLIENT_ID")
SPOTIFY_CLIENT_SECRET: str = _secret("SPOTIFY_CLIENT_SECRET")

# Derived — the music cog uses this to decide whether to accept Spotify URLs
SPOTIFY_ENABLED: bool = bool(SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET)


# ══════════════════════════════════════════════════════════════════════════════
# 3d.  PRESENCE SETTINGS
# ══════════════════════════════════════════════════════════════════════════════
#
#   The status line under the bot's name. It follows what the bot is doing:
#   the current track while music plays, otherwise the Minecraft player
#   count, otherwise PRESENCE_DEFAULT_TEXT.

PRESENCE_ENABLED: bool = os.getenv("PRESENCE_ENABLED", "true").lower() != "false"

# ◀ EDIT ▶  Idle lines, cycled every PRESENCE_ROTATE_MINUTES.
#   Each entry is (verb, text). Valid verbs: playing, watching, listening,
#   competing, custom. "custom" shows the text alone, with no verb.
#
#   IMPORTANT — write text that reads on its own. Discord does NOT always
#   show the verb: the profile card displays the bare name, so a line like
#   ("watching", "for hot chips") reads "for hot chips" there, which
#   is a fragment. Every line below works both ways:
#       "your shiny things"  /  "Watching your shiny things"
#   Also note Discord supplies the "in" for competing, so write "the race",
#   not "in the race".
#
#   When the Minecraft server is up, its player count joins this rotation,
#   so the status line alternates between jokes and something real.
PRESENCE_IDLE_MESSAGES: list[tuple[str, str]] = [
    ("listening", "the dawn chorus"),
    ("watching",  "nervous cyclists"),
    ("playing",   "swooping season (try !help)"),
    ("watching",  "your shiny things"),
    ("playing",   "hard to get with a hot chip"),
    ("listening", "warbles from the gum tree"),
    ("competing", "the backyard singing contest"),
    ("custom",    "Swooping your ass"),
]

# Minutes between idle rotations. Discord rate-limits presence updates, so
# keep this in minutes rather than seconds.
PRESENCE_ROTATE_MINUTES: int = int(os.getenv("PRESENCE_ROTATE_MINUTES", "10"))

# Last-resort text if PRESENCE_IDLE_MESSAGES is emptied out
PRESENCE_DEFAULT_TEXT: str = os.getenv("PRESENCE_DEFAULT_TEXT", "your shiny things | !help")


# ══════════════════════════════════════════════════════════════════════════════
# 3c.  DAILY ANNOUNCEMENT SETTINGS
# ══════════════════════════════════════════════════════════════════════════════
#
#   Posts one message a day with the weather for each city below and the top
#   headlines for each news topic.  Both sources are free and keyless:
#     • Weather — Open-Meteo (no API key, no signup). All cities are fetched
#       in a single request.
#     • News — Google News RSS. Each topic is a search query, so you can add,
#       remove or reword topics freely.

# Master switch for the daily post (!announce still works when this is off)
ANNOUNCE_ENABLED: bool = os.getenv("ANNOUNCE_ENABLED", "true").lower() != "false"

# ◀ EDIT ▶  Channel the daily announcement is posted to.
#   Leave it at 0 to use each server's default (system) channel, falling back
#   to the first channel the bot can post in. Set ANNOUNCE_ENABLED=false to
#   turn the scheduled post off entirely.
ANNOUNCE_CHANNEL_ID: int = int(os.getenv("ANNOUNCE_CHANNEL_ID", "1550086358477832272"))

# ◀ EDIT ▶  Local time of day to post, in ANNOUNCE_TIMEZONE (24-hour clock)
ANNOUNCE_HOUR: int   = int(os.getenv("ANNOUNCE_HOUR", "7"))
ANNOUNCE_MINUTE: int = int(os.getenv("ANNOUNCE_MINUTE", "0"))

# IANA timezone name. NSW and the ACT share Australia/Sydney, DST included.
ANNOUNCE_TIMEZONE: str = os.getenv("ANNOUNCE_TIMEZONE", "Australia/Sydney")

# Cities in the weather section, as (label, latitude, longitude).
# Coordinates are pinned rather than geocoded at runtime: it saves a request
# and avoids "Newcastle" resolving to Newcastle upon Tyne in the UK.
WEATHER_LOCATIONS: list[tuple[str, float, float]] = [
    ("Canberra",  -35.28346, 149.12807),
    ("Sydney",    -33.86785, 151.20732),
    ("Newcastle", -32.92953, 151.78010),
]

# "celsius" or "fahrenheit"
WEATHER_UNITS: str = os.getenv("WEATHER_UNITS", "celsius")

# News topics, as label → (Google News query, locale).
#   • "when:1d" limits results to the last 24 hours.
#   • The locale matters: searching US politics from the AU locale returns
#     stories about the *Australian* Senate, so each topic sets its own.
NEWS_LOCALE_AU: str = "hl=en-AU&gl=AU&ceid=AU:en"
NEWS_LOCALE_US: str = "hl=en-US&gl=US&ceid=US:en"

NEWS_TOPICS: dict[str, tuple[str, str]] = {
    "🇦🇺  Australian Politics": (
        '("federal parliament" OR "australian politics" OR Albanese) when:1d',
        NEWS_LOCALE_AU,
    ),
    "🇺🇸  US Politics": (
        '("white house" OR congress OR "US politics" OR senate) when:1d',
        NEWS_LOCALE_US,
    ),
    "🇺🇦  Ukraine": (
        "Ukraine when:1d",
        NEWS_LOCALE_AU,
    ),
    "💻  Tech": (
        '(technology OR "tech industry" OR AI OR software) when:1d',
        NEWS_LOCALE_US,
    ),
}

# Headlines shown per topic
NEWS_ARTICLES_PER_TOPIC: int = 5


# ══════════════════════════════════════════════════════════════════════════════
# 3e.  QUOTES, FREE GAMES AND GAME NIGHTS
# ══════════════════════════════════════════════════════════════════════════════

# Folder for the bot's database (saved quotes, game nights, games announced).
# In Docker this must be a volume, or every rebuild starts from nothing.
DATA_DIR: str = os.getenv("DATA_DIR", "data")

# Post when a game goes free on Epic or Steam. Source: gamerpower.com, no key.
FREEGAMES_ENABLED: bool = os.getenv("FREEGAMES_ENABLED", "true").lower() != "false"

# Channel for those posts. 0 = the same place as the daily brief.
FREEGAMES_CHANNEL_ID: int = int(os.getenv("FREEGAMES_CHANNEL_ID", "0"))

# Hours between checks
FREEGAMES_CHECK_HOURS: int = int(os.getenv("FREEGAMES_CHECK_HOURS", "3"))

# How long a game night's Discord event lasts (Discord requires an end time)
GAMENIGHT_EVENT_HOURS: int = 3


# ══════════════════════════════════════════════════════════════════════════════
# 3b.  AI SETTINGS
# ══════════════════════════════════════════════════════════════════════════════
#
#   The AI cog powers  !ask , !summarize  and @mention replies.
#
#   ┌────────────┬─────────────────────────────────────────────────────────┐
#   │  ollama    │ FREE.  A model running on a machine you own (the Mac    │
#   │            │ Mini).  No API key, no per-message cost, no rate limit, │
#   │            │ and nothing leaves your network.  That machine has to   │
#   │            │ be awake with `ollama serve` running.                   │
#   ├────────────┼─────────────────────────────────────────────────────────┤
#   │  anthropic │ PAID.  Anthropic's Claude API — better answers, nothing │
#   │            │ to host.  Needs credits at console.anthropic.com; a     │
#   │            │ claude.ai subscription does NOT cover API use.          │
#   └────────────┴─────────────────────────────────────────────────────────┘
#
#   Switching is one line in .env:  AI_PROVIDER=ollama  /  =anthropic
#   !aiinfo reports which one is live and whether it's answering.

# Set False to leave the AI cog unloaded entirely
AI_ENABLED: bool = os.getenv("AI_ENABLED", "true").lower() != "false"

# ◀ EDIT ▶  Which backend answers:  "ollama" (free, self-hosted) | "anthropic"
AI_PROVIDER: str = os.getenv("AI_PROVIDER", "ollama")

# ── Ollama (free, self-hosted) ────────────────────────────────────────────────
#
#   OLLAMA_HOST is the machine running `ollama serve` — the Mac Mini.
#   Use its LAN IP, not localhost, since the bot runs on a different box.
#   Give that Mac a static/reserved IP or the address will drift.
#
#   On the Mac Mini, Ollama must be told to listen beyond loopback:
#     launchctl setenv OLLAMA_HOST "0.0.0.0"     (then restart Ollama)
#
#   Never port-forward 11434 to the internet — Ollama has no authentication.

OLLAMA_HOST: str = os.getenv("OLLAMA_HOST", "192.168.0.60")
OLLAMA_PORT: int = int(os.getenv("OLLAMA_PORT", "11434"))
OLLAMA_BASE_URL: str = os.getenv(
    "OLLAMA_BASE_URL", f"http://{OLLAMA_HOST}:{OLLAMA_PORT}/v1"
)

# ◀ EDIT ▶  Must be a model you've `ollama pull`-ed on that machine.
#           See the README for which size suits your Mac Mini.
OLLAMA_MODEL: str = os.getenv("OLLAMA_MODEL", "llama3.1:8b")

# Only needed if you point OLLAMA_BASE_URL at a hosted OpenAI-compatible
# service (Groq, OpenRouter, …) instead of your own Ollama box.
OLLAMA_API_KEY: str = _secret("OLLAMA_API_KEY")

# ── Anthropic (paid) ──────────────────────────────────────────────────────────

# SECRET — keep it in .env only
ANTHROPIC_API_KEY: str = _secret("ANTHROPIC_API_KEY")

# claude-sonnet-5 is cheaper for heavy use; claude-haiku-4-5 cheaper still.
AI_MODEL: str = os.getenv("AI_MODEL", "claude-opus-5")

# Reasoning depth / token spend:  low | medium | high | xhigh | max
AI_EFFORT: str = os.getenv("AI_EFFORT", "low")

# ── Shared ────────────────────────────────────────────────────────────────────

# Cap on a single reply (~4000 tokens ≈ two full Discord messages)
AI_MAX_TOKENS: int = int(os.getenv("AI_MAX_TOKENS", "4000"))

# Seconds to wait for a reply.  A local model on older hardware is slow to
# answer — and slower still on the first request, while it loads into RAM.
AI_TIMEOUT: float = float(os.getenv("AI_TIMEOUT", "180"))

# Ceiling on how much text we send in one prompt (mainly !summarize).
# Roughly 4 characters per token: 12000 chars ≈ 3000 tokens, which fits
# inside Ollama's default 4096-token context with room for the reply.
# Raise BOTH this and OLLAMA_CONTEXT_LENGTH on the server if you want more.
AI_MAX_INPUT_CHARS: int = int(os.getenv("AI_MAX_INPUT_CHARS", "12000"))

# How many user+assistant exchanges the bot remembers per channel
# (in memory only — cleared on restart or with !aireset)
AI_HISTORY_TURNS: int = int(os.getenv("AI_HISTORY_TURNS", "8"))

# Restrict AI commands to specific channels.  Empty list = allow everywhere.
AI_ALLOWED_CHANNEL_IDS: list[int] = [
    int(cid) for cid in os.getenv("AI_ALLOWED_CHANNEL_IDS", "").split(",") if cid.strip()
]

# ◀ EDIT ▶  The bot's personality / ground rules
AI_SYSTEM_PROMPT: str = os.getenv(
    "AI_SYSTEM_PROMPT",
    "You are a friendly, concise assistant for a Minecraft community's Discord "
    "server. You know Minecraft well — recipes, redstone, mods, server admin — "
    "but you can help with anything. Be direct and skip filler.",
)


# ══════════════════════════════════════════════════════════════════════════════
# 4.  AUTO-CLEANUP SETTINGS
# ══════════════════════════════════════════════════════════════════════════════

# Delete bot command messages after this many seconds (0 = disabled)
CLEANUP_DELAY: int = 10

# Maximum messages to bulk-delete in one !cleanup call
CLEANUP_MAX_MESSAGES: int = 100


# ══════════════════════════════════════════════════════════════════════════════
# 5.  EMBED COLOUR PALETTE
# ══════════════════════════════════════════════════════════════════════════════
#     Feel free to customise — values are 0xRRGGBB hex integers.

class Colors:
    SUCCESS     = 0x2ECC71   # green
    ERROR       = 0xE74C3C   # red
    WARNING     = 0xF39C12   # orange
    INFO        = 0x3498DB   # blue
    MINECRAFT   = 0x5B8C3E   # grass-green
    MUSIC       = 0x9B59B6   # purple
    JOIN        = 0x1ABC9C   # teal
    LEAVE       = 0xE67E22   # amber
    ACHIEVEMENT = 0xF1C40F   # gold
    BRIDGE      = 0x34495E   # dark-grey
    QUOTE       = 0xF1C40F   # gold
    FREE_GAME   = 0x2ECC71   # green
    GAME_NIGHT  = 0x5865F2   # blurple
    STATUS      = 0x2C3E50   # navy
    AI          = 0xD97757   # claude clay


# ══════════════════════════════════════════════════════════════════════════════
# 6.  .env TEMPLATE  →  see .env.example in the project root
# ══════════════════════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════════════════════
# 7.  DISCORD INTEGRATION MOD — discordintegration.toml SAMPLE
# ══════════════════════════════════════════════════════════════════════════════
#   Place this file at:  <MC server root>/config/discordintegration.toml
#   The mod generates a default on first launch — these are the key fields
#   you MUST customise.
#
# [general]
# botToken = "YOUR_DISCORD_BOT_TOKEN_HERE"
# botChannel = "123456789012345679"       # same as BRIDGE_CHANNEL_ID
# enableUpdateChecker = true
# allowWebhookMessages = true             # lets our bot's RCON messages pass through
#
# [webhook]
# enable = true                           # shows player faces + real usernames
# serverAvatarURL = "https://raw.githubusercontent.com/ErdbeerbaerLP/Discord-Chat-Integration/master/images/srv.png"
# serverName = "My MC Server"
#
# [messages]
# playerJoin  = "**%player%** joined the game"
# playerLeave = "**%player%** left the game"
# playerDeath = "**%player%** %death_message%"
# advancement = "**%player%** earned the advancement **%advancement%**"
# serverStart = "Server is now **online** 🟢"
# serverStop  = "Server is now **offline** 🔴"
# ══════════════════════════════════════════════════════════════════════════════

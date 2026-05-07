"""
╔══════════════════════════════════════════════════════════════════════════════╗
║                          config.py  —  CONFIGURATION                        ║
║                                                                              ║
║  ▶  ALL bot settings live here.  Fill in every section marked  ◀ EDIT.     ║
║  ▶  Never commit your real token / passwords to version control!            ║
║     Consider using python-dotenv + a .env file instead (see bottom).        ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

import os
from dotenv import load_dotenv           # pip install python-dotenv

# Load a .env file if one exists (optional but recommended)
load_dotenv()

# ══════════════════════════════════════════════════════════════════════════════
# 1.  DISCORD SETTINGS
# ══════════════════════════════════════════════════════════════════════════════

# ◀ EDIT ▶  Paste your Discord bot token from https://discord.com/developers
DISCORD_TOKEN: str = os.getenv("DISCORD_TOKEN", "MTI0NDA5MTM4NTc0NjAzNDc4OA.Ghx9tj.f93i7YTXvUWuwIe3zWmICZZIe9PRLMiIzgINj4")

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
#   How to find these values:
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
#   ├─────────────────┼──────────────────────────────────────────────────────┤
#   │  MC_LOG_PATH    │ Absolute path to latest.log on the SAME machine.     │
#   │                 │ Typical paths:                                        │
#   │                 │   Linux:   /opt/minecraft/logs/latest.log            │
#   │                 │   Windows: C:\MC_Server\logs\latest.log              │
#   │                 │ Leave blank ("") to disable log-based achievement    │
#   │                 │ detection (RCON fallback will still work).           │
#   └─────────────────┴──────────────────────────────────────────────────────┘

# ◀ EDIT ▶
MC_SERVER_IP: str   = os.getenv("MC_SERVER_IP",   "192.168.0.51")
MC_SERVER_PORT: int = int(os.getenv("MC_SERVER_PORT", "23232"))
QUERY_PORT: int     = int(os.getenv("QUERY_PORT",    "25565"))
RCON_PORT: int      = int(os.getenv("RCON_PORT",     "25575"))

# ◀ EDIT ▶  This MUST match rcon.password in server.properties
RCON_PASSWORD: str  = os.getenv("RCON_PASSWORD", "SHXAhHGysKQW2rTYua4B")

# ◀ EDIT ▶  Full path to the server's latest.log file (or "" to disable)
MC_LOG_PATH: str    = os.getenv("MC_LOG_PATH", "")

# How often (seconds) the background task polls the MC server
MC_POLL_INTERVAL: int = 3600


# ══════════════════════════════════════════════════════════════════════════════
# 3.  MUSIC SETTINGS
# ══════════════════════════════════════════════════════════════════════════════

# Maximum songs allowed in a queue per guild
QUEUE_MAX_SIZE: int = 50

# Volume (0–100).  Users can override with !volume <n>
DEFAULT_VOLUME: int = 50

# Seconds of inactivity before the bot auto-disconnects from voice
VOICE_TIMEOUT: int = 300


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
    STATUS      = 0x2C3E50   # navy


# ══════════════════════════════════════════════════════════════════════════════
# 6.  .env TEMPLATE  (copy to a file called ".env" in your project root)
# ══════════════════════════════════════════════════════════════════════════════
"""
DISCORD_TOKEN=your_discord_token_here
LOG_CHANNEL_ID=123456789012345678
BRIDGE_CHANNEL_ID=123456789012345679
ADMIN_ROLE_ID=123456789012345680
MC_SERVER_IP=play.yourserver.net
MC_SERVER_PORT=25565
QUERY_PORT=25565
RCON_PORT=25575
RCON_PASSWORD=super_secret_password
MC_LOG_PATH=/opt/minecraft/logs/latest.log
"""

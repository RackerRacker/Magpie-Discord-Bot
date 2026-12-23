"""
╔══════════════════════════════════════════════════════════════╗
║                      MAGPIE  —  main.py                      ║
║  Entry-point: loads all Cogs and starts the bot.             ║
╚══════════════════════════════════════════════════════════════╝
"""

import asyncio
import logging
import sys

import discord
from discord.ext import commands

from config import (
    DISCORD_TOKEN,
    COMMAND_PREFIX,
    LOG_CHANNEL_ID,
    INTENTS_CONFIG,
    MINECRAFT_ENABLED,
)
from music.cog import MusicControls
from utils.presence import presence

# ─── Logging Setup ────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("bot.log", encoding="utf-8"),
    ],
)
log = logging.getLogger("bot.main")

# ─── Intents ──────────────────────────────────────────────────────────────────
intents = discord.Intents.default()
intents.message_content  = INTENTS_CONFIG["message_content"]
intents.members          = INTENTS_CONFIG["members"]
intents.guilds           = INTENTS_CONFIG["guilds"]
intents.voice_states     = INTENTS_CONFIG["voice_states"]
intents.presences        = INTENTS_CONFIG["presences"]


# ─── Bot Subclass ──────────────────────────────────────────────────────────────
class MCDiscordBot(commands.Bot):
    """Custom Bot subclass with startup/teardown hooks."""

    def __init__(self) -> None:
        super().__init__(
            command_prefix=COMMAND_PREFIX,
            intents=intents,
            help_command=None,          # We supply our own help embed
            case_insensitive=True,
        )

    # ------------------------------------------------------------------
    async def setup_hook(self) -> None:
        """Called once before the bot connects — loads all Cogs.

        Extension paths map to the folder structure:
          music.cog          →  music/cog.py
          minecraft.cog      →  minecraft/cog.py
          minecraft.bridge   →  minecraft/bridge.py
          utility.cog        →  utility/cog.py
          announce.cog       →  announce/cog.py
          quotes.cog         →  quotes/cog.py
          freegames.cog      →  freegames/cog.py
          gamenight.cog      →  gamenight/cog.py

        The two Minecraft cogs only load when MINECRAFT_ENABLED is true.

        A cog that fails to load is logged and skipped so the rest of the
        bot still comes up.
        """
        cogs = [
            "music.cog",
            "utility.cog",
            "announce.cog",
            "quotes.cog",
            "freegames.cog",
            "gamenight.cog",
        ]
        if MINECRAFT_ENABLED:
            cogs += ["minecraft.cog", "minecraft.bridge"]
        else:
            log.info("Minecraft features disabled (MINECRAFT_ENABLED is not true)")

        for cog in cogs:
            try:
                await self.load_extension(cog)
                log.info("✅  Loaded cog: %s", cog)
            except Exception as exc:
                log.error("❌  Failed to load cog %s: %s", cog, exc)

        # Register the persistent music player view so its buttons keep
        # responding after a bot restart (custom_ids make interactions
        # dispatch to the right callback without needing the original
        # message object). One instance serves every guild — see the
        # MusicControls docstring in music/cog.py.
        music_cog = self.get_cog("Music")
        if music_cog:
            self.add_view(MusicControls(music_cog))
            log.info("✅  Registered persistent music player view")

        # Push the right-click menu commands ("Queue this", "Save quote")
        # to Discord. Safe to call on every startup —
        # Discord no-ops if nothing changed.
        try:
            synced = await self.tree.sync()
            log.info("✅  Synced %d application command(s)", len(synced))
        except Exception as exc:
            log.error("❌  Failed to sync application commands: %s", exc)

    # ------------------------------------------------------------------
    async def on_ready(self) -> None:
        guild_count = len(self.guilds)

        log.info("━" * 50)
        log.info("🤖  Logged in as %s (ID: %s)", self.user, self.user.id)
        log.info("📡  Connected to %d guild(s)", guild_count)
        log.info("━" * 50)

        # The presence manager owns the status line from here on: the music
        # and Minecraft cogs update it as things happen, and this sets the
        # idle default (and restores it after a reconnect).
        await presence(self).refresh()

    # ------------------------------------------------------------------
    async def on_command_error(
        self, ctx: commands.Context, error: commands.CommandError
    ) -> None:
        """Global error handler — surfaces friendly messages."""
        if isinstance(error, commands.CommandNotFound):
            return  # silently ignore unknown commands

        if isinstance(error, commands.MissingRequiredArgument):
            await ctx.send(
                embed=discord.Embed(
                    description=f"⚠️ Missing argument: `{error.param.name}`",
                    color=discord.Color.orange(),
                )
            )
        elif isinstance(error, commands.NoPrivateMessage):
            await ctx.send(
                embed=discord.Embed(
                    description="⚠️ That only works in a server, not in a DM.",
                    color=discord.Color.orange(),
                )
            )
        elif isinstance(error, commands.CheckFailure):
            await ctx.send(
                embed=discord.Embed(
                    description="🚫 You don't have permission to use this command.",
                    color=discord.Color.red(),
                )
            )
        else:
            log.error("Unhandled error in command '%s': %s", ctx.command, error)
            await ctx.send(
                embed=discord.Embed(
                    description=f"❌ An unexpected error occurred:\n```{error}```",
                    color=discord.Color.red(),
                )
            )


# ─── Entry-point ──────────────────────────────────────────────────────────────
async def main() -> None:
    bot = MCDiscordBot()
    async with bot:
        await bot.start(DISCORD_TOKEN)


if __name__ == "__main__":
    if not DISCORD_TOKEN:
        log.critical(
            "DISCORD_TOKEN is not set. Put it in a .env file next to main.py "
            "(copy .env.example), pass it with `docker run --env-file .env`, "
            "or mount it as a Docker secret. See the README."
        )
        sys.exit(1)
    asyncio.run(main())

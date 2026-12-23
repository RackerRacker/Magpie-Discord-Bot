"""
quotes/cog.py  —  The server's quote book
═══════════════════════════════════════════════════════════════
  • Right-click a message → Apps → Save quote
  • !quote [@user | number | words]  — a matching quote, random if several
  • !quotes                          — how many are saved, and whose
  • !delquote <number>               — remove one (whoever said or saved it,
                                       or an admin)

A quote remembers the channel it came from, and only someone who can read
that channel can bring it up.
═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.embeds import info, quote_card, success, warning
from utils.guilds import is_admin
from utils.store import database

log = logging.getLogger("bot.quotes")

# Room for the attribution line inside Discord's 4096-character limit.
MAX_QUOTE_LENGTH = 3500


class Quotes(commands.Cog):
    """💬 Save and replay the best things people say."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.db = database()
        self._save_menu = app_commands.ContextMenu(name="Save quote", callback=self.save_quote)

    async def cog_load(self) -> None:
        self.bot.tree.add_command(self._save_menu)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self._save_menu.name, type=self._save_menu.type)

    async def cog_check(self, ctx: commands.Context) -> bool:
        if ctx.guild is None:
            raise commands.NoPrivateMessage()
        return True

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _card(self, guild: discord.Guild, row: sqlite3.Row) -> discord.Embed:
        member = guild.get_member(row["author_id"])
        return quote_card(
            row["id"],
            row["content"],
            member.display_name if member else row["author_name"],
            row["jump_url"],
            row["said_at"],
            member.display_avatar.url if member else "",
        )

    @staticmethod
    def _can_see(member: discord.Member, row: sqlite3.Row) -> bool:
        channel = member.guild.get_channel_or_thread(row["channel_id"])
        if channel is None:
            # Deleted, or an archived thread: nothing left to check against.
            return is_admin(member)
        return channel.permissions_for(member).read_message_history

    # ── Saving ────────────────────────────────────────────────────────────────

    async def save_quote(
        self, interaction: discord.Interaction, message: discord.Message
    ) -> None:
        content = message.content.strip()
        if interaction.guild_id is None:
            problem = "Quotes only work in a server."
        elif not content:
            problem = "That message has no text to quote."
        elif len(content) > MAX_QUOTE_LENGTH:
            problem = "That message is too long to be a quote."
        else:
            problem = None
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return

        try:
            with self.db:
                number = self.db.execute(
                    "INSERT INTO quotes (guild_id, channel_id, message_id, author_id,"
                    " author_name, content, jump_url, said_at, saved_by)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        interaction.guild_id, message.channel.id, message.id,
                        message.author.id, message.author.display_name, content,
                        message.jump_url, int(message.created_at.timestamp()),
                        interaction.user.id,
                    ),
                ).lastrowid
        except sqlite3.IntegrityError:
            await interaction.response.send_message("That one's already saved.", ephemeral=True)
            return

        row = self.db.execute("SELECT * FROM quotes WHERE id = ?", (number,)).fetchone()
        # Posted publicly, so whoever said it knows it was saved.
        await interaction.response.send_message(embed=self._card(interaction.guild, row))

    # ── Commands ──────────────────────────────────────────────────────────────

    @commands.command(name="quote")
    async def quote(self, ctx: commands.Context, *, search: Optional[str] = None) -> None:
        """Bring back a saved quote.  Usage: !quote [@user | number | words]"""
        where, params = "guild_id = ?", [ctx.guild.id]
        if ctx.message.mentions:
            where += " AND author_id = ?"
            params.append(ctx.message.mentions[0].id)
        elif search and search.lstrip("#").isdecimal() and len(search) < 16:
            where += " AND id = ?"
            params.append(int(search.lstrip("#")))
        elif search:
            where += " AND (instr(lower(content), ?) OR instr(lower(author_name), ?))"
            params += [search.lower()] * 2

        rows = self.db.execute(f"SELECT * FROM quotes WHERE {where} ORDER BY random()", params)
        row = next((r for r in rows if self._can_see(ctx.author, r)), None)
        if row is None:
            await ctx.send(embed=info(
                "No Quotes Found",
                "Right-click a message, then **Apps → Save quote** to add one.",
            ))
            return
        await ctx.send(embed=self._card(ctx.guild, row))

    @commands.command(name="quotes")
    async def quotes(self, ctx: commands.Context) -> None:
        """Who has been quoted the most.  Usage: !quotes"""
        rows = self.db.execute(
            "SELECT author_id, count(*) AS total FROM quotes WHERE guild_id = ?"
            " GROUP BY author_id ORDER BY total DESC",
            (ctx.guild.id,),
        ).fetchall()
        if not rows:
            await ctx.send(embed=info("Quote Book", "No quotes saved yet."))
            return
        lines = [f"`{i}.` <@{r['author_id']}> — {r['total']}" for i, r in enumerate(rows[:10], 1)]
        total = sum(r["total"] for r in rows)
        await ctx.send(embed=info(
            "Quote Book", f"**{total}** saved. Most quoted:\n" + "\n".join(lines)
        ))

    @commands.command(name="delquote", aliases=["unquote"])
    async def delete_quote(self, ctx: commands.Context, number: int) -> None:
        """Remove a quote you said or saved.  Usage: !delquote 12"""
        row = self.db.execute(
            "SELECT * FROM quotes WHERE id = ? AND guild_id = ?", (number, ctx.guild.id)
        ).fetchone()
        if row is None:
            await ctx.send(embed=warning("No Such Quote", f"There's no quote #{number}."))
            return
        if ctx.author.id not in (row["author_id"], row["saved_by"]) and not is_admin(ctx.author):
            await ctx.send(embed=warning(
                "Not Yours", "Only whoever said it, whoever saved it, or an admin can remove it."
            ))
            return
        with self.db:
            self.db.execute("DELETE FROM quotes WHERE id = ?", (number,))
        await ctx.send(embed=success("Quote Removed", f"Quote #{number} is gone."))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Quotes(bot))

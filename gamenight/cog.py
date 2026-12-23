"""
gamenight/cog.py  —  Pick a game and a time together
═══════════════════════════════════════════════════════════════
  1. !gamenight, then "Plan it": type the games and times on offer.
  2. Everyone picks all the games and times that suit them.
  3. When voting closes (or the organiser presses "Lock it in"), the bot
     announces the winner, pings whoever can make that time and creates a
     Discord event.

Votes are stored, and the menus are re-registered at startup, so a restart
in the middle of a vote loses nothing.
═══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import datetime
import json
import logging
import time
from dataclasses import dataclass
from typing import Optional
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

from config import ANNOUNCE_TIMEZONE, GAMENIGHT_EVENT_HOURS
from gamenight.times import format_time, parse_time, zone_now
from utils.embeds import game_night, info
from utils.guilds import is_admin
from utils.store import database

log = logging.getLogger("bot.gamenight")

MAX_OPTIONS = 10
DEFAULT_VOTE_HOURS = 24
MAX_VOTE_HOURS = 24 * 14


@dataclass
class Night:
    id:         int
    guild_id:   int
    channel_id: int
    message_id: int
    creator_id: int
    games:      list[str]
    times:      list[int]              # Unix timestamps
    closes_at:  int
    votes:      dict[str, list[list[int]]]     # kind → option → user IDs

def pick_winner(votes: list[list[int]], allowed: Optional[list[bool]] = None) -> Optional[int]:
    """Index of the most-voted option, the earliest listed on a tie."""
    best = None
    for index, voters in enumerate(votes):
        if not voters or (allowed and not allowed[index]):
            continue
        if best is None or len(voters) > len(votes[best]):
            best = index
    return best


def _voters(user_ids: list[int], limit: int = 6) -> str:
    names = " ".join(f"<@{user_id}>" for user_id in user_ids[:limit])
    return names + (f" +{len(user_ids) - limit}" if len(user_ids) > limit else "")


def vote_embed(night: Night) -> discord.Embed:
    def block(labels: list[str], votes: list[list[int]]) -> str:
        return "\n".join(
            f"**{len(voters)}** · {label}" + (f"  {_voters(voters)}" if voters else "")
            for label, voters in zip(labels, votes)
        )

    return game_night(
        f"<@{night.creator_id}> wants to play. Pick everything that suits you.\n\n"
        f"**Games**\n{block(night.games, night.votes['game'])}\n\n"
        f"**Times**\n{block([f'<t:{t}:F>' for t in night.times], night.votes['time'])}\n\n"
        f"Voting closes <t:{night.closes_at}:R>."
    )


# ── Planning form ─────────────────────────────────────────────────────────────

class PlanModal(discord.ui.Modal, title="Plan a game night"):
    games: discord.ui.TextInput = discord.ui.TextInput(
        label="Games, one per line",
        style=discord.TextStyle.paragraph,
        placeholder="Minecraft\nAmong Us",
        max_length=800,
    )
    times: discord.ui.TextInput = discord.ui.TextInput(
        label="Times, one per line",
        style=discord.TextStyle.paragraph,
        placeholder="fri 8pm\nsat 7:30pm\n27 dec 8pm",
        max_length=400,
    )
    hours: discord.ui.TextInput = discord.ui.TextInput(
        label="Hours to vote", default=str(DEFAULT_VOTE_HOURS), max_length=3
    )

    def __init__(self, cog: "Gamenight") -> None:
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            games, times, closes_at = read_plan(
                str(self.games), str(self.times), str(self.hours), zone_now(ANNOUNCE_TIMEZONE)
            )
        except ValueError as exc:
            await interaction.response.send_message(
                f"{exc}\nPress **Plan it** to try again.", ephemeral=True
            )
            return
        await self.cog.open_vote(interaction, games, times, closes_at)


def read_plan(
    games_text: str, times_text: str, hours_text: str, now: datetime.datetime
) -> tuple[list[str], list[int], int]:
    """Validate the form. Raises ValueError, worded for the organiser."""
    games = list(dict.fromkeys(g.strip()[:80] for g in games_text.splitlines() if g.strip()))
    lines = [line.strip() for line in times_text.splitlines() if line.strip()]
    times = sorted({int(parse_time(line, now).timestamp()) for line in lines})
    if not games or not times:
        raise ValueError("I need at least one game and one time.")
    if len(games) > MAX_OPTIONS or len(times) > MAX_OPTIONS:
        raise ValueError(f"That's too many options. The most is {MAX_OPTIONS} of each.")
    if not hours_text.strip().isdecimal() or not 1 <= int(hours_text) <= MAX_VOTE_HOURS:
        raise ValueError(f"Hours to vote must be from 1 to {MAX_VOTE_HOURS}.")

    # Close before the first option starts, so every option can still win.
    current = int(now.timestamp())
    latest_close = max(times[0] - 30 * 60, current + (times[0] - current) // 2)
    return games, times, min(current + int(hours_text) * 3600, latest_close)


class PlanButton(discord.ui.View):
    """Prefix commands can't open a form, so this button does it."""

    def __init__(self, cog: "Gamenight", owner_id: int) -> None:
        super().__init__(timeout=600)
        self.cog = cog
        self.owner_id = owner_id

    @discord.ui.button(label="Plan it", emoji="🎲", style=discord.ButtonStyle.primary)
    async def plan(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Type `!gamenight` to plan your own.", ephemeral=True
            )
            return
        await interaction.response.send_modal(PlanModal(self.cog))


# ── Voting ────────────────────────────────────────────────────────────────────

class VoteSelect(discord.ui.Select):
    def __init__(self, cog: "Gamenight", night: Night, kind: str) -> None:
        if kind == "game":
            labels, prompt = night.games, "Games you'd play"
        else:
            zone = ZoneInfo(ANNOUNCE_TIMEZONE)
            labels = [format_time(datetime.datetime.fromtimestamp(t, zone)) for t in night.times]
            prompt = "Times you can make"
        super().__init__(
            custom_id=f"gamenight:{night.id}:{kind}",
            placeholder=prompt,
            min_values=0,
            max_values=len(labels),
            options=[
                discord.SelectOption(label=label, value=str(i)) for i, label in enumerate(labels)
            ],
        )
        self.cog = cog
        self.night_id = night.id
        self.kind = kind

    async def callback(self, interaction: discord.Interaction) -> None:
        choices = [int(value) for value in self.values]
        if not self.cog.record_vote(self.night_id, interaction.user.id, self.kind, choices):
            await interaction.response.send_message("Voting has closed.", ephemeral=True)
            return
        await interaction.response.edit_message(embed=vote_embed(self.cog.load(self.night_id)))


class VoteView(discord.ui.View):
    def __init__(self, cog: "Gamenight", night: Night) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        self.night = night
        self.add_item(VoteSelect(cog, night, "game"))
        self.add_item(VoteSelect(cog, night, "time"))
        for label, style, action, handler in (
            ("Lock it in", discord.ButtonStyle.success, "lock", self._lock),
            ("Cancel", discord.ButtonStyle.secondary, "cancel", self._cancel),
        ):
            button = discord.ui.Button(
                label=label, style=style, custom_id=f"gamenight:{night.id}:{action}"
            )
            button.callback = handler
            self.add_item(button)

    async def _allowed(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.night.creator_id or is_admin(interaction.user):
            return True
        await interaction.response.send_message(
            "Only the organiser or an admin can do that.", ephemeral=True
        )
        return False

    async def _lock(self, interaction: discord.Interaction) -> None:
        if await self._allowed(interaction):
            await interaction.response.defer()
            await self.cog.finish(self.night.id)

    async def _cancel(self, interaction: discord.Interaction) -> None:
        if not await self._allowed(interaction):
            return
        if not self.cog.claim(self.night.id, "cancelled"):
            await interaction.response.send_message("Voting has closed.", ephemeral=True)
            return
        await interaction.response.edit_message(
            embed=game_night("The organiser called it off.", title="Game Night Cancelled"),
            view=None,
        )


# ── Cog ───────────────────────────────────────────────────────────────────────

class Gamenight(commands.Cog):
    """🎲 Vote on a game and a time, then get an event for it."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.db = database()

    async def cog_load(self) -> None:
        open_nights = self.db.execute(
            "SELECT id FROM game_nights WHERE status = 'open'"
        ).fetchall()
        for row in open_nights:
            night = self.load(row["id"])
            self.bot.add_view(VoteView(self, night), message_id=night.message_id)
        self.close_due.start()

    async def cog_unload(self) -> None:
        self.close_due.cancel()

    # ── Storage ───────────────────────────────────────────────────────────────

    def load(self, night_id: int) -> Night:
        row = self.db.execute("SELECT * FROM game_nights WHERE id = ?", (night_id,)).fetchone()
        games, times = json.loads(row["games"]), json.loads(row["times"])
        votes: dict[str, list[list[int]]] = {
            "game": [[] for _ in games], "time": [[] for _ in times]
        }
        for vote in self.db.execute(
            "SELECT * FROM game_night_votes WHERE night_id = ? ORDER BY rowid", (night_id,)
        ):
            votes[vote["kind"]][vote["choice"]].append(vote["user_id"])
        return Night(
            id=row["id"], guild_id=row["guild_id"], channel_id=row["channel_id"],
            message_id=row["message_id"], creator_id=row["creator_id"],
            games=games, times=times, closes_at=row["closes_at"], votes=votes,
        )

    def record_vote(self, night_id: int, user_id: int, kind: str, choices: list[int]) -> bool:
        """Replace one person's picks. False if voting has closed."""
        still_open = self.db.execute(
            "SELECT 1 FROM game_nights WHERE id = ? AND status = 'open'", (night_id,)
        ).fetchone()
        if not still_open:
            return False
        with self.db:
            self.db.execute(
                "DELETE FROM game_night_votes WHERE night_id = ? AND user_id = ? AND kind = ?",
                (night_id, user_id, kind),
            )
            self.db.executemany(
                "INSERT INTO game_night_votes (night_id, user_id, kind, choice)"
                " VALUES (?, ?, ?, ?)",
                [(night_id, user_id, kind, choice) for choice in choices],
            )
        return True

    def claim(self, night_id: int, status: str) -> bool:
        """Close a vote. True for only one caller, so it can't finish twice."""
        with self.db:
            return self.db.execute(
                "UPDATE game_nights SET status = ? WHERE id = ? AND status = 'open'",
                (status, night_id),
            ).rowcount == 1

    # ── Opening and closing ───────────────────────────────────────────────────

    async def open_vote(
        self, interaction: discord.Interaction, games: list[str], times: list[int], closes_at: int
    ) -> None:
        message_id = interaction.message.id     # the "Plan it" message, reused for the vote
        if self.db.execute(
            "SELECT 1 FROM game_nights WHERE message_id = ?", (message_id,)
        ).fetchone():                           # the form was opened and sent twice
            await interaction.response.send_message("That vote is already open.", ephemeral=True)
            return
        with self.db:
            night_id = self.db.execute(
                "INSERT INTO game_nights (guild_id, channel_id, message_id, creator_id,"
                " games, times, closes_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (interaction.guild_id, interaction.channel_id, message_id, interaction.user.id,
                 json.dumps(games), json.dumps(times), closes_at),
            ).lastrowid
        night = self.load(night_id)
        await interaction.response.edit_message(embed=vote_embed(night), view=VoteView(self, night))

    async def finish(self, night_id: int) -> None:
        """Close the vote, announce the result and create the event."""
        if not self.claim(night_id, "closed"):
            return
        night = self.load(night_id)
        channel = self.bot.get_channel(night.channel_id)
        if channel is None:
            log.warning("Game night %d: its channel is gone", night_id)
            return

        now = time.time()
        game = pick_winner(night.votes["game"])
        slot = pick_winner(night.votes["time"], [t > now for t in night.times])
        await self._retire_vote_message(channel, night)
        if game is None or slot is None:
            await channel.send(embed=game_night(
                "Not enough votes to pick a game and a time. `!gamenight` starts a new one.",
                title="No Game Night",
            ))
            return

        name, start = night.games[game], night.times[slot]
        players = night.votes["time"][slot]
        event_line = await self._create_event(channel.guild, channel, name, start)
        await channel.send(
            content=" ".join(f"<@{user_id}>" for user_id in players[:50]),
            embed=game_night(
                f"**{discord.utils.escape_markdown(name)}**\n<t:{start}:F> (<t:{start}:R>)\n\n"
                f"{event_line}",
                title="Game Night Is On",
            ),
            allowed_mentions=discord.AllowedMentions(
                everyone=False, roles=False, users=[discord.Object(u) for u in players[:50]]
            ),
        )

    async def _retire_vote_message(self, channel: discord.TextChannel, night: Night) -> None:
        """Leave the final tally up, without the menus."""
        embed = vote_embed(night)
        embed.title = "🎲  Voting Closed"
        try:
            await channel.get_partial_message(night.message_id).edit(embed=embed, view=None)
        except discord.HTTPException as exc:
            log.warning("Game night %d: couldn't update the vote message: %s", night.id, exc)

    async def _create_event(
        self, guild: discord.Guild, channel: discord.TextChannel, name: str, start: int
    ) -> str:
        """Create the Discord event. Returns the line to show about it."""
        begins = datetime.datetime.fromtimestamp(start, datetime.timezone.utc)
        try:
            event = await guild.create_scheduled_event(
                name=f"Game night: {name}"[:100],
                start_time=begins,
                end_time=begins + datetime.timedelta(hours=GAMENIGHT_EVENT_HOURS),
                entity_type=discord.EntityType.external,
                privacy_level=discord.PrivacyLevel.guild_only,
                location=f"{guild.name} voice chat"[:100],
                description=f"Picked by vote in #{channel.name}.",
            )
        except discord.Forbidden:
            return "*I couldn't add a server event: I need the **Create Events** permission.*"
        except Exception as exc:
            log.error("Could not create event: %s", exc)
            return "*I couldn't add a server event this time.*"
        return f"[Mark yourself interested]({event.url}) to get a reminder."

    @tasks.loop(minutes=1)
    async def close_due(self) -> None:
        due = self.db.execute(
            "SELECT id FROM game_nights WHERE status = 'open' AND closes_at <= ?",
            (int(time.time()),),
        ).fetchall()
        for row in due:
            try:
                await self.finish(row["id"])
            except Exception as exc:            # anything escaping ends the loop
                log.error("Game night %d didn't finish: %s", row["id"], exc, exc_info=exc)

    @close_due.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()

    # ── Command ───────────────────────────────────────────────────────────────

    @commands.command(name="gamenight", aliases=["gn"])
    @commands.guild_only()
    async def game_night_cmd(self, ctx: commands.Context) -> None:
        """Start a vote on what to play and when.  Usage: !gamenight"""
        await ctx.send(
            embed=info("Game Night", "List some games and times, and everyone votes."),
            view=PlanButton(self, ctx.author.id),
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Gamenight(bot))

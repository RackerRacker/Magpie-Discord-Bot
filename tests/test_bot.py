"""Offline tests: no Discord connection, no network. Run: python -m unittest"""

import asyncio
import datetime
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock
from zoneinfo import ZoneInfo

import aiohttp
import discord

import announce.cog as announce
import freegames.cog as freegames
import gamenight.cog as gamenight
import music.cog as music
import quotes.cog as quotes
from gamenight.times import format_time, parse_time
from utils import presence as presence_module
from utils.store import connect

GUILD = 1


# ── Stand-ins for Discord ─────────────────────────────────────────────────────

class Channel:
    def __init__(self, id=10, members=()):
        self.id, self.members, self.sent, self.name = id, list(members), [], "general"
        self.mention = f"<#{id}>"
        self.guild = None

    async def send(self, content=None, **kwargs):
        self.sent.append({"content": content, **kwargs})
        return mock.AsyncMock()


class Voice:
    def __init__(self, channel):
        self.channel, self.playing, self.paused, self.connected = channel, False, False, True
        self.source = None

    def is_connected(self): return self.connected
    def is_playing(self): return self.playing
    def is_paused(self): return self.paused
    def stop(self): self.playing = self.paused = False
    async def disconnect(self): self.connected = False
    async def move_to(self, channel): self.channel = channel


def person(channel=None, id=5):
    return NS(id=id, bot=False, mention=f"<@{id}>", display_name="Sam",
              voice=NS(channel=channel) if channel else None)


def track(title, ready=True, seconds=60):
    return music.Track(title, "stream" if ready else "", "https://page", "1:00", "",
                       person(), query=None if ready else title, seconds=seconds)


class MusicCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.voice_channel = Channel(20)
        self.member = person(self.voice_channel)
        self.voice_channel.members.append(self.member)
        bot = NS(loop=asyncio.get_running_loop(), change_presence=mock.AsyncMock())
        self.cog = music.Music(bot)
        self.state = self.cog._get_state(GUILD)
        self.state.voice_client = Voice(self.voice_channel)
        self.state.now_playing_channel = Channel()
        self.started = []

        def start(guild_id):
            self.state.started_at = time.monotonic()
            self.state.voice_client.playing = True
            self.started.append(self.state.current.title)

        self.cog._start_stream = start

        async def lookup(query, requester):
            await asyncio.sleep(0.05)
            return track(query)

        patcher = mock.patch.object(music, "_extract_track", lookup)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self):
        if self.state._timeout_task:
            self.state._timeout_task.cancel()

    def ctx(self, member=None):
        return NS(guild=NS(id=GUILD), author=member or self.member, message=mock.AsyncMock(),
                  send=mock.AsyncMock(), channel=Channel())

    def ask(self, query="song"):
        return self.cog.queue_request(GUILD, self.member, Channel(), query)

    async def test_stop_during_lookup_stops(self):
        self.state.queue.append(track("ghost", ready=False))
        advance = asyncio.create_task(self.cog._advance(GUILD))
        await asyncio.sleep(0.01)
        await music.Music.stop.callback(self.cog, self.ctx())
        await advance
        self.assertEqual(self.started, [])
        self.assertIsNone(self.state.current)

    async def test_leave_during_lookup_forgets_song_and_loop(self):
        self.state.is_looping = True
        self.state.queue.append(track("ghost", ready=False))
        advance = asyncio.create_task(self.cog._advance(GUILD))
        await asyncio.sleep(0.01)
        await music.Music.leave.callback(self.cog, self.ctx())
        await advance
        self.assertFalse(self.state.queue)
        self.assertFalse(self.state.is_looping)

    async def test_leave_during_play_is_cancelled_cleanly(self):
        request = asyncio.create_task(self.ask())
        await asyncio.sleep(0.01)
        await music.Music.leave.callback(self.cog, self.ctx())
        with self.assertRaises(music.QueueError) as caught:
            await request
        self.assertEqual(caught.exception.title, "Cancelled")
        self.assertEqual(self.state.pending_lookups, 0)

    async def test_idle_timer_waits_for_lookup(self):
        with mock.patch.object(music, "VOICE_TIMEOUT", 0.01):
            await self.cog._schedule_timeout(GUILD)
            result = await self.ask()
            await self.cog._resume_if_idle(GUILD)
        self.assertTrue(result.starts_now)
        self.assertEqual(self.started, ["song"])

    async def test_failed_lookup_still_times_out(self):
        voice = self.state.voice_client
        with mock.patch.object(music, "VOICE_TIMEOUT", 0.01), \
             mock.patch.object(music, "_collect_tracks", side_effect=RuntimeError("nope")):
            with self.assertRaises(music.QueueError):
                await self.ask()
            await asyncio.sleep(0.05)
        self.assertFalse(voice.connected)

    async def test_play_starts_then_queues(self):
        await self.ask("one")
        await self.cog._resume_if_idle(GUILD)
        second = await self.ask("two")
        self.assertEqual((second.starts_now, second.position), (False, 1))
        self.assertEqual(self.started, ["one"])

    async def test_waits_for_the_link_and_queues_behind_it(self):
        song = track("one")
        song.ready_at = time.time() + 0.1
        self.state.queue.append(song)
        advance = asyncio.create_task(self.cog._advance(GUILD))
        await asyncio.sleep(0.02)
        self.assertEqual(self.started, [])
        second = await self.ask("two")
        self.assertFalse(second.starts_now)
        await advance
        self.assertGreaterEqual(time.time(), song.ready_at)
        self.assertEqual(self.started, ["one"])

    async def test_loop_replays_but_gives_up_on_dead_stream(self):
        self.state.current, self.state.is_looping = track("a"), True
        self.state.started_at = time.monotonic() - 60
        self.cog._requeue_loop(self.state)
        self.assertEqual(self.state.queue.popleft().url, "stream")
        self.state.started_at = time.monotonic()
        self.cog._requeue_loop(self.state)
        self.assertFalse(self.state.queue.popleft().resolved)     # looked up again
        self.cog._requeue_loop(self.state)
        self.assertFalse(self.state.queue)
        self.assertFalse(self.state.is_looping)

    async def test_only_listeners_control_playback(self):
        outsider = person(Channel(99), id=6)
        self.state.current = track("a")
        self.state.voice_client.playing = True
        ctx = self.ctx(outsider)
        await music.Music.stop.callback(self.cog, ctx)
        self.assertTrue(self.state.voice_client.playing)
        with self.assertRaises(music.QueueError):
            await self.cog.queue_request(GUILD, outsider, Channel(), "x")
        self.voice_channel.members.clear()                        # nobody listening
        self.assertIsNone(self.cog._control_problem(GUILD, outsider))

    async def test_new_player_message_shows_loop_on(self):
        self.state.is_looping = True
        self.assertEqual(self.cog._controls(self.state).loop_btn.style, discord.ButtonStyle.success)

    async def test_private_addresses_are_refused(self):
        for url in ("http://127.0.0.1/x", "http://192.168.0.1/admin", "http://[::1]/",
                    "http://169.254.169.254/", "http://localhost:9000/"):
            with self.subTest(url), self.assertRaises(RuntimeError):
                await music._collect_tracks(url, None)
        await music._require_public_link("https://1.1.1.1/")

    async def test_soundcloud_share_links(self):
        async def answer(location):
            response = mock.MagicMock(headers={"Location": location})
            get = mock.MagicMock()
            get.return_value.__aenter__ = mock.AsyncMock(return_value=response)
            with mock.patch.object(music.aiohttp.ClientSession, "get", get):
                return await music._expand_short_link("https://on.soundcloud.com/x")

        self.assertEqual(await answer("https://soundcloud.com/a/b"), "https://soundcloud.com/a/b")
        with self.assertRaises(RuntimeError):
            await answer("http://192.168.0.1/")

    def test_short_links_are_single_videos(self):
        self.assertFalse(music._is_playlist_url("https://youtu.be/abc?list=PL1"))
        self.assertFalse(music._is_playlist_url("https://www.youtube.com/watch?v=a&list=PL1"))
        self.assertTrue(music._is_playlist_url("https://www.youtube.com/playlist?list=PL1"))

    def test_volume_is_not_halved(self):
        self.assertNotIn("volume", music.FFMPEG_OPTIONS["options"])


class BriefAndPresence(unittest.IsolatedAsyncioTestCase):
    async def test_brief_retries_only_the_failed_message(self):
        channel = NS(send=mock.AsyncMock(side_effect=[None, aiohttp.ClientError(), None]))
        cog = NS(_send_batch=lambda d, b: announce.Announce._send_batch(None, d, b),
                 build_brief=mock.AsyncMock(return_value=[]))
        with mock.patch.object(announce, "pack_embeds", return_value=[["a"], ["b"]]), \
             mock.patch.object(announce, "SEND_RETRY_DELAYS", (0,)):
            await announce.Announce.send_brief(cog, channel)
        self.assertEqual([c.kwargs["embeds"] for c in channel.send.await_args_list],
                         [["a"], ["b"], ["b"]])

    async def test_presence_survives_closed_socket(self):
        bot = NS(change_presence=mock.AsyncMock(side_effect=ConnectionResetError))
        await presence_module.Presence(bot).set_music(GUILD, "x")

    async def test_custom_status_has_no_verb(self):
        bot = NS(change_presence=mock.AsyncMock())
        manager = presence_module.Presence(bot)
        with mock.patch.object(presence_module, "PRESENCE_IDLE_MESSAGES",
                               [("custom", "Swooping your ass")]):
            await manager._apply()
        activity = bot.change_presence.await_args.kwargs["activity"]
        self.assertIsInstance(activity, discord.CustomActivity)
        self.assertEqual(activity.to_dict()["state"], "Swooping your ass")


class QuoteBook(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(mock.patch.object(quotes, "database", lambda: connect(":memory:")))
        self.cog = quotes.Quotes(NS())
        self.readable = True
        channel = NS(permissions_for=lambda m: NS(read_message_history=self.readable))
        self.guild = NS(id=GUILD, get_member=lambda i: None,
                        get_channel_or_thread=lambda i: channel)

    async def save(self, message_id, text, author=7):
        message = NS(id=message_id, content=text, channel=NS(id=10), jump_url="https://j",
                     author=NS(id=author, display_name="Kim"), created_at=discord.utils.utcnow())
        interaction = NS(guild_id=GUILD, guild=self.guild, user=NS(id=5),
                         response=NS(send_message=mock.AsyncMock()))
        await self.cog.save_quote(interaction, message)
        return interaction.response.send_message.await_args

    def ctx(self, author=5):
        return NS(guild=self.guild, author=NS(id=author, guild=self.guild),
                  message=NS(mentions=[]), send=mock.AsyncMock())

    async def recall(self, search=None):
        ctx = self.ctx()
        await quotes.Quotes.quote.callback(self.cog, ctx, search=search)
        return ctx.send.await_args.kwargs["embed"]

    async def test_save_find_delete(self):
        self.assertIn("embed", (await self.save(1, "Swoop first")).kwargs)
        self.assertIn("already", (await self.save(1, "Swoop first")).args[0])
        self.assertIn("no text", (await self.save(2, "  ")).args[0])
        for search in (None, "swoop", "#1", "kim"):
            self.assertIn("Swoop first", (await self.recall(search)).description)
        self.assertIn("No Quotes", (await self.recall("%")).title)

        await quotes.Quotes.delete_quote.callback(self.cog, self.ctx(author=99), 1)
        self.assertIn("Swoop first", (await self.recall()).description)
        await quotes.Quotes.delete_quote.callback(self.cog, self.ctx(author=7), 1)
        self.assertIn("No Quotes", (await self.recall()).title)

    async def test_private_channel_quotes_stay_private(self):
        await self.save(1, "secret")
        self.readable = False
        self.assertIn("No Quotes", (await self.recall()).title)


class FreeGames(unittest.IsolatedAsyncioTestCase):
    ITEM = {"id": 1, "title": "Bunnyhop (Epic Games) Giveaway", "platforms": "PC, Epic Games Store",
            "worth": "$4.99", "end_date": "2026-12-31 23:59:00", "description": "Hop &amp; run",
            "open_giveaway_url": "https://g", "image": "https://i"}

    def test_reads_the_feed(self):
        game = freegames.Giveaway.from_feed(self.ITEM)
        self.assertEqual((game.title, game.store, game.ends, game.description),
                         ("Bunnyhop", "Epic Games", "31 December", "Hop & run"))
        steam = freegames.Giveaway.from_feed(
            {**self.ITEM, "title": "Dwarven Realms (Steam) Key Giveaway",
             "platforms": "PC, Steam", "end_date": "N/A"})
        self.assertEqual((steam.title, steam.ends), ("Dwarven Realms", "Not stated"))
        self.assertIn("key", steam.store)
        self.assertEqual(steam.embed().title, "🎁  Dwarven Realms")

    async def test_posts_each_new_game_once(self):
        first = freegames.Giveaway.from_feed(self.ITEM)
        second = freegames.Giveaway.from_feed({**self.ITEM, "id": 2})
        channel = Channel()
        with mock.patch.object(freegames, "database", lambda: connect(":memory:")), \
             mock.patch.object(freegames, "resolve_destinations", return_value=[channel]), \
             mock.patch.object(freegames, "fetch_giveaways") as feed:
            cog = freegames.Freegames(NS())
            cog.session = None
            feed.return_value = [first]
            await cog._announce_new()
            self.assertEqual(channel.sent, [])            # already running at setup
            feed.return_value = [first, second]
            channel.send, working = mock.AsyncMock(side_effect=OSError), channel.send
            await cog._announce_new()                     # failed: not marked as seen
            channel.send = working
            await cog._announce_new()
            await cog._announce_new()
        self.assertEqual(len(channel.sent), 1)


class Times(unittest.TestCase):
    NOW = datetime.datetime(2026, 12, 23, 18, 0, tzinfo=ZoneInfo("Australia/Sydney"))  # a Wednesday

    def test_reads(self):
        for text, expected in {
            "fri 8pm": "2026-12-25 20:00", "Friday at 8:30 PM": "2026-12-25 20:30",
            "wed 5pm": "2026-12-30 17:00", "wed 7pm": "2026-12-23 19:00",
            "8pm": "2026-12-23 20:00", "tomorrow 19:30": "2026-12-24 19:30",
            "27 dec 8pm": "2026-12-27 20:00", "Sat 27/12, 12pm": "2026-12-27 12:00",
            "3rd January 12am": "2027-01-03 00:00", "2027-01-05 20:00": "2027-01-05 20:00",
        }.items():
            with self.subTest(text):
                self.assertEqual(f"{parse_time(text, self.NOW):%Y-%m-%d %H:%M}", expected)
        self.assertEqual(format_time(parse_time("fri 8pm", self.NOW)), "Fri 25 Dec, 8:00 pm")

    def test_refuses(self):
        for text in ("fri", "fri 8", "5pm", "25:00", "13pm", "blursday 8pm", "31 feb 8pm",
                     "fri 8:75pm", ""):
            with self.subTest(text), self.assertRaises(ValueError):
                parse_time(text, self.NOW)

    def test_vote_closes_before_the_first_option(self):
        _, times, closes = gamenight.read_plan("A\nA\nB", "tomorrow 8pm", "300", self.NOW)
        self.assertEqual(closes, times[0] - 1800)
        for form in (("", "8pm", "1"), ("A", "", "1"), ("A", "8pm", "0"), ("A", "8pm", "x")):
            with self.subTest(form), self.assertRaises(ValueError):
                gamenight.read_plan(*form, self.NOW)


class GameNight(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(mock.patch.object(gamenight, "database", lambda: connect(":memory:")))
        self.channel = Channel()
        self.vote_message = NS(edit=mock.AsyncMock())
        self.channel.get_partial_message = lambda i: self.vote_message
        self.channel.guild = NS(name="Nest", create_scheduled_event=mock.AsyncMock(
            return_value=NS(url="https://event")))
        self.bot = NS(get_channel=lambda i: self.channel, add_view=mock.Mock())
        self.cog = gamenight.Gamenight(self.bot)
        self.soon = int(time.time()) + 7200
        self.interaction = NS(guild_id=GUILD, channel_id=10, message=NS(id=77), user=NS(id=5),
                              response=NS(edit_message=mock.AsyncMock(),
                                          send_message=mock.AsyncMock()))
        await self.cog.open_vote(self.interaction, ["Minecraft", "Among Us"],
                                 [self.soon, self.soon + 3600], self.soon - 60)

    async def test_vote_to_event(self):
        self.cog.record_vote(1, 5, "game", [0, 1])
        self.cog.record_vote(1, 6, "game", [1])
        self.cog.record_vote(1, 5, "time", [0, 1])
        self.cog.record_vote(1, 6, "time", [1])
        self.cog.record_vote(1, 7, "time", [0])
        self.cog.record_vote(1, 7, "time", [])            # changed their mind
        await asyncio.gather(self.cog.finish(1), self.cog.finish(1))
        self.assertEqual(len(self.channel.sent), 1)
        post = self.channel.sent[0]
        self.assertEqual(post["content"], "<@5> <@6>")
        self.assertIn("Among Us", post["embed"].description)
        event = self.channel.guild.create_scheduled_event.await_args.kwargs
        self.assertEqual(int(event["start_time"].timestamp()), self.soon + 3600)
        self.assertFalse(self.cog.record_vote(1, 8, "game", [0]))

    async def test_no_votes(self):
        await self.cog.finish(1)
        self.assertIn("Not enough votes", self.channel.sent[0]["embed"].description)
        self.channel.guild.create_scheduled_event.assert_not_awaited()

    async def test_missing_permission_still_announces(self):
        self.cog.record_vote(1, 5, "game", [0])
        self.cog.record_vote(1, 5, "time", [0])
        self.channel.guild.create_scheduled_event.side_effect = discord.Forbidden(
            NS(status=403, reason="no"), "no")
        await self.cog.finish(1)
        self.assertIn("Create Events", self.channel.sent[0]["embed"].description)

    async def test_restart_restores_menus_and_form_cannot_be_sent_twice(self):
        with mock.patch.object(self.cog.close_due, "start"):
            await self.cog.cog_load()
        view = self.bot.add_view.call_args.args[0]
        self.assertEqual(self.bot.add_view.call_args.kwargs["message_id"], 77)
        self.assertTrue(view.is_persistent())
        await self.cog.open_vote(self.interaction, ["X"], [self.soon], self.soon)
        self.interaction.response.send_message.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()

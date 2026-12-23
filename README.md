# 🐦‍⬛ Magpie

Music, Announcements, Games, Playlists, Info, Etc. — a modular Discord bot built with **discord.py**, featuring a full music system (via **yt-dlp**),
live Minecraft server monitoring (**mcstatus** + **mcrcon**), a Discord↔MC chat bridge, and rich
utility commands — all organised into separate Cogs.

---

## 📁 Project Structure

```
discord_bot/
├── main.py               # Entry-point — loads all Cogs and starts the bot
├── config.py             # ◀ ALL settings live here — fill this in first!
├── requirements.txt
├── .env.example          # template — copy to .env and fill in
├── .env                  # your secrets (gitignored, never commit)
├── docker-compose.yml    # runs the bot with .env passed in at run time
├── music/                # 🎵 Playback, queue, playlists, player buttons
├── announce/             # 📢 Daily weather and news brief
├── quotes/               # 💬 Quote book
├── freegames/            # 🎁 Free game alerts
├── gamenight/            # 🎲 Game night votes and events
├── minecraft/            # ⛏️  MC monitoring and the chat bridge (off by default)
├── utility/              # 🔧 Status, cleanup, help, ping, userinfo, …
├── tests/                # Offline tests: python -m unittest
└── utils/
    ├── store.py          # The database (quotes, game nights)
    ├── guilds.py         # Admin checks and where scheduled posts go
    ├── presence.py       # The status line
    └── embeds.py         # Shared embed factory (all Discord Embeds live here)
```

---

## ⚙️ Setup — Step by Step

### 1. Prerequisites

| Tool     | Version     | Notes                                       |
|----------|-------------|---------------------------------------------|
| Python   | ≥ 3.11      | Use pyenv or the official installer         |
| FFmpeg   | any recent  | Must be on your system PATH for music       |
| Java     | ≥ 17        | Only required for your Minecraft server     |

Install FFmpeg:
- **Ubuntu/Debian**: `sudo apt install ffmpeg`
- **macOS**: `brew install ffmpeg`
- **Windows**: Download from <https://ffmpeg.org> and add `ffmpeg/bin` to PATH

---

### 2. Install Python Dependencies

```bash
python -m venv venv
source venv/bin/activate       # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

---

### 3. Create Your Discord Bot

1. Go to <https://discord.com/developers/applications>
2. Click **New Application** → give it a name
3. Navigate to **Bot** → click **Add Bot**
4. Under **Privileged Gateway Intents**, enable:
   - `SERVER MEMBERS INTENT`
   - `MESSAGE CONTENT INTENT`
   - `PRESENCE INTENT`
5. Click **Reset Token** and copy the token — you'll need it in step 5

---

### 4. Configure Your Minecraft Server

Edit `server.properties` on your Minecraft server:

```properties
# Enable the Query protocol (used by mcstatus)
enable-query=true
query.port=25565          # Usually same as server-port

# Enable RCON (used by mcrcon for live commands + bridge)
enable-rcon=true
rcon.port=25575
rcon.password=CHANGE_ME   # Use a strong, unique password

# Make sure the server is reachable on these ports
```

Restart the server after saving.

---

### 5. Create Your `.env` File

Secrets — the bot token, RCON password and API keys — are **never** written
in `config.py`. The bot reads them from the environment at startup, so the
code can live in a public repo. Copy the template and fill it in:

```powershell
Copy-Item .env.example .env
```

`.env` is gitignored and excluded from the Docker image. When running in
Docker, pass it in at run time:

```powershell
docker compose up -d --build
```

(or `docker build -f dockerFile.txt -t magpie .` then
`docker run -d --env-file .env magpie`). If `DISCORD_TOKEN` is missing the
bot exits straight away with a message saying so.

Each secret can also be supplied as a file instead of a variable — set
`DISCORD_TOKEN_FILE=/path/to/file`, or mount a Docker secret at
`/run/secrets/discord_token` (lower-case name). The full set of settings
looks like this:

```env
DISCORD_TOKEN=your_discord_bot_token_here
LOG_CHANNEL_ID=123456789012345678
BRIDGE_CHANNEL_ID=123456789012345679
ADMIN_ROLE_ID=123456789012345680

MC_SERVER_IP=play.yourserver.net
MC_SERVER_PORT=25565
QUERY_PORT=25565
RCON_PORT=25575
RCON_PASSWORD=super_secret_password

# Full path to latest.log  (leave blank to disable log parsing)
MC_LOG_PATH=/opt/minecraft/logs/latest.log

# ── AI ──
AI_PROVIDER=ollama              # ollama (free, self-hosted) | anthropic (paid)

# Free backend — the Mac Mini running `ollama serve` (see the AI section below)
OLLAMA_HOST=192.168.0.60        # its LAN IP — reserve it in your router
OLLAMA_MODEL=llama3.1:8b        # must match what you `ollama pull`-ed

# Paid backend — only needed if AI_PROVIDER=anthropic
# ANTHROPIC_API_KEY=sk-ant-...
# AI_MODEL=claude-opus-5        # or claude-sonnet-5 / claude-haiku-4-5

AI_MAX_TOKENS=4000              # ceiling on one reply
AI_TIMEOUT=180                  # seconds to wait — local models can be slow
AI_MAX_INPUT_CHARS=12000        # prompt size cap; keep <= the model's context
AI_HISTORY_TURNS=8              # exchanges remembered per channel
AI_ALLOWED_CHANNEL_IDS=         # comma-separated; blank = every channel
```

**How to find IDs**: In Discord, go to **User Settings → Advanced** and enable
**Developer Mode**.  Then right-click any channel or role to copy its ID.

---

### 6. Run the Bot

```bash
python main.py
```

---

## 🎵 Music Commands

| Command | Description |
|---------|-------------|
| `!play <url/search>` | Play a song or add it to the queue (playlist links expand automatically) |
| `!playlist <url>` | Queue a whole playlist or album — YouTube or Spotify |
| `!shuffle` | Shuffle the pending queue |
| `!skip` | Skip the current song |
| `!stop` | Stop playback and clear the queue |
| `!pause` / `!resume` | Pause or resume playback |
| `!queue` | Show the current queue |
| `!volume <0-100>` | Set the volume (starts at 25; 100 is full loudness) |
| `!loop` | Toggle looping the current track |
| `!nowplaying` | Show what's currently playing |
| `!leave` | Disconnect from voice |

### 📃 Playlists

`!playlist <url>` queues an entire playlist or album at once:

| Source | Example | Needs credentials? |
|--------|---------|--------------------|
| YouTube playlist | `!playlist https://youtube.com/playlist?list=PL…` | No |
| SoundCloud set, and anything else yt-dlp can enumerate | `!playlist https://soundcloud.com/user/sets/chill` | No |
| Spotify **album** or **track** | `!playlist https://open.spotify.com/album/4m28…` | Yes — see below |
| Spotify **playlist** | — | Blocked by Spotify — see below |

Notes:

* Once people are listening, only they can control playback, by button or by
  command. `!play` from another channel won't pull the bot away from them.
* The first song takes 5–10 seconds to start, because YouTube refuses a new
  audio link for the first few seconds. Later songs are prepared in advance.
* Links must be to a music or video site. Direct file links and addresses on
  the bot's own network are refused.
* If songs stop playing, raise the `yt-dlp` version in `requirements.txt` and
  rebuild. YouTube changes often and old versions stop working.

* `!play` expands a playlist link on its own. A *video* link that merely
  carries a list (`/watch?v=X&list=Y`) plays just that video — use
  `!playlist` if you want the whole list.
* Tracks are queued instantly and each stream URL is looked up right before
  it plays, with the next one prefetched during playback. A 100-track
  playlist queues in about a second.
* `PLAYLIST_MAX_TRACKS` (default 100) caps one playlist; `QUEUE_MAX_SIZE`
  (default 50) caps the queue overall. Extra tracks are reported and dropped.
* Unavailable tracks (private, deleted, region-locked) are announced and
  skipped rather than stopping the queue.

**What works on Spotify.** Spotify does not allow bots to stream its audio, so
the bot only reads the track list from the Spotify API and plays each song from
YouTube. Album and track links work. **Playlist links do not**: Spotify's API
refuses to serve playlist contents to an app using client-credentials auth
(`401 Valid user authentication required`), and its own editorial playlists —
the `37i9…` ones like *Today's Top Hits* — return `404` to apps outright. The
bot reports this in plain language rather than leaking an HTTP error.

To get Spotify playlists working you would need to apply for **extended quota
mode** on the Spotify dashboard, or move to user-authorised OAuth, where every
listener signs in with their own Spotify account. Until then, paste the
playlist's YouTube equivalent — YouTube playlists have no such restriction.

**Spotify setup** — to enable album and track links:

1. `pip install spotipy`
2. Create a free app at <https://developer.spotify.com/dashboard> (no
   redirect URI or user login needed — the bot uses client-credentials auth).
3. Put the two values in your `.env`:

```env
SPOTIFY_CLIENT_ID=your_client_id
SPOTIFY_CLIENT_SECRET=your_client_secret
```

Leave them blank and Spotify links simply report that they're not configured;
everything else keeps working.

> Verified against a live app: album and track links expand and play; playlist
> links return the restriction message above.

---

## 👀 Status Line

The activity under the bot's name follows what it's actually doing:

While music plays it shows the track. Otherwise it cycles every 10 minutes
through a set of idle lines, with the live Minecraft player count folded into
the rotation so something true turns up alongside the jokes:

```
Listening to  Never Gonna Give You Up     ← while playing
Watching  3/20 players online             ← idle rotation
Listening to  the dawn chorus
Watching  nervous cyclists
Playing  swooping season (try !help)
Watching  your shiny things
Playing  hard to get with a hot chip
Listening to  warbles from the gum tree
Competing in  the backyard singing contest
Swooping your ass                         ← custom: no verb
```

Edit `PRESENCE_IDLE_MESSAGES` in `config.py` to change them. Each entry is
`(verb, text)` where the verb is `playing`, `watching`, `listening` or
`competing`, or `custom` to show the text alone. Two things to know when writing lines:

* **Discord doesn't always show the verb.** The profile card renders the bare
  name, so `("watching", "for hot chips")` shows up as *"for hot
  chips"* — a fragment. Write text that reads on its own *and* with the verb.
* **Discord supplies the "in" for `competing`**, so write `("competing", "the
  race")`, not `("competing", "in the race")`.

`PRESENCE_ROTATE_MINUTES` sets the pace and `PRESENCE_ENABLED=false` leaves the
status line alone entirely.

Music outranks everything. Presence is per-bot rather than per-guild, so when
two servers play at once the status reads `Track title (+1 more)`. Updates are
deduplicated: the rotation keeps ticking during playback but sends nothing, and
the 60-second Minecraft poll only reaches Discord when the count changes — both
well clear of the presence rate limit.

---

## 📢 Daily Brief

One post a day with the day's weather and the top headlines per topic. Both
data sources are free and need **no API key or signup**.

| Command | Description |
|---------|-------------|
| `!weather` | Today's forecast for each configured city |
| `!news` | Top headlines for each configured topic |
| `!announce` | Post the full brief now (admin only) |
| `!nextbrief` | When the next scheduled post is due |

**Weather** comes from [Open-Meteo](https://open-meteo.com). Every city is
fetched in a single request, so the daily post costs one call against a
10,000/day allowance. Cities ship as Canberra, Sydney and Newcastle, with
coordinates pinned in `config.py` — pinned rather than geocoded so "Newcastle"
can't resolve to Newcastle upon Tyne.

**News** comes from Google News RSS. Each topic is just a search query, so
edit `NEWS_TOPICS` in `config.py` to add or reword one. Topics ship as
Australian politics, US politics, Ukraine, and tech. Each topic sets its own
locale, which matters more than it sounds: searching US politics from the
Australian locale returns stories about the *Australian* Senate.

Note that Google News RSS is an unofficial feed with no SLA. A topic that
fails is reported as empty and the rest of the brief still posts. If you need
something contractual, `fetch_headlines()` is the only function to swap.

### Setup

Out of the box the brief posts to each server's **default (system) channel**,
falling back to the first channel the bot can actually post in. Nothing needs
configuring. To pin it to one channel, or shift the time:

```env
ANNOUNCE_CHANNEL_ID=123456789012345678   # 0 = server default channel
ANNOUNCE_HOUR=7
ANNOUNCE_MINUTE=0
ANNOUNCE_TIMEZONE=Australia/Sydney
ANNOUNCE_ENABLED=false                   # turns the scheduled post off
```

A channel only counts as postable if the bot has both **Send Messages** and
**Embed Links** there — without Embed Links the brief would post as an empty
message, so such a channel is skipped. `!nextbrief` shows both the next run
time and where it will land. Scheduling uses `discord.ext.tasks` with a
timezone-aware time, so it handles DST by itself. The brief spans two messages: Google News redirect
URLs run ~450 characters each, which overruns Discord's 6000-character
per-message budget, so embeds are packed across messages automatically.

---

## 🎲 Friends & Games

| Command | Description |
|---------|-------------|
| Right-click a message → Apps → **Save quote** | Add it to the quote book |
| `!quote [@user \| number \| words]` | Bring back a matching quote, or a random one |
| `!quotes` | Who has been quoted the most |
| `!delquote <number>` | Remove a quote you said or saved (admins: any) |
| `!freegames` | What's free on Epic and Steam right now |
| `!gamenight` | Start a vote on what to play and when |

**Quotes** can only be brought up by someone who can read the channel they
came from.

**Free games** are checked every 3 hours and new ones are posted in the daily
brief's channel, or in `FREEGAMES_CHANNEL_ID`. The first check only takes note
of what's already free. `FREEGAMES_ENABLED=false` turns the posts off. Data
comes from [GamerPower](https://www.gamerpower.com), no key needed.

**Game nights** accept times like `fri 8pm`, `tomorrow 19:30` or `27 dec 8pm`,
in `ANNOUNCE_TIMEZONE`. When voting closes the bot announces the winner, pings
everyone who can make it and creates a server event. The event needs the
**Create Events** permission; without it the announcement still goes out.

**Keep the data.** Quotes, open votes and the list of games already posted live
in `/app/data`. `docker-compose.yml` mounts a volume there. If you run the
container another way, such as a Portainer stack, add one yourself or every
rebuild erases them:

```yaml
    volumes:
      - magpie-data:/app/data

volumes:
  magpie-data:
```

---

## ⛏️ Minecraft Commands

> **Off by default.** Set `MINECRAFT_ENABLED=true` in `.env` and restart to turn
> on these commands, the server monitor and the chat bridge. While off, the bot
> never contacts a Minecraft server and `!help` leaves these commands out.

| Command | Description |
|---------|-------------|
| `!mcstatus` | Rich embed with server status, version, player list, TPS |
| `!tps` | Quick TPS readout via RCON |
| `!players` | Show currently online players |
| `!rcon <cmd>` | *(Admin)* Run any RCON command |

---

## 🌉 Bridge Commands

| Command | Description |
|---------|-------------|
| `!bridge` | Show bridge status |
| `!bridge on` | *(Admin)* Enable Discord→MC forwarding |
| `!bridge off` | *(Admin)* Disable forwarding |
| `!bridge say <msg>` | *(Admin)* Send a message directly to MC |

---

## 🧠 AI Commands

| Command | Description |
|---------|-------------|
| `!ask <question>` | Ask the AI anything (aliases: `!ai`, `!claude`) |
| `@BotName <question>` | Same thing, without the command |
| `!summarize [n]` | Summarise the last n messages — default 50, max 200 (`!tldr`, `!recap`) |
| `!aireset` | Forget this channel's conversation history (`!forget`) |
| `!aiinfo` | Show the backend, model, and whether it's reachable |

Two backends, picked with `AI_PROVIDER` in `.env`:

| | `ollama` (default) | `anthropic` |
|---|---|---|
| Cost | **Free** | Paid per token |
| Runs on | Your Mac Mini | Anthropic's servers |
| Needs | That Mac awake + `ollama serve` | API credits |
| Privacy | Nothing leaves your LAN | Sent to Anthropic |

> A **claude.ai Pro/Max subscription does not cover API use** — the Anthropic
> backend needs separate credits from console.anthropic.com.

### Setting up the free backend (Ollama on the Mac Mini)

**1. Install Ollama on the Mac Mini** — download from [ollama.com/download](https://ollama.com/download),
or `brew install ollama`.

**2. Pick a model to match the hardware.** Run `system_profiler SPHardwareDataType | grep -E "Chip|Processor|Memory"`
on the Mac to see what you've got, then:

| That Mac Mini | Pull this | Expect |
|---|---|---|
| Apple Silicon (M1/M2/M4), 16 GB+ | `llama3.1:8b` | ~20–40 tok/s — good answers, feels fine in chat |
| Apple Silicon, 8 GB | `llama3.2:3b` | ~30–50 tok/s — quick, simpler answers |
| Intel, 16 GB+ | `llama3.2:3b` | ~5–10 tok/s — CPU only, noticeably slow |
| Intel, 8 GB | `qwen2.5:1.5b` | Usable, but expect basic answers |

```bash
ollama pull llama3.1:8b     # substitute your row
```

**3. Let it listen on the LAN and stay loaded.** By default Ollama binds to
localhost only and unloads the model after 5 minutes — both need changing
since the bot is on another machine:

```bash
launchctl setenv OLLAMA_HOST "0.0.0.0"
launchctl setenv OLLAMA_KEEP_ALIVE "-1"
launchctl setenv OLLAMA_CONTEXT_LENGTH "8192"
```

Then restart Ollama (quit the menu-bar app and reopen it, or `ollama serve`).

**4. Stop the Mac sleeping**, or the bot will get "AI Offline" whenever nobody's
touched it:

```bash
sudo pmset -a sleep 0 disablesleep 1
```

**5. Give it a fixed address.** Reserve the Mac's IP in your router's DHCP
settings — if it drifts, the bot loses the backend.

**6. Point the bot at it** in `.env`:

```env
AI_PROVIDER=ollama
OLLAMA_HOST=192.168.0.60      # the Mac Mini's LAN IP
OLLAMA_MODEL=llama3.1:8b      # must match what you pulled
```

Verify from the bot's machine before starting it:

```bash
curl http://192.168.0.60:11434/v1/models
```

That should list your model. If it hangs, step 3 or a firewall is the cause.
Then run the bot and check `!aiinfo` — it shows 🟢 when the Mac is answering.

> **Don't port-forward 11434 to the internet.** Ollama has no authentication —
> anyone who can reach it can use it. LAN only.

**Notes**

- Each channel keeps its own short conversation memory (`AI_HISTORY_TURNS`
  exchanges, in memory only — a restart or `!aireset` clears it).
- `!ask` has a 5 s per-user cooldown; `!summarize` a 15 s per-channel cooldown.
- The first question after a restart is slow — the model is loading into RAM.
  `OLLAMA_KEEP_ALIVE=-1` (step 3) stops that recurring.
- `AI_MAX_INPUT_CHARS` caps how much text one prompt can carry. Keep it in step
  with `OLLAMA_CONTEXT_LENGTH`, or long `!summarize` runs lose their oldest
  messages.
- Set `AI_ALLOWED_CHANNEL_IDS` to pen the bot into specific channels, or
  `AI_ENABLED=false` to turn the whole cog off.

---

## 🔧 Utility Commands

| Command | Description |
|---------|-------------|
| `!status` | Combined Discord server health + MC server embed |
| `!ping` | WebSocket latency |
| `!uptime` | How long the bot has been running |
| `!serverinfo` | Detailed Discord guild info |
| `!userinfo [@user]` | Info about a user |
| `!cleanup [n]` | *(Admin)* Delete last n bot messages |
| `!help [module]` | Help menu |

---

## 🔔 Automatic Log Events

The bot posts rich embeds in `LOG_CHANNEL_ID` automatically every 60 seconds:

| Event | Embed Colour |
|-------|-------------|
| Player joins | 🟢 Teal |
| Player leaves | 🟠 Amber |
| Advancement earned | 🟡 Gold |
| Server goes offline | 🔴 Red |
| Server comes back online | 🟢 Green |

---

## 🛠️ Troubleshooting

**Music doesn't play / FFmpeg not found**
→ Ensure `ffmpeg` is installed and on your system PATH.

**`!mcstatus` shows offline but the server is running**
→ Check `enable-query=true` in `server.properties` and that `QUERY_PORT` matches.

**Bridge messages not appearing in Minecraft**
→ Confirm `enable-rcon=true`, the `RCON_PASSWORD` matches, and port `25575` (or your `RCON_PORT`) is open in your firewall.

**Achievement detection not working**
→ Set `MC_LOG_PATH` to the absolute path of `logs/latest.log`.  The bot must have read access to that file.

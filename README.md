# 🤖 Discord + Minecraft Bot

A modular Discord bot built with **discord.py**, featuring a full music system (via **yt-dlp**),
live Minecraft server monitoring (**mcstatus** + **mcrcon**), a Discord↔MC chat bridge, and rich
utility commands — all organised into separate Cogs.

---

## 📁 Project Structure

```
discord_bot/
├── main.py               # Entry-point — loads all Cogs and starts the bot
├── config.py             # ◀ ALL settings live here — fill this in first!
├── requirements.txt
├── .env                  # (create this yourself — never commit to git)
├── cogs/
│   ├── music.py          # 🎵 Music system (play, skip, stop, queue, …)
│   ├── minecraft.py      # ⛏️  MC monitoring + background polling task
│   ├── utility.py        # 🔧 Status, cleanup, help, ping, userinfo, …
│   └── bridge.py         # 🌉 Discord ↔ Minecraft chat forwarding
└── utils/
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

In the project root create a file called `.env` (the `.gitignore` should exclude this):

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
| `!play <url/search>` | Play a song or add it to the queue |
| `!skip` | Skip the current song |
| `!stop` | Stop playback and clear the queue |
| `!pause` / `!resume` | Pause or resume playback |
| `!queue` | Show the current queue |
| `!volume <0-100>` | Set the volume |
| `!loop` | Toggle looping the current track |
| `!nowplaying` | Show what's currently playing |
| `!leave` | Disconnect from voice |

---

## ⛏️ Minecraft Commands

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
# S.C.O.O.B.Y.

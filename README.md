# Musically: 24/7 Discord Music Bot

> **LAB / PORTFOLIO**: a personal lab project built to demonstrate Python, Discord bot development, audio streaming, testing, and deployment skills. It is not production software and has no users or customers.

Musically is a standalone Python Discord bot that sits in one voice channel around the clock. It loops local audio files from a `music/` folder and lets members add songs with slash commands. Songs people request always play before the local auto-play tracks.

## Architecture

```
Discord slash commands ──► bot/main.py ──► bot/player.py (MusicPlayer, 24/7 loop)
                                              │
                          ┌───────────────────┼────────────────────┐
                          ▼                   ▼                    ▼
                   bot/playlist.py      bot/audio.py          Discord voice
                   MusicQueue:          yt-dlp resolver       (discord.py +
                   user queue first,    (worker thread) +     FFmpeg → Opus)
                   then LocalPlaylist   FFmpegPCMAudio
                   (shuffle bag / loop) options
bot/config.py ── settings from environment / .env (token never logged)
bot/models.py ── Track dataclass
```

| Module | Responsibility |
|---|---|
| `bot/config.py` | Loads and validates settings. Reads `DISCORD_MUSIC_BOT_TOKEN` first, then falls back to `DISCORD_BOT_TOKEN`. The token is left out of `repr` and never logged. |
| `bot/models.py` | `Track` dataclass: `title`, `source`, `source_type` (`local`/`web`), `requested_by`, `duration`, `webpage_url`. |
| `bot/playlist.py` | Scans `music/` for `.mp3 .wav .ogg .flac .m4a .opus`. `LocalPlaylist` loops through the files, using a shuffle bag so every track plays once per cycle. `MusicQueue` serves user-queued tracks before local auto-play. |
| `bot/audio.py` | Resolves web links and searches with yt-dlp in a worker thread. Failed links raise a clean error. Builds `FFmpegPCMAudio`, adding reconnect options and HTTP headers for web streams. |
| `bot/player.py` | The 24/7 loop: joins the configured voice channel, reconnects with backoff, keeps playing without busy-looping when idle, rescans `music/` about every 60 s, and provides the playback controls. |
| `bot/main.py` | discord.py entry point, slash commands, optional server-scoped command sync, and clean shutdown. |

**Playback order:** requested songs (first in, first out) → local auto-play → idle wait if both are empty or auto-play is off.
A requested song waits for the current track to finish. It does not interrupt it, but `/skip` moves on right away.

## Slash commands

| Command | What it does |
|---|---|
| `/play <query>` | Queues a web link, a search, or a file name from `music/`. |
| `/skip` | Skips the current song. |
| `/queue` | Shows the current song, requested songs, and player status. |
| `/pause` / `/resume` | Pauses or resumes playback. |
| `/nowplaying` | Shows the current song. |
| `/autoplay [enabled]` | Turns local 24/7 auto-play on or off, or toggles it if no value is given. Requested songs still play. |
| `/join` | Makes the bot reconnect to the configured music voice channel if it isn't connected. |

### Music sources

- **Local files** in `music/`: fully supported.
- **YouTube and SoundCloud links, and text searches:** resolved through yt-dlp. See Verification Status for a known YouTube playback failure.
- **Spotify and Apple Music:** **not supported.** Their audio is DRM-protected, and this yt-dlp version has no Spotify extractor. To play those songs, put audio files you have the rights to in `music/`, or use a YouTube/SoundCloud link to the same song.

## Setup

1. **Create the bot** in the [Discord Developer Portal](https://discord.com/developers/applications): New Application → Bot → Reset Token. Copy the token somewhere safe.
2. **Invite it** with OAuth2 URL Generator. Pick the scopes `bot` and `applications.commands`, and the permissions **View Channel**, **Connect**, and **Speak** for the music voice channel.
3. **Get the IDs.** Turn on Developer Mode in Discord (User Settings → Advanced). Then right-click the server and choose Copy Server ID, and right-click the voice channel and choose Copy Channel ID.
4. **Install:**
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt   # or: uv pip install --python .venv/bin/python -r requirements.txt
   # FFmpeg must be installed and on PATH (Debian/Ubuntu: sudo apt install ffmpeg)
   cp .env.example .env
   ```
5. **Configure** the non-secret settings in `.env`: `GUILD_ID`, `MUSIC_VOICE_CHANNEL_ID`, optionally `MUSIC_TEXT_CHANNEL_ID`, `MUSIC_DIR`, `AUTOPLAY_SHUFFLE`, `FFMPEG_PATH`, and `LOG_LEVEL`.
6. **Provide the token through the environment**, not a committed file:
   ```bash
   export DISCORD_MUSIC_BOT_TOKEN=...   # or use a secret manager
   ```
   The token can also go in `.env`, but `.env` is git-ignored and must never be committed.
7. Put audio files in `music/`. `make_ambient.sh` regenerates the 30-second ambient test track used in the lab.

**Keeping secrets out of git:** `.gitignore` excludes `.env`, `.env.*` (except `.env.example`), `bot.log`/`*.log`, `.venv/`, caches, and audio files in `music/`.

## Running

```bash
.venv/bin/python -m bot.main
```

Stop it with Ctrl+C. The bot leaves the voice channel cleanly.

### 24/7 deployment templates (not yet tested)

- `deploy/musically.service`: a systemd unit template. It runs as a dedicated non-root user, restarts on failure, reads the token from `/etc/musically.env` (mode 600, outside the project), and applies basic hardening.
- `Dockerfile`: a Python 3.13 slim image with FFmpeg that runs as a non-root user. Pass the token with `--env-file` and mount `music/`.

## Testing

```bash
.venv/bin/python -m pytest -v
```

The suite has 54 unit tests covering:
- config validation, defaults, invalid IDs, and token precedence
- folder scanning and shuffle/loop behavior
- queue priority and empty fallbacks
- the yt-dlp resolver, with mocked success and failure cases
- FFmpeg options for local files vs web streams, plus decoding a real local WAV through FFmpeg
- player state transitions with a mocked voice client: auto-play looping, user-track priority, skipping failed tracks, idle behavior, connect backoff, replay after disconnect, pause/resume/skip, the auto-play toggle, and rescanning

## Verification status (as of Dec 22, 2026)

**Verified**
- All 54 unit tests pass, and every Python file compiles.
- Read-only preflight through the Discord API: the bot identity (Musically), membership in the test server, and View/Connect/Speak access to the target voice channel.
- Live run in a private test server: the bot logged in, synced 8 slash commands to the server, connected to the configured voice channel, and auto-played the local 30-second test track on a loop. FFmpeg exited with code 0 at the end of each loop, and the log showed no Opus, PyNaCl, or davey errors.
- yt-dlp resolved a SoundCloud link, a YouTube link, and a text search on the lab machine. FFmpeg decoded 5 seconds of the SoundCloud and YouTube streams.

**Observed during the live run (from `bot.log`)**
- `/play` was used from Discord and queued requested songs, so that command reached the bot.
- 12:16 CT: a requested YouTube link ("Cody Carnes – Firm Foundation") was resolved and announced as "Now playing", but FFmpeg then got **HTTP 403 Forbidden** from YouTube's media server. The song did not play, and the bot moved on to local auto-play without crashing.
- 12:18 CT: a second requested YouTube link ("Firm Foundation" by Maverick City Music) started. Its FFmpeg process was still running about 37 seconds later and had read data from YouTube, with no 403 in the log. So YouTube playback in Discord is **intermittent**. The cause of the 403 has not been confirmed. yt-dlp also warns that no supported JavaScript runtime (Deno) is available.

**Unverified**
- That listeners actually heard the audio in the voice channel. This is confirmed only by logs.
- The slash commands `/skip`, `/queue`, `/pause`, `/resume`, `/nowplaying`, `/autoplay`, and `/join` as used by a real user. `/play` was used during the live run.
- SoundCloud playback inside Discord.
- Reconnecting after a real network or voice disconnect. This is covered only by unit tests with a mocked voice client.
- The systemd and Docker deployment templates.
- Long-running 24/7 stability.

## Troubleshooting

| Symptom | Things to check |
|---|---|
| `FFmpeg not found` at startup | Install FFmpeg (`ffmpeg -version`) or set `FFMPEG_PATH` to its full path. |
| Bot joins but nobody hears audio | Check that the bot has **Speak** in that channel and isn't server-muted. Confirm PyNaCl/davey are installed (`discord.py[voice]`). Look for FFmpeg errors in the log. |
| `Configuration error: ... is required` | `MUSIC_VOICE_CHANNEL_ID` must be set, and a token must be in `DISCORD_MUSIC_BOT_TOKEN` or `DISCORD_BOT_TOKEN`. IDs must be numeric. |
| Bot doesn't join the voice channel | The channel ID must be a voice or stage channel the bot can view and connect to. The log shows connect failures and backoff retries. |
| Voice disconnects | discord.py tries to reconnect on its own. If the connection is lost, the player loop forces a fresh connection with backoff (2 s doubling up to 60 s) and replays the interrupted song. |
| YouTube link resolves but fails with 403 | Seen intermittently (see above). Try updating yt-dlp (`.venv/bin/pip install -U yt-dlp`), installing Deno as a JS runtime, or using a SoundCloud link or local file. |
| yt-dlp warns "No supported JavaScript runtime" | Install [Deno](https://deno.com), which yt-dlp enables by default. Node works only if it is enabled explicitly. |
| Rate limiting / "Sign in to confirm you're not a bot" | YouTube may throttle automated requests. Local files keep auto-play running regardless. |
| Search returns a 24/7 live radio stream | Live streams never end on their own. Use `/skip` to move on. |
| Slash commands don't appear | Set `GUILD_ID` to sync to that server instantly. Global sync can take up to an hour. Make sure the bot was invited with the `applications.commands` scope. |
| Skipped-song notices aren't posted | Set `MUSIC_TEXT_CHANNEL_ID`. Also note that a web stream that fails after playback starts (for example the 403 above) is currently not reported as "Skipped". |

## Interview talking points

- **Modular design:** config, models, playlist/queue, audio resolution, player loop, and Discord commands are separate modules, so the playback logic can be unit-tested without connecting to Discord.
- **Queue priority:** a `MusicQueue` serves user requests first (FIFO) and falls back to a local shuffle-bag playlist. The shuffle bag plays every local track once per cycle and avoids repeating the same track across cycle boundaries.
- **Resilience:** failed links are skipped instead of crashing the bot. Joining voice retries with exponential backoff. An interrupted song is put back at the front of the queue. When nothing is playable, the loop waits on an event with a timeout instead of busy-looping.
- **Non-blocking I/O:** yt-dlp runs in a worker thread so it doesn't block the Discord event loop. Web stream URLs are resolved again right before playback because they expire.
- **Testing:** 54 pytest tests use mocked yt-dlp and a mocked voice client. One test decodes real audio through FFmpeg.
- **Security hygiene:** the token comes from an environment variable, is never logged, and is excluded from git along with `.env` and logs.
- **Honest debugging:** a live test found an intermittent YouTube playback failure (HTTP 403) that the earlier command-line resolution test did not catch. That shows why end-to-end testing matters, and it is the next fix.

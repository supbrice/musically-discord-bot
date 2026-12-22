# Musically: 24/7 Discord Music Bot (Online Songs)

> **LAB / PORTFOLIO**: a personal lab project built to demonstrate Python, Discord bot development, online audio streaming, testing, and deployment skills. It is not production software and has no users or customers.

Musically is a standalone Python Discord bot that stays in one voice channel around the clock. It plays online songs (YouTube, SoundCloud, or search queries) from a plain-text auto-play playlist, and members can request songs with slash commands. Requested songs always play before the auto-play playlist.

## Architecture

```
Discord slash commands ──► bot/main.py ──► bot/player.py (MusicPlayer, 24/7 loop)
                                              │
                          ┌───────────────────┼────────────────────┐
                          ▼                   ▼                    ▼
                   bot/playlist.py      bot/audio.py          Discord voice
                   MusicQueue:          yt-dlp resolver       (discord.py +
                   user queue first,    (worker thread,       FFmpeg → Opus)
                   then OnlinePlaylist  on-demand) +
                   from playlist.txt    FFmpegPCMAudio options
bot/config.py ── settings from environment / .env (token never logged)
bot/models.py ── Track dataclass
```

| Module | Responsibility |
|---|---|
| `bot/config.py` | Loads and validates settings, including `AUTOPLAY_PLAYLIST_FILE` (default `./playlist.txt`). Reads `DISCORD_MUSIC_BOT_TOKEN` first, then falls back to `DISCORD_BOT_TOKEN`. The token is left out of `repr` and never logged. |
| `bot/models.py` | `Track` dataclass: `title`, `source` (URL or search), `source_type`, `requested_by`, `duration`, `webpage_url`. |
| `bot/playlist.py` | Reads `playlist.txt` (one entry per line; blank lines and `#` comments ignored) and appends new entries. `OnlinePlaylist` loops through the entries, using a shuffle bag so every entry plays once per cycle. `MusicQueue` serves user-queued tracks before auto-play. |
| `bot/audio.py` | Resolves links and searches with yt-dlp in a worker thread, and detects live streams. Failed links raise a clean error. Builds `FFmpegPCMAudio` with reconnect options and HTTP headers for web streams. |
| `bot/player.py` | The 24/7 loop: joins the configured voice channel, reconnects with backoff, resolves each track right before playback, skips failed or live entries, backs off when entries keep failing, reloads the playlist file about every 60 s, and provides the playback controls. |
| `bot/main.py` | discord.py entry point, 15 slash commands, optional server-scoped command sync, and clean shutdown. |

**Playback order:** requested songs (first in, first out) → online auto-play playlist → idle wait if both are empty or auto-play is off.
A requested song waits for the current track to finish. It does not interrupt it, but `/skip` moves on right away.

**On-demand resolving:** playlist entries and queued songs store only the original URL or search. yt-dlp resolves a fresh stream URL right before each play, so links don't expire while waiting.

## Slash commands

| Command | What it does |
|---|---|
| `/play <query>` | Queues a YouTube, SoundCloud, Spotify, or Apple Music track link, or a search. |
| `/skip` | Skips the current song. |
| `/next` | Same as `/skip`: skips the current song and moves to the next one. |
| `/previous` | Goes back to the previous song from playback history (last 50 songs). Repeated use steps further back. Replies if there is no earlier song. Works after `/stop` too. |
| `/queue` | Shows the current song, requested songs, and player status. |
| `/pause` / `/resume` | Pauses or resumes playback. |
| `/nowplaying` | Shows the current song. |
| `/autoplay [enabled]` | Turns online 24/7 auto-play on or off, or toggles it if no value is given. Requested songs still play. |
| `/join` | Makes the bot reconnect to the configured music voice channel if it isn't connected. |
| `/stop` | Stops the current song, clears requested songs, and turns auto-play off. Musically stays in the voice channel. `/play` still plays a requested song afterwards. |
| `/playlist_add <url_or_query>` | Checks the song with yt-dlp, appends it to `playlist.txt`, and reloads the playlist. Rejects live streams and duplicates. |
| `/playlist_list` | Shows the 24/7 auto-play playlist entries. |
| `/playlist_remove <target>` | Removes one entry from `playlist.txt` by its number from `/playlist_list` or by a case-insensitive part of the entry. Keeps comments and other lines, reloads right away, and replies with what was removed. If the text matches more than one entry, it asks for the number instead. |
| `/lyrics [song]` | Shows lyrics from the free LRCLIB API (no API key). Without `song`, it uses the song playing now. Cleans noisy YouTube title text such as `(Official Video)` or `\| Artist`, and splits long lyrics into Discord-safe messages. |

## Automatic Now Playing messages

Each time a new song starts, Musically posts a chat message such as:

```
🎵 Now playing: **Flickermood** (3:33) · auto-play · <https://soundcloud.com/forss/flickermood>
```

The message goes to `MUSIC_TEXT_CHANNEL_ID` if that is set. Otherwise it goes to the built-in text chat of the music voice channel. The message is sent in the background. If the bot lacks **Send Messages** permission, or Discord returns an error, the bot logs a warning and playback continues.

## Music sources

- **YouTube and SoundCloud links, and text searches:** resolved through yt-dlp. YouTube playback in Discord has been intermittent (see Verification Status).
- **Automatic SoundCloud fallback:** when YouTube fails (for example YouTube's "Sign in to confirm you’re not a bot" check or HTTP 403), the bot looks up the video's public title and channel through YouTube oEmbed and searches SoundCloud for the same song. Candidates must match the song title and, when the artist is known, the artist, and remixes, covers, and other altered versions are skipped, so an unrelated track is not played. DRM-protected SoundCloud tracks are skipped, full-length tracks (60 seconds or longer) are preferred, and a 30-second SoundCloud Go+ preview is used only if no full match is found. If nothing matches, the request fails with a clear error. There is no DRM bypass.
- **Live streams:** skipped, because they never end and would stop the playlist from advancing.
- **Spotify and Apple Music track links:** supported by **link matching**. The bot reads the song title and artist from public metadata (Spotify oEmbed/page tags, Apple iTunes Lookup/page tags), then searches SoundCloud and, if needed, YouTube for a matching audio result. It skips live streams and results that fail to load, such as DRM-protected SoundCloud tracks. No audio is taken from Spotify or Apple Music, and there is no DRM bypass. Album, playlist, and artist links are rejected with a message. The match is a search result, so it may occasionally be a different version (for example a music video or cover).
- **Local audio files:** removed. The bot is online-only.

Only add music you have the right to play in your server.

## Playlist file

`playlist.txt` (see `playlist.example.txt`):

```
# comment
https://soundcloud.com/artist/track-name
https://www.youtube.com/watch?v=VIDEO_ID
peaceful ambient piano instrumental
```

The default file contains two public SoundCloud tracks that were resolved with yt-dlp and decoded with FFmpeg on Dec 22, 2026. Both have a fixed length and are not live streams.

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
5. **Configure** the non-secret settings in `.env`: `GUILD_ID`, `MUSIC_VOICE_CHANNEL_ID`, optionally `MUSIC_TEXT_CHANNEL_ID`, `AUTOPLAY_PLAYLIST_FILE`, `AUTOPLAY_SHUFFLE`, `FFMPEG_PATH`, and `LOG_LEVEL`.
6. **Provide the token through the environment**, not a committed file:
   ```bash
   export DISCORD_MUSIC_BOT_TOKEN=...   # or use a secret manager
   ```
7. Edit `playlist.txt` to choose the 24/7 songs.

**Keeping secrets out of git:** `.gitignore` excludes `.env`, `.env.*` (except `.env.example`), `bot.log`/`*.log`, `.venv/`, and caches.

## Running

```bash
.venv/bin/python -m bot.main
```

Stop it with Ctrl+C. The bot leaves the voice channel cleanly.

### 24/7 deployment templates (not yet tested)

- `deploy/musically.service`: a systemd unit template. It runs as a dedicated non-root user, restarts on failure, reads the token from `/etc/musically.env` (mode 600, outside the project), and lets the bot write `playlist.txt` for `/playlist_add`.
- `Dockerfile`: a Python 3.13 slim image with FFmpeg that runs as a non-root user and includes `playlist.txt`. Pass the token with `--env-file`. Mount `playlist.txt` if you want `/playlist_add` changes to persist.

## Testing

```bash
.venv/bin/python -m pytest -v
```

The unit tests cover:
- config validation, defaults, invalid IDs, and token precedence
- playlist file parsing, appending, and shuffle/loop behavior
- queue priority and empty fallbacks
- the yt-dlp resolver, with mocked success and failure cases, and live-stream detection
- FFmpeg options for web streams
- player behavior with a mocked voice client: online auto-play looping, user-track priority, skipping failed resolves, detecting streams that fail right after starting, backoff when everything fails, skipping live streams, idle behavior, connect backoff, replay after disconnect, pause/resume/skip, the auto-play toggle, playlist reload, and `/playlist_add` logic

## Verification status

**Verified earlier (local-file version, Dec 22, 2026)**
- Live run in a private test server: login, 8 slash commands synced, voice connection, and looping a local test track with FFmpeg exit code 0.
- yt-dlp resolved a SoundCloud link, a YouTube link, and a text search. FFmpeg decoded 5 seconds of the SoundCloud and YouTube streams.
- During that run, one YouTube request failed with **HTTP 403 Forbidden** from YouTube's media server. A later YouTube request started streaming without a 403.

**Online-only version**
- Unit tests pass (`.venv/bin/python -m pytest -v`).
- Live run on Dec 22, 2026 in the private test server, from `bot.log`:
  - 12:22:31 CT: loaded 2 auto-play entries from `playlist.txt`.
  - 12:22:31 CT: "Synced 10 slash commands to guild".
  - 12:22:34 CT: logged in as Musically, "Voice connection complete", and connected to the configured voice channel.
  - 12:22:36 CT: "Now playing: Ambient Piano (Background Music) [auto-play] (resolved via yt-dlp)". FFmpeg streamed from SoundCloud.
  - 12:23:46 CT: FFmpeg finished that track with return code 0. At 12:23:49 CT the next entry, "Flickermood", started (resolved via yt-dlp).
  - No errors or warnings in the log.

**Unverified**
- Whether listeners actually hear the audio. Playback is confirmed only by logs.
**Spotify / Apple Music matching and /stop (Dec 22, 2026)**
- 77 unit tests pass, including mocked Spotify oEmbed/page metadata, Apple iTunes Lookup/page metadata, SoundCloud-to-YouTube fallback, metadata failures, and /stop behavior, plus automatic Now Playing announcements and graceful handling when sending fails.
- Live metadata check: a public Spotify track link and public Apple Music album (`?i=`) and song links for "Never Gonna Give You Up" all resolved to "Rick Astley - Never Gonna Give You Up". The audio match came from YouTube because the first SoundCloud search result was DRM-protected and was skipped.
- Not yet verified: Spotify/Apple Music links played inside Discord through /play or playlist.txt, /stop used by a real user, and Now Playing messages posted in Discord.

- Most slash commands as used by a real user.
- Reconnecting after a real network or voice disconnect. This is covered only by unit tests with a mocked voice client.
- The systemd and Docker deployment templates.
- Long-running 24/7 stability.

## Troubleshooting

| Symptom | Things to check |
|---|---|
| `FFmpeg not found` at startup | Install FFmpeg (`ffmpeg -version`) or set `FFMPEG_PATH` to its full path. |
| Bot joins but nobody hears audio | Check that the bot has **Speak** in that channel and isn't server-muted. Confirm PyNaCl/davey are installed (`discord.py[voice]`). Look for FFmpeg errors in the log. |
| `Configuration error: ... is required` | `MUSIC_VOICE_CHANNEL_ID` must be set, and a token must be in `DISCORD_MUSIC_BOT_TOKEN` or `DISCORD_BOT_TOKEN`. IDs must be numeric. |
| Voice disconnects | discord.py tries to reconnect on its own. If the connection is lost, the player loop forces a fresh connection with backoff (2 s doubling up to 60 s) and replays the interrupted song. |
| `Skipping '...'` warnings | The entry could not be resolved, is a live stream, or the stream ended within 5 seconds (for example HTTP 403). If every entry keeps failing, the bot waits 20 s before trying again. |
| YouTube resolves but fails with 403 | Try updating yt-dlp, installing Deno as a JS runtime, or using SoundCloud links. |
| yt-dlp warns "No supported JavaScript runtime" | Install [Deno](https://deno.com), which yt-dlp enables by default. |
| Rate limiting / "Sign in to confirm you're not a bot" | YouTube may throttle automated requests. Keep backup entries from other sites in the playlist. |
| Playlist edits not picked up | The file is checked about every 60 s. `/playlist_add` reloads immediately. |
| Slash commands don't appear | Set `GUILD_ID` to sync to that server instantly. Global sync can take up to an hour. Make sure the bot was invited with the `applications.commands` scope. |
| Skipped-song notices aren't posted | Set `MUSIC_TEXT_CHANNEL_ID`. |

## Interview talking points

- **Modular design:** config, models, playlist/queue, audio resolution, player loop, and Discord commands are separate modules, so the playback logic can be unit-tested without connecting to Discord.
- **Queue priority:** a `MusicQueue` serves user requests first (FIFO) and falls back to an online shuffle-bag playlist. The shuffle bag plays every entry once per cycle and avoids repeating the same entry across cycle boundaries.
- **Expiring stream URLs:** only the original URL or search is stored. yt-dlp resolves a fresh stream right before playback.
- **Resilience:** failed links, live streams, and streams that die right after starting are skipped instead of crashing the bot. Repeated failures trigger a backoff. Joining voice retries with exponential backoff. An interrupted song is put back at the front of the queue. When nothing is playable, the loop waits on an event with a timeout instead of busy-looping.
- **Non-blocking I/O:** yt-dlp runs in a worker thread so it doesn't block the Discord event loop.
- **Testing:** pytest tests use mocked yt-dlp and a mocked voice client.
- **Security hygiene:** the token comes from an environment variable, is never logged, and is excluded from git along with `.env` and logs.
- **Honest debugging:** live testing found intermittent YouTube HTTP 403 errors that command-line resolution tests did not catch. Detecting streams that end right after they start was added because of this.

## Fixed: silent playback with davey 0.2.x

On Dec 22, 2026, Bryz saw Musically's green speaking ring in 🎶︱worship but heard nothing. FFmpeg was decoding normal, non-silent audio: the SoundCloud tracks measured -17 dB and -29 dB mean volume. libopus 1.5.2 was loaded, and the bot was sending about 50 UDP voice packets per second.

The cause was the voice encryption library. `davey` 0.2.x changed how DAVE encryption keys are installed, and discord.py 2.7.1 doesn't make the new calls. As a result, listeners can't decrypt the bot's audio (upstream issues Rapptz/discord.py#10549 and #10557). `requirements.txt` now pins `davey==0.1.7`.

**/next and /previous (Dec 22, 2026)**
- Added with unit tests for going back one song, stepping back repeatedly, empty history, going back after `/stop` with auto-play off, and bounded history. Not yet verified: `/next` and `/previous` used by a real user in Discord.

**YouTube HTTP 403 fix (Dec 22, 2026)**
- At 12:36 PM CT a requested YouTube link (`uOP4s8fOEm0`, "Firm Foundation") was announced as Now Playing, then FFmpeg got **HTTP 403 Forbidden** from YouTube about 0.2 s later, and the bot skipped to auto-play.
- Cause found in lab tests: YouTube intermittently returned 403 for stream URLs from yt-dlp's default clients (VISIONOS, and TVHTML5 when the Node runtime was enabled). The same video succeeded on some attempts and failed on others.
- Change: yt-dlp now uses the `tv_simply` YouTube client, enables the Node JS runtime, and prefers m4a audio. If a stream still dies within 5 seconds, the bot re-resolves and retries the same song up to 3 times before skipping it.
- Skip notices now go to `MUSIC_TEXT_CHANNEL_ID` or the voice channel chat: "⚠️ Couldn't stream **<title>** (skipped)."
- Lab result for `uOP4s8fOEm0` with the `tv_simply` client: 12 of 12 ten-second decodes succeeded with no 403, and a full decode of the 520 s video completed (519.9 s decoded). Through the bot's own resolver, 3 of 3 ten-second decodes succeeded. This is lab decoding only; playback of this link inside Discord after the fix is unverified.
- 84 unit tests pass.

**YouTube "Sign in to confirm you're not a bot" (Dec 22, 2026, about 12:49 PM CT)**
- After the 403 fix was deployed (bot restarted 12:47 PM CT), YouTube began refusing yt-dlp requests from this machine with "Sign in to confirm you're not a bot". At about 12:50 PM CT every tested client (`tv_simply`, `tv`, `web_embedded`, `android`, `ios`, `mweb`, `web_safari`, default) failed to resolve `uOP4s8fOEm0`. SoundCloud still resolved and decoded.
- The live bot's log shows the same error once for `JzxYp-cAVPc`.
- This is a YouTube-side block, separate from the 403 issue. The usual workaround is passing YouTube cookies, which was **not** done. So YouTube playback is currently **not reliable** and the `uOP4s8fOEm0` decode check could not be repeated at this time.

**/playlist_remove and /lyrics (Dec 22, 2026)**
- Added with unit tests (number and substring removal, comments preserved, out-of-range, not found, ambiguous match, title cleanup, mocked LRCLIB responses, not found, service errors, chunking). A live LRCLIB lookup for "Firm Foundation (He Won't) - Maverick City Music" returned lyrics (3,546 characters). Not yet verified: either command used by a real user in Discord.

**Automatic SoundCloud fallback (Dec 22, 2026)**
- 116 unit tests pass, including the mocked SoundCloud fallback tests in `tests/test_soundcloud_fallback.py`.
- Live resolution check from this cloud host (YouTube returned the bot-check error for all 4 links):
  - `uOP4s8fOEm0` (Firm Foundation): SoundCloud fallback returned a 30-second preview, "Firm Foundation (He Won’t)" by Cody Carnes (30.0 s). FFmpeg decoded 5 seconds.
  - `lnHfNb0UNf4` (For My Good): no non-DRM match by the original artists; the fallback failed with a clean error.
  - `LpgAy9M2OcY` (Hand of God): no non-DRM match by the original artists; the fallback failed with a clean error.
  - `JzxYp-cAVPc` (I Know A Name): SoundCloud fallback returned a 30-second preview, "I Know A Name" by Elevation Worship (30.0 s). FFmpeg decoded 5 seconds.
- The full-length SoundCloud uploads by the original artists for these songs were DRM-protected, so no full-length fallback was available from this host.

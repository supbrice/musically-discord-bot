"""Discord entry point: slash commands and 24/7 music voice channel."""

from __future__ import annotations

import logging
import shutil
import sys
from typing import Any, Optional

import discord
from discord import app_commands
from discord.ext import commands

from .config import Config, ConfigError, load_config
from .lyrics import LyricsError, chunk_lyrics, clean_title, fetch_lyrics
from .models import Track
from .player import MusicPlayer, PlayerError
from .playlist import MusicQueue, OnlinePlaylist, load_playlist_file

log = logging.getLogger("musicbot")


def format_now_playing(track: Track) -> str:
    """Build the automatic Now Playing chat message."""
    text = f"🎵 Now playing: **{track.title}**"
    if track.duration:
        total = int(track.duration)
        text += f" ({total // 60}:{total % 60:02d})"
    label = "auto-play" if track.is_autoplay else f"requested by {track.requested_by or 'someone'}"
    text += f" · {label}"
    if track.webpage_url:
        text += f" · <{track.webpage_url}>"
    return text


class MusicBot(commands.Bot):
    def __init__(self, config: Config) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.voice_states = True
        super().__init__(command_prefix=commands.when_mentioned, intents=intents)
        self.config = config
        entries = load_playlist_file(config.autoplay_playlist_file)
        log.info("Loaded %d auto-play entries from %s", len(entries), config.autoplay_playlist_file)
        playlist = OnlinePlaylist(entries, shuffle=config.autoplay_shuffle)
        self.queue = MusicQueue(playlist, autoplay=True)
        self.player = MusicPlayer(
            config,
            self.queue,
            connect=self._connect_voice,
            notify=self._notify_text,
            announce=self._announce_now_playing,
        )
        self._register_commands()

    # ------------------------------------------------------------ voice helpers
    async def _connect_voice(self) -> Optional[discord.VoiceClient]:
        channel = self.get_channel(self.config.music_voice_channel_id)
        if channel is None:
            channel = await self.fetch_channel(self.config.music_voice_channel_id)
        if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            raise RuntimeError(f"Channel {self.config.music_voice_channel_id} is not a voice channel")

        existing = channel.guild.voice_client
        if existing is not None:
            if existing.is_connected() and existing.channel and existing.channel.id == channel.id:
                return existing  # type: ignore[return-value]
            if existing.is_connected():
                await existing.move_to(channel)
                return existing  # type: ignore[return-value]
            await existing.disconnect(force=True)

        vc = await channel.connect(reconnect=True, timeout=30.0, self_deaf=True)
        if isinstance(channel, discord.StageChannel):
            me = channel.guild.me
            if me is not None and me.voice is not None and me.voice.suppress:
                try:
                    await me.edit(suppress=False)
                except discord.HTTPException:
                    log.warning("Joined a Stage channel but could not become a speaker")
        return vc

    async def _notify_text(self, message: str) -> None:
        """Post a notice (e.g. skipped track) to MUSIC_TEXT_CHANNEL_ID or the voice channel chat."""
        channel = await self._announce_channel()
        if channel is None or not isinstance(channel, discord.abc.Messageable):
            return
        try:
            await channel.send(message, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            log.warning("Missing permission to post a notice (needs View Channel + Send Messages)")
        except discord.HTTPException as exc:
            log.warning("Could not post notice: %s", exc)

    async def _announce_channel(self) -> Optional[Any]:
        """MUSIC_TEXT_CHANNEL_ID if set, otherwise the music voice channel's built-in chat."""
        channel_id = self.config.music_text_channel_id or self.config.music_voice_channel_id
        channel = self.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.fetch_channel(channel_id)
            except discord.HTTPException as exc:
                log.warning("Now Playing channel %s not found: %s", channel_id, exc)
                return None
        return channel

    async def _announce_now_playing(self, track: Track) -> None:
        channel = await self._announce_channel()
        if channel is None or not isinstance(channel, discord.abc.Messageable):
            return
        try:
            await channel.send(
                format_now_playing(track),
                allowed_mentions=discord.AllowedMentions.none(),
                suppress_embeds=True,
            )
        except discord.Forbidden:
            log.warning(
                "Missing permission to post Now Playing in channel %s (needs View Channel + Send Messages)",
                getattr(channel, "id", "?"),
            )
        except discord.HTTPException as exc:
            log.warning("Could not post Now Playing message: %s", exc)

    # ------------------------------------------------------------ lifecycle
    async def setup_hook(self) -> None:
        if self.config.guild_id:
            guild = discord.Object(id=self.config.guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            log.info("Synced %d slash commands to guild %s", len(synced), self.config.guild_id)
        else:
            synced = await self.tree.sync()
            log.info("Synced %d global slash commands (may take up to an hour to appear)", len(synced))

    async def on_ready(self) -> None:
        log.info("Logged in as %s (id %s)", self.user, getattr(self.user, "id", "?"))
        self.player.start()

    async def close(self) -> None:
        log.info("Shutting down")
        await self.player.stop()
        await super().close()

    # ------------------------------------------------------------ commands
    def _register_commands(self) -> None:
        bot = self

        @self.tree.command(name="play", description="Add a song to the queue (YouTube, SoundCloud, Spotify, or Apple Music link, or search)")
        @app_commands.describe(query="A YouTube, SoundCloud, Spotify, or Apple Music link, or a search")
        async def play(interaction: discord.Interaction, query: str) -> None:
            await interaction.response.defer(thinking=True)
            try:
                track, position = await bot.player.enqueue(
                    query, requested_by=interaction.user.display_name
                )
            except PlayerError as exc:
                await interaction.followup.send(f"❌ {exc}")
                return
            ahead = position - 1 + (1 if bot.player.current and not bot.player.current.is_autoplay else 0)
            note = "" if ahead == 0 else f" ({ahead} requested song(s) ahead)"
            await interaction.followup.send(f"➕ Queued **{track.display()}**{note}")

        @self.tree.command(name="skip", description="Skip the current song")
        async def skip(interaction: discord.Interaction) -> None:
            skipped = bot.player.skip()
            if skipped is None:
                await interaction.response.send_message("Nothing is playing.")
            else:
                await interaction.response.send_message(f"⏭️ Skipped **{skipped.title}**")

        @self.tree.command(name="next", description="Skip to the next song (same as /skip)")
        async def next_(interaction: discord.Interaction) -> None:
            skipped = bot.player.skip()
            if skipped is None:
                await interaction.response.send_message("Nothing is playing.")
            else:
                await interaction.response.send_message(f"⏭️ Skipped **{skipped.title}**")

        @self.tree.command(name="previous", description="Play the previous song from playback history")
        async def previous(interaction: discord.Interaction) -> None:
            prev = bot.player.previous()
            if prev is None:
                await interaction.response.send_message("⏮️ There is no previous song to go back to.")
            else:
                await interaction.response.send_message(f"⏮️ Going back to **{prev.title}**")

        @self.tree.command(name="stop", description="Stop playback, clear requested songs, and turn auto-play off")
        async def stop(interaction: discord.Interaction) -> None:
            stopped, cleared = bot.player.stop_playback()
            parts = ["⏹️ Stopped."]
            if stopped is not None:
                parts.append(f"Ended **{stopped.title}**.")
            if cleared:
                parts.append(f"Cleared {cleared} requested song(s).")
            parts.append("Auto-play is off. Use /play to play a song, or /autoplay on to resume 24/7 auto-play.")
            await interaction.response.send_message(" ".join(parts))

        @self.tree.command(name="queue", description="Show requested songs and player status")
        async def queue(interaction: discord.Interaction) -> None:
            lines = []
            current = bot.player.now_playing()
            if current:
                label = "auto-play" if current.is_autoplay else f"requested by {current.requested_by or 'someone'}"
                state = "⏸️ Paused" if bot.player.paused else "▶️ Now playing"
                lines.append(f"{state}: **{current.display()}** ({label})")
            items = bot.player.queue_snapshot()
            if items:
                lines.append("**Up next (requested):**")
                for i, t in enumerate(items[:15], 1):
                    lines.append(f"{i}. {t.display()} — {t.requested_by or 'someone'}")
                if len(items) > 15:
                    lines.append(f"…and {len(items) - 15} more")
            else:
                lines.append("No requested songs in the queue.")
            status = bot.player.status()
            lines.append(
                f"Auto-play: {'on' if status['autoplay'] else 'off'} · playlist entries: {status['playlist_entries']} · state: {status['state']}"
            )
            await interaction.response.send_message("\n".join(lines))

        @self.tree.command(name="pause", description="Pause playback")
        async def pause(interaction: discord.Interaction) -> None:
            msg = "⏸️ Paused." if bot.player.pause() else "Nothing is playing to pause."
            await interaction.response.send_message(msg)

        @self.tree.command(name="resume", description="Resume playback")
        async def resume(interaction: discord.Interaction) -> None:
            msg = "▶️ Resumed." if bot.player.resume() else "Playback is not paused."
            await interaction.response.send_message(msg)

        @self.tree.command(name="nowplaying", description="Show the current song")
        async def nowplaying(interaction: discord.Interaction) -> None:
            current = bot.player.now_playing()
            if current is None:
                await interaction.response.send_message("Nothing is playing right now.")
                return
            label = "auto-play" if current.is_autoplay else f"requested by {current.requested_by or 'someone'}"
            paused = " (paused)" if bot.player.paused else ""
            link = f" <{current.webpage_url}>" if current.webpage_url else ""
            await interaction.response.send_message(f"🎶 **{current.display()}**{paused} — {label}{link}")

        @self.tree.command(name="autoplay", description="Turn online 24/7 auto-play on or off")
        @app_commands.describe(enabled="Leave empty to toggle")
        async def autoplay(interaction: discord.Interaction, enabled: Optional[bool] = None) -> None:
            state = bot.player.toggle_autoplay(enabled)
            await interaction.response.send_message(
                f"🔁 Online auto-play is now **{'on' if state else 'off'}**. Requested songs still play either way."
            )

        @self.tree.command(name="join", description="Make the bot (re)join the music voice channel")
        async def join(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True, thinking=True)
            vc = bot.player.voice
            if vc is not None and vc.is_connected():
                await interaction.followup.send("✅ Already connected to the music channel.")
                return
            bot.player.wake()
            await interaction.followup.send("🔄 Reconnecting to the music channel…")

        @self.tree.command(name="playlist_add", description="Add an online song to the 24/7 auto-play playlist")
        @app_commands.describe(url_or_query="A YouTube, SoundCloud, Spotify, or Apple Music link, or a search")
        async def playlist_add(interaction: discord.Interaction, url_or_query: str) -> None:
            await interaction.response.defer(thinking=True)
            try:
                title, count = await bot.player.playlist_add(url_or_query)
            except PlayerError as exc:
                await interaction.followup.send(f"❌ {exc}")
                return
            await interaction.followup.send(f"✅ Added **{title}** to the 24/7 playlist ({count} entries).")

        @self.tree.command(name="playlist_list", description="Show the 24/7 online auto-play playlist")
        async def playlist_list(interaction: discord.Interaction) -> None:
            entries = bot.player.playlist_entries()
            if not entries:
                await interaction.response.send_message("The 24/7 playlist is empty. Add songs with /playlist_add.")
                return
            lines = [f"**24/7 playlist ({len(entries)} entries, auto-play {'on' if bot.player.queue.autoplay else 'off'}):**"]
            for i, e in enumerate(entries[:25], 1):
                lines.append(f"{i}. {e}")
            if len(entries) > 25:
                lines.append(f"…and {len(entries) - 25} more")
            await interaction.response.send_message("\n".join(lines))

        @self.tree.command(name="playlist_remove", description="Remove a song from the 24/7 auto-play playlist")
        @app_commands.describe(target="Entry number from /playlist_list, or part of the link or title")
        async def playlist_remove(interaction: discord.Interaction, target: str) -> None:
            try:
                removed, number, remaining = bot.player.playlist_remove(target)
            except PlayerError as exc:
                await interaction.response.send_message(f"\u274c {exc}", ephemeral=True)
                return
            await interaction.response.send_message(
                f"\U0001f5d1\ufe0f Removed #{number} **{discord.utils.escape_markdown(removed)}** from the 24/7 playlist ({remaining} entries left)."
            )

        @self.tree.command(name="lyrics", description="Show lyrics for the current song or a song you name")
        @app_commands.describe(song="Song name (optional; defaults to the song playing now)")
        async def lyrics(interaction: discord.Interaction, song: Optional[str] = None) -> None:
            title = " ".join((song or "").split())
            if not title:
                current = bot.player.now_playing()
                if current is None:
                    await interaction.response.send_message(
                        "Nothing is playing right now. Use /lyrics song:<name> to search for lyrics.", ephemeral=True
                    )
                    return
                title = current.title
            query = clean_title(title) or title
            await interaction.response.defer(thinking=True)
            try:
                text = await fetch_lyrics(query)
            except LyricsError as exc:
                log.warning("Lyrics lookup failed for %r: %s", query, exc)
                await interaction.followup.send("\u26a0\ufe0f The lyrics service could not be reached right now. Please try again later.")
                return
            except Exception:
                log.exception("Unexpected lyrics lookup error for %r", query)
                await interaction.followup.send("\u26a0\ufe0f The lyrics service could not be reached right now. Please try again later.")
                return
            if not text:
                await interaction.followup.send(f"No lyrics found for **{discord.utils.escape_markdown(query)}**.")
                return
            chunks = chunk_lyrics(f"\U0001f4dc Lyrics: {query}\n\n{text}")
            for chunk in chunks[:5]:
                await interaction.followup.send(chunk, allowed_mentions=discord.AllowedMentions.none())
            if len(chunks) > 5:
                await interaction.followup.send("(Lyrics truncated.)")

        @self.tree.error
        async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
            log.exception("Slash command failed", exc_info=error)
            msg = "Something went wrong running that command."
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)


def main() -> int:
    try:
        config = load_config()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    logging.basicConfig(
        level=getattr(logging, config.log_level),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )
    if shutil.which(config.ffmpeg_path) is None:
        log.error("FFmpeg not found at %r. Install FFmpeg or set FFMPEG_PATH.", config.ffmpeg_path)
        return 2

    bot = MusicBot(config)
    try:
        bot.run(config.token, log_handler=None)
    except discord.LoginFailure:
        log.error("Discord rejected the bot token. Check DISCORD_MUSIC_BOT_TOKEN.")
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""24/7 music player: auto-join, reconnect with backoff, continuous online playback."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from . import audio
from .audio import AudioResolveError
from .config import Config
from .models import Track
from .playlist import MusicQueue, PlaylistRemoveError, append_playlist_entry, load_playlist_file, remove_playlist_entry

log = logging.getLogger(__name__)

ConnectFn = Callable[[], Awaitable[Any]]
SourceBuilder = Callable[..., Any]
WebResolver = Callable[[str], Awaitable[Any]]
NotifyFn = Callable[[str], Awaitable[None]]
AnnounceFn = Callable[[Track], Awaitable[None]]

# A track that "ends" sooner than this (and well before its known duration)
# is treated as a failed stream, e.g. FFmpeg getting HTTP 403 from the host.
EARLY_END_SECONDS = 5.0


class PlayerError(Exception):
    """User-facing player error (bad request, nothing to control, etc.)."""


class MusicPlayer:
    """Keeps the bot in the configured voice channel and plays online music non-stop.

    Order of playback: user-queued tracks first, then the online auto-play
    playlist (AUTOPLAY_PLAYLIST_FILE). Every track is resolved with yt-dlp right
    before playback. If neither source has anything, the loop idles on an event
    with a timeout instead of busy-looping.
    """

    def __init__(
        self,
        config: Config,
        queue: MusicQueue,
        *,
        connect: ConnectFn,
        source_builder: Optional[SourceBuilder] = None,
        web_resolver: Optional[WebResolver] = None,
        notify: Optional[NotifyFn] = None,
        announce: Optional[AnnounceFn] = None,
        idle_timeout: float = 10.0,
        backoff_initial: float = 2.0,
        backoff_max: float = 60.0,
        failure_delay: float = 1.0,
        failure_backoff: float = 20.0,
        reload_interval: float = 60.0,
    ) -> None:
        self.config = config
        self.queue = queue
        self._connect = connect
        self._source_builder = source_builder or audio.build_ffmpeg_source
        self._web_resolver = web_resolver or audio.resolve_web
        self._notify = notify
        self._announce = announce
        self._announce_tasks: set[asyncio.Task] = set()
        self.history_limit = 50
        self._history: List[Track] = []
        self._hist_pos = -1  # index in _history of the current/last started track
        self._pending_history_pos: Optional[int] = None  # set when replaying from history
        self._suppress_history = False  # set when replaying after a disconnect
        self.max_stream_retries = 3
        self._stream_retries = 0

        self.idle_timeout = idle_timeout
        self.backoff_initial = backoff_initial
        self.backoff_max = backoff_max
        self.failure_delay = failure_delay
        self.failure_backoff = failure_backoff
        self.reload_interval = reload_interval

        self.voice: Any = None
        self.current: Optional[Track] = None
        self.state = "stopped"  # stopped|connecting|playing|paused|idle|backoff
        self.paused = False
        self.running = False

        self.tracks_played = 0
        self.tracks_failed = 0
        self.connect_failures = 0
        self._consecutive_failures = 0
        self._backoff = backoff_initial
        self._interrupted = False
        self._skipped = False
        self._after_error: Optional[str] = None
        self._started_at = 0.0
        self._last_reload_check = 0.0
        self._playlist_mtime: Optional[float] = self._mtime()
        self._recent_failures: List[str] = []

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._wake: Optional[asyncio.Event] = None
        self._task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> asyncio.Task:
        if self._task is not None and not self._task.done():
            return self._task
        self._task = asyncio.get_running_loop().create_task(self.run(), name="music-player")
        return self._task

    async def stop(self) -> None:
        """Stop playback, leave voice, and end the loop."""
        self.running = False
        self._signal()
        task = self._task
        if task is not None and not task.done() and task is not asyncio.current_task():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=10)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                task.cancel()
        await self._disconnect_voice()
        self.state = "stopped"

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self.running = True
        log.info("Music player loop started")
        try:
            while self.running:
                try:
                    await self._tick()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("Unexpected error in player loop; continuing")
                    self.state = "backoff"
                    await self._wait(self.failure_delay)
        finally:
            self.running = False
            log.info("Music player loop stopped")

    # ------------------------------------------------------------------ main loop
    async def _tick(self) -> None:
        if not await self._ensure_connected():
            return

        vc = self.voice
        if self.paused:
            self.state = "paused"
            await self._wait(self.idle_timeout)
            return

        if self._is_active(vc):
            self.state = "playing"
            await self._wait(self.idle_timeout)
            return

        # Nothing is playing right now.
        if self.current is not None:
            finished = self.current
            interrupted = self._interrupted
            self.current = None
            self._interrupted = False
            if interrupted:
                log.info("Playback of %r interrupted by disconnect; replaying after reconnect", finished.title)
                self.queue.enqueue_front(finished)
                self._suppress_history = True
                self._reset_track_flags()
                return
            failure = self._end_failure(finished)
            self._reset_track_flags()
            if failure is not None:
                if self._stream_retries < self.max_stream_retries:
                    self._stream_retries += 1
                    log.warning(
                        "Stream for %r failed (%s); retrying with a fresh resolve (%d/%d)",
                        finished.title, failure, self._stream_retries, self.max_stream_retries,
                    )
                    self.queue.enqueue_front(finished)
                    self._suppress_history = True
                    await asyncio.sleep(0.5)
                    return
                self._stream_retries = 0
                await self._record_failure(finished, failure)
                await self._after_failure()
                return
            self._stream_retries = 0
            self.tracks_played += 1
            self._consecutive_failures = 0

        self._maybe_reload_playlist()
        track = self.queue.next_track()
        if track is None:
            self.state = "idle"
            await self._wait(self.idle_timeout)
            return

        ok = await self._play_track(track)
        if not ok:
            await self._after_failure()

    def _reset_track_flags(self) -> None:
        self._skipped = False
        self._after_error = None

    def _end_failure(self, track: Track) -> Optional[str]:
        """Return a failure reason if the track ended abnormally, else None."""
        if self._skipped:
            return None
        if self._after_error:
            return f"playback error: {self._after_error}"
        elapsed = time.monotonic() - self._started_at
        if elapsed < EARLY_END_SECONDS and (track.duration is None or track.duration > EARLY_END_SECONDS * 2):
            return f"stream ended after {elapsed:.1f}s (see FFmpeg errors above)"
        return None

    async def _after_failure(self) -> None:
        self._consecutive_failures += 1
        self.tracks_failed += 1
        playlist_size = len(self.queue.autoplay_playlist)
        threshold = max(3, playlist_size) if not self.queue.has_user_tracks else 3
        if self._consecutive_failures >= threshold:
            delay = self.failure_backoff
            log.warning("%d tracks failed in a row; waiting %.0fs before trying again", self._consecutive_failures, delay)
            self.state = "backoff"
            await self._wait(delay)
        elif self.queue.peek_source() is None:
            await self._wait(self.failure_delay)

    @staticmethod
    def _is_active(vc: Any) -> bool:
        try:
            return bool(vc.is_playing() or vc.is_paused())
        except Exception:
            return False

    async def _ensure_connected(self) -> bool:
        vc = self.voice
        if vc is not None:
            try:
                if vc.is_connected():
                    return True
            except Exception:
                pass
            log.warning("Voice client reports disconnected")
            if self.current is not None:
                self._interrupted = True
            await self._disconnect_voice()

        self.state = "connecting"
        try:
            vc = await self._connect()
            if vc is None or not vc.is_connected():
                raise ConnectionError("voice connection not established")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.connect_failures += 1
            delay = self._backoff
            self._backoff = min(self._backoff * 2, self.backoff_max)
            self.state = "backoff"
            log.warning("Could not join voice channel (%s); retrying in %.1fs", exc, delay)
            self.voice = None
            await self._wait(delay)
            return False

        self.voice = vc
        self._backoff = self.backoff_initial
        log.info("Connected to voice channel %s", self.config.music_voice_channel_id)
        return True

    async def _disconnect_voice(self) -> None:
        vc, self.voice = self.voice, None
        if vc is None:
            return
        try:
            await vc.disconnect(force=True)
        except Exception as exc:
            log.debug("Ignoring error while disconnecting voice: %s", exc)

    async def _play_track(self, track: Track) -> bool:
        try:
            resolved = await self._web_resolver(track.webpage_url or track.source)
            if getattr(resolved, "is_live", False):
                raise AudioResolveError("live streams are not supported for auto-play/queue playback")
            if resolved.title:
                track.title = resolved.title
            if resolved.duration:
                track.duration = resolved.duration
            if resolved.webpage_url:
                track.webpage_url = resolved.webpage_url
            source = self._source_builder(
                resolved.stream_url,
                "web",
                ffmpeg_path=self.config.ffmpeg_path,
                http_headers=resolved.http_headers,
            )
            self._reset_track_flags()
            self.voice.play(source, after=self._make_after(track))
        except asyncio.CancelledError:
            raise
        except AudioResolveError as exc:
            await self._record_failure(track, str(exc))
            return False
        except Exception as exc:
            await self._record_failure(track, f"{type(exc).__name__}: {exc}")
            return False

        self.current = track
        self._interrupted = False
        self._started_at = time.monotonic()
        self.state = "playing"
        self._record_history(track)
        self._schedule_announce(track)
        log.info(
            "Now playing: %s [%s] (resolved via yt-dlp)",
            track.title,
            "auto-play" if track.is_autoplay else "requested",
        )
        return True

    def _make_after(self, track: Track) -> Callable[[Optional[Exception]], None]:
        def _after(error: Optional[Exception]) -> None:
            if error is not None:
                log.warning("Playback error for %r: %s", track.title, error)
                self._after_error = str(error)
            loop = self._loop
            if loop is not None and not loop.is_closed():
                loop.call_soon_threadsafe(self._signal)

        return _after

    def _schedule_announce(self, track: Track) -> None:
        """Post the Now Playing message in the background; never blocks or breaks playback."""
        if self._announce is None:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._safe_announce(track))
        except RuntimeError:
            return
        self._announce_tasks.add(task)
        task.add_done_callback(self._announce_tasks.discard)

    async def _safe_announce(self, track: Track) -> None:
        try:
            await self._announce(track)  # type: ignore[misc]
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Could not post Now Playing message: %s: %s", type(exc).__name__, exc)

    @staticmethod
    def _history_copy(track: Track) -> Track:
        # Keep the original request (source / webpage_url) so it is re-resolved fresh later.
        return Track(
            title=track.title,
            source=track.source,
            source_type=track.source_type,
            requested_by=track.requested_by,
            duration=track.duration,
            webpage_url=track.webpage_url,
        )

    def _record_history(self, track: Track) -> None:
        if self._suppress_history:
            self._suppress_history = False
            self._pending_history_pos = None
            return
        if self._pending_history_pos is not None:
            self._hist_pos = self._pending_history_pos
            self._pending_history_pos = None
            # refresh stored metadata (title/duration) without changing the request
            if 0 <= self._hist_pos < len(self._history):
                self._history[self._hist_pos].title = track.title
                self._history[self._hist_pos].duration = track.duration
            return
        # A new track after going back drops the "forward" history.
        if self._hist_pos < len(self._history) - 1:
            del self._history[self._hist_pos + 1:]
        self._history.append(self._history_copy(track))
        if len(self._history) > self.history_limit:
            del self._history[: len(self._history) - self.history_limit]
        self._hist_pos = len(self._history) - 1

    def history_snapshot(self) -> List[Track]:
        return list(self._history)

    def previous(self) -> Optional[Track]:
        """Go back to the previous track in playback history.

        Returns the track that will play, or None if there is no earlier track.
        Repeated calls step further back.
        """
        if not self._history:
            return None
        vc = self.voice
        playing = self.current is not None and vc is not None and self._is_active(vc)
        # Step back from the history position of the current/last started track
        # (or from a pending go-back that has not started yet).
        base = self._pending_history_pos if self._pending_history_pos is not None else self._hist_pos
        target = base - 1
        if target < 0 or target >= len(self._history):
            return None
        prev = self._history_copy(self._history[target])
        self._pending_history_pos = target
        self._suppress_history = False
        if playing:
            self.paused = False
            self._skipped = True  # intentional change, not a failure
            self.queue.enqueue_front(prev)
            try:
                vc.stop()
            except Exception as exc:
                log.debug("Ignoring error while stopping playback: %s", exc)
        else:
            self.queue.enqueue_front(prev)
        self._signal()
        return prev

    async def _record_failure(self, track: Track, reason: str) -> None:
        log.warning("Skipping %r: %s", track.title, reason)
        self._recent_failures.append(f"{track.title}: {reason}")
        del self._recent_failures[:-10]
        if self._notify is not None:
            try:
                await self._notify(f"⚠️ Couldn't stream **{track.title}** (skipped).")
            except Exception:
                log.debug("Notifier failed", exc_info=True)

    # ------------------------------------------------------------------ playlist file
    def _mtime(self) -> Optional[float]:
        try:
            return self.config.autoplay_playlist_file.stat().st_mtime
        except OSError:
            return None

    def reload_playlist(self) -> int:
        """Reload the auto-play playlist file now. Returns the number of entries."""
        entries = load_playlist_file(self.config.autoplay_playlist_file)
        self._playlist_mtime = self._mtime()
        if entries != self.queue.autoplay_playlist.entries:
            log.info(
                "Auto-play playlist reloaded: %d -> %d entries",
                len(self.queue.autoplay_playlist),
                len(entries),
            )
            self.queue.autoplay_playlist.set_entries(entries)
        self._signal()
        return len(entries)

    def _maybe_reload_playlist(self) -> None:
        now = time.monotonic()
        if now - self._last_reload_check < self.reload_interval:
            return
        self._last_reload_check = now
        if self._mtime() != self._playlist_mtime:
            self.reload_playlist()

    def playlist_entries(self) -> List[str]:
        return self.queue.autoplay_playlist.entries

    async def playlist_add(self, entry: str) -> tuple[str, int]:
        """Validate an online entry, append it to the playlist file, and reload."""
        entry = " ".join((entry or "").split())
        if not entry:
            raise PlayerError("Please provide a link or search.")
        if entry.startswith("#"):
            raise PlayerError("Entries cannot start with '#'.")
        try:
            resolved = await self._web_resolver(entry)
        except AudioResolveError as exc:
            raise PlayerError(str(exc)) from exc
        if getattr(resolved, "is_live", False):
            raise PlayerError("That looks like a live stream. Live streams never end, so they can't be added to the 24/7 playlist.")
        if entry in self.playlist_entries():
            raise PlayerError("That entry is already in the playlist.")
        try:
            cleaned = append_playlist_entry(self.config.autoplay_playlist_file, entry)
        except OSError as exc:
            raise PlayerError(f"Could not write the playlist file: {exc}") from exc
        count = self.reload_playlist()
        return (resolved.title or cleaned), count

    def playlist_remove(self, target: str) -> tuple[str, int, int]:
        """Remove one playlist entry by number or substring and reload immediately."""
        try:
            removed, number, remaining = remove_playlist_entry(self.config.autoplay_playlist_file, target)
        except PlaylistRemoveError as exc:
            raise PlayerError(str(exc)) from exc
        except OSError as exc:
            raise PlayerError(f"Could not update the playlist file: {exc}") from exc
        self.reload_playlist()
        log.info("Removed playlist entry #%d: %s (%d remaining)", number, removed, remaining)
        return removed, number, remaining

    # ------------------------------------------------------------------ waiting
    def _signal(self) -> None:
        if self._wake is not None:
            self._wake.set()

    def wake(self) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._signal()
        else:
            loop.call_soon_threadsafe(self._signal)

    async def _wait(self, timeout: float) -> None:
        assert self._wake is not None
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        self._wake.clear()

    # ------------------------------------------------------------------ controls
    async def enqueue(self, query: str, *, requested_by: Optional[str] = None) -> tuple[Track, int]:
        """Queue an online link or search. Raises PlayerError on bad input."""
        query = (query or "").strip()
        if not query:
            raise PlayerError("Please provide a link or a search.")
        try:
            track = await audio.resolve_track(
                query,
                requested_by=requested_by,
                ydl_factory=getattr(self, "_ydl_factory", None),
            )
        except AudioResolveError as exc:
            raise PlayerError(str(exc)) from exc
        position = self.queue.enqueue(track)
        self._signal()
        return track, position

    def skip(self) -> Optional[Track]:
        vc = self.voice
        if self.current is None or vc is None or not self._is_active(vc):
            return None
        skipped = self.current
        self.paused = False
        self._skipped = True
        vc.stop()
        self._signal()
        return skipped

    def stop_playback(self) -> tuple[Optional[Track], int]:
        """Stop playback and stay in the voice channel.

        Clears the user request queue and turns auto-play off so nothing starts
        again until someone uses /play or /autoplay. Returns the track that was
        stopped (if any) and how many queued requests were cleared.
        """
        cleared = self.queue.clear()
        self.queue.autoplay = False
        stopped: Optional[Track] = None
        vc = self.voice
        if self.current is not None and vc is not None and self._is_active(vc):
            stopped = self.current
            self.paused = False
            self._skipped = True  # an intentional stop is not a playback failure
            try:
                vc.stop()
            except Exception as exc:
                log.debug("Ignoring error while stopping playback: %s", exc)
        elif self.paused:
            self.paused = False
        self._signal()
        return stopped, cleared

    def pause(self) -> bool:
        vc = self.voice
        if vc is None or self.current is None or self.paused:
            return False
        try:
            if not vc.is_playing():
                return False
            vc.pause()
        except Exception:
            return False
        self.paused = True
        self.state = "paused"
        return True

    def resume(self) -> bool:
        vc = self.voice
        if vc is None or not self.paused:
            return False
        try:
            vc.resume()
        except Exception:
            return False
        self.paused = False
        self.state = "playing"
        self._signal()
        return True

    def toggle_autoplay(self, enabled: Optional[bool] = None) -> bool:
        self.queue.autoplay = (not self.queue.autoplay) if enabled is None else bool(enabled)
        self._signal()
        return self.queue.autoplay

    def now_playing(self) -> Optional[Track]:
        return self.current

    def queue_snapshot(self) -> List[Track]:
        return self.queue.snapshot()

    def status(self) -> Dict[str, Any]:
        return {
            "state": self.state,
            "connected": bool(self.voice is not None and _safe_connected(self.voice)),
            "autoplay": self.queue.autoplay,
            "paused": self.paused,
            "queued": len(self.queue),
            "playlist_entries": len(self.queue.autoplay_playlist),
            "tracks_played": self.tracks_played,
            "tracks_failed": self.tracks_failed,
        }


def _safe_connected(vc: Any) -> bool:
    try:
        return bool(vc.is_connected())
    except Exception:
        return False

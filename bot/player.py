"""24/7 music player: auto-join, reconnect with backoff, continuous playback."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from . import audio
from .audio import AudioResolveError
from .config import Config
from .models import Track
from .playlist import MusicQueue, find_local_track, scan_music_dir

log = logging.getLogger(__name__)

ConnectFn = Callable[[], Awaitable[Any]]
SourceBuilder = Callable[..., Any]
WebResolver = Callable[[str], Awaitable[Any]]
NotifyFn = Callable[[str], Awaitable[None]]


class PlayerError(Exception):
    """User-facing player error (bad request, nothing to control, etc.)."""


class MusicPlayer:
    """Keeps the bot in the configured voice channel and plays music non-stop.

    Order of playback: user-queued tracks first, then local auto-play tracks
    from MUSIC_DIR. If neither has anything, the loop idles on an event with a
    timeout instead of busy-looping.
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
        idle_timeout: float = 10.0,
        backoff_initial: float = 2.0,
        backoff_max: float = 60.0,
        failure_delay: float = 1.0,
        max_consecutive_failures: int = 5,
        rescan_interval: float = 60.0,
    ) -> None:
        self.config = config
        self.queue = queue
        self._connect = connect
        self._source_builder = source_builder or audio.build_ffmpeg_source
        self._web_resolver = web_resolver or audio.resolve_web
        self._notify = notify

        self.idle_timeout = idle_timeout
        self.backoff_initial = backoff_initial
        self.backoff_max = backoff_max
        self.failure_delay = failure_delay
        self.max_consecutive_failures = max_consecutive_failures
        self.rescan_interval = rescan_interval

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
        self._last_scan = 0.0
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
                return
            self.tracks_played += 1

        self._maybe_rescan()
        track = self.queue.next_track()
        if track is None:
            self.state = "idle"
            await self._wait(self.idle_timeout)
            return

        ok = await self._play_track(track)
        if ok:
            self._consecutive_failures = 0
            return

        self._consecutive_failures += 1
        self.tracks_failed += 1
        if self._consecutive_failures >= self.max_consecutive_failures:
            delay = min(self.failure_delay * self._consecutive_failures, self.backoff_max)
            log.warning("%d tracks failed in a row; waiting %.1fs", self._consecutive_failures, delay)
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
            # Disconnected: discord.py tries to reconnect internally for a while.
            # Give it a moment before forcing a fresh connection.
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
            if track.source_type == "local":
                source = self._source_builder(track.source, "local", ffmpeg_path=self.config.ffmpeg_path)
            else:
                resolved = await self._web_resolver(track.webpage_url or track.source)
                if resolved.title and (not track.title or track.title == track.source):
                    track.title = resolved.title
                if resolved.duration and not track.duration:
                    track.duration = resolved.duration
                source = self._source_builder(
                    resolved.stream_url,
                    "web",
                    ffmpeg_path=self.config.ffmpeg_path,
                    http_headers=resolved.http_headers,
                )
            self.voice.play(source, after=self._make_after(track))
        except asyncio.CancelledError:
            raise
        except (AudioResolveError, FileNotFoundError) as exc:
            await self._record_failure(track, str(exc))
            return False
        except Exception as exc:
            await self._record_failure(track, f"{type(exc).__name__}: {exc}")
            return False

        self.current = track
        self._interrupted = False
        self.state = "playing"
        log.info("Now playing: %s [%s]", track.title, "auto-play" if track.is_autoplay else "requested")
        return True

    def _make_after(self, track: Track) -> Callable[[Optional[Exception]], None]:
        def _after(error: Optional[Exception]) -> None:
            if error is not None:
                log.warning("Playback error for %r: %s", track.title, error)
            loop = self._loop
            if loop is not None and not loop.is_closed():
                loop.call_soon_threadsafe(self._signal)

        return _after

    async def _record_failure(self, track: Track, reason: str) -> None:
        log.warning("Skipping %r: %s", track.title, reason)
        self._recent_failures.append(f"{track.title}: {reason}")
        del self._recent_failures[:-10]
        if self._notify is not None:
            try:
                await self._notify(f"⚠️ Skipped **{track.title}**: {reason}")
            except Exception:
                log.debug("Notifier failed", exc_info=True)

    def _maybe_rescan(self) -> None:
        now = time.monotonic()
        if now - self._last_scan < self.rescan_interval:
            return
        self._last_scan = now
        found = scan_music_dir(self.config.music_dir)
        current = {t.source for t in self.queue.local.tracks}
        if {t.source for t in found} != current:
            log.info("Local music library changed: %d -> %d tracks", len(current), len(found))
            self.queue.local.set_tracks(found)

    # ------------------------------------------------------------------ waiting
    def _signal(self) -> None:
        if self._wake is not None:
            self._wake.set()

    def wake(self) -> None:
        """Wake the loop from another thread or coroutine."""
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
        """Queue a local file name, web link, or search. Raises on bad input."""
        query = (query or "").strip()
        if not query:
            raise PlayerError("Please provide a song name, local file name, or link.")

        local = find_local_track(self.config.music_dir, query)
        if local is not None:
            local.requested_by = requested_by
            track = local
        else:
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
        """Stop the current track; the loop advances to the next one."""
        vc = self.voice
        if self.current is None or vc is None or not self._is_active(vc):
            return None
        skipped = self.current
        self.paused = False
        vc.stop()
        self._signal()
        return skipped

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
            "local_tracks": len(self.queue.local),
            "tracks_played": self.tracks_played,
            "tracks_failed": self.tracks_failed,
        }


def _safe_connected(vc: Any) -> bool:
    try:
        return bool(vc.is_connected())
    except Exception:
        return False

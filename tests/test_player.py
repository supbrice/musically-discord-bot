import asyncio
import os
import time
from pathlib import Path

import pytest

from bot import player as player_mod
from bot.audio import AudioResolveError, ResolvedAudio
from bot.config import Config
from bot.models import Track
from bot.player import MusicPlayer, PlayerError
from bot.playlist import MusicQueue, OnlinePlaylist, load_playlist_file


class FakeVoice:
    def __init__(self):
        self.connected = True
        self._playing = False
        self._paused = False
        self.after = None
        self.played = []
        self.disconnected = False

    def is_connected(self):
        return self.connected

    def is_playing(self):
        return self._playing and not self._paused

    def is_paused(self):
        return self._playing and self._paused

    def play(self, source, *, after=None):
        if self._playing:
            raise RuntimeError("Already playing audio.")
        self._playing = True
        self._paused = False
        self.after = after
        self.played.append(source)

    def finish(self, error=None):
        self._playing = False
        self._paused = False
        cb, self.after = self.after, None
        if cb:
            cb(error)

    def stop(self):
        if self._playing:
            self.finish(None)

    def pause(self):
        self._paused = True

    def resume(self):
        self._paused = False

    async def disconnect(self, force=False):
        self.connected = False
        self.disconnected = True
        self.stop()


class Connector:
    def __init__(self, fail_times=0):
        self.fail_times = fail_times
        self.calls = 0
        self.clients = []

    async def __call__(self):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise ConnectionError("simulated connect failure")
        vc = FakeVoice()
        self.clients.append(vc)
        return vc


async def fake_resolver(query):
    if "bad" in query:
        raise AudioResolveError("Could not load audio: Video unavailable")
    if "live" in query:
        return ResolvedAudio(stream_url=f"stream:{query}", title=query, is_live=True)
    return ResolvedAudio(stream_url=f"stream:{query}", title=f"T:{query}", duration=200.0, webpage_url=query)


def fake_builder(source, source_type, **kwargs):
    return (source, source_type, kwargs)


def user(name):
    return Track(title=name, source=f"https://example.com/{name}", requested_by="bryz", webpage_url=f"https://example.com/{name}")


def make_player(tmp_path, entries=(), connector=None, **kw):
    pf = Path(tmp_path) / "playlist.txt"
    if not pf.exists():
        pf.write_text("".join(f"{e}\n" for e in entries), encoding="utf-8")
    cfg = Config(token="x", music_voice_channel_id=1, autoplay_playlist_file=pf)
    q = MusicQueue(OnlinePlaylist(load_playlist_file(pf), shuffle=False))
    connector = connector or Connector()
    params = dict(idle_timeout=0.05, backoff_initial=0.01, backoff_max=0.04, failure_delay=0.01,
                  failure_backoff=0.05, reload_interval=1e9)
    params.update(kw)
    p = MusicPlayer(cfg, q, connect=connector, source_builder=fake_builder, web_resolver=fake_resolver, **params)
    return p, q, connector, pf


async def wait_for(pred, timeout=2.0):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if pred():
            return True
        await asyncio.sleep(0.005)
    return False


def played_sources(vc):
    return [s[0] for s in vc.played]


async def finish_normally(p, vc):
    """Simulate a track that played for a normal amount of time, then ended."""
    n = len(vc.played)
    p._started_at = time.monotonic() - 120
    vc.finish()
    assert await wait_for(lambda: len(vc.played) > n or p.state == "idle")


def test_autoplay_resolves_online_entries_and_loops(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a", "https://sc/b"])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        for _ in range(3):
            await finish_normally(p, vc)
        await p.stop()
        assert played_sources(vc)[:4] == ["stream:https://sc/a", "stream:https://sc/b", "stream:https://sc/a", "stream:https://sc/b"]
        assert p.tracks_failed == 0
        assert vc.disconnected
        assert p.state == "stopped"
    asyncio.run(scenario())


def test_user_track_plays_before_autoplay_after_current(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a", "https://sc/b"])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        q.enqueue(user("song"))
        p.wake()
        await asyncio.sleep(0.05)
        assert len(vc.played) == 1
        await finish_normally(p, vc)
        assert played_sources(vc)[1] == "stream:https://example.com/song"
        assert p.now_playing().requested_by == "bryz"
        await finish_normally(p, vc)
        assert played_sources(vc)[2] == "stream:https://sc/b"
        await p.stop()
    asyncio.run(scenario())


def test_failed_resolve_is_skipped(tmp_path):
    async def scenario():
        notes = []

        async def notify(msg):
            notes.append(msg)

        p, q, c, pf = make_player(tmp_path, ["https://sc/a"], notify=notify)
        q.enqueue(user("bad"))
        q.enqueue(user("good"))
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        assert played_sources(c.clients[0])[0] == "stream:https://example.com/good"
        assert p.tracks_failed == 1
        assert notes and "bad" in notes[0]
        await p.stop()
    asyncio.run(scenario())


def test_stream_failing_right_after_start_counts_as_failure(tmp_path):
    async def scenario():
        notes = []

        async def notify(msg):
            notes.append(msg)

        p, q, c, pf = make_player(tmp_path, ["https://sc/a"])
        p._notify = notify
        q.enqueue(user("forbidden"))
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        # ends immediately each time, like FFmpeg HTTP 403: retried 3 times, then skipped
        for attempt in range(4):
            assert await wait_for(lambda: len(vc.played) == attempt + 1)
            assert played_sources(vc)[attempt] == "stream:https://example.com/forbidden"
            vc.finish()
            await asyncio.sleep(0.05)
        assert await wait_for(lambda: p.tracks_failed == 1)
        assert await wait_for(lambda: len(vc.played) == 5)
        assert played_sources(vc)[4] == "stream:https://sc/a"
        assert notes and "forbidden" in notes[0].lower() and "skipped" in notes[0]
        await p.stop()
    asyncio.run(scenario())


def test_all_entries_failing_backs_off_without_busy_loop(tmp_path):
    async def scenario():
        waits = []
        p, q, c, pf = make_player(tmp_path, ["bad1", "bad2", "bad3"])
        original = p._wait

        async def spy(timeout):
            if p.state == "backoff":
                waits.append(timeout)
            await original(0.005)

        p._wait = spy
        p.start()
        await asyncio.sleep(0.3)
        await p.stop()
        assert p.tracks_failed >= 3
        assert p.tracks_failed < 300
        assert waits and all(w == 0.05 for w in waits)
    asyncio.run(scenario())


def test_live_stream_entry_skipped(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/live-radio", "https://sc/a"])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        assert played_sources(c.clients[0])[0] == "stream:https://sc/a"
        assert p.tracks_failed == 1
        await p.stop()
    asyncio.run(scenario())


def test_idle_when_nothing_to_play_then_wakes_on_enqueue(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path)
        p.start()
        assert await wait_for(lambda: p.state == "idle")
        assert c.clients[0].played == []
        q.enqueue(user("later"))
        p.wake()
        assert await wait_for(lambda: p.now_playing() is not None)
        assert p.now_playing().title == "T:https://example.com/later"
        await p.stop()
    asyncio.run(scenario())


def test_connect_failure_retries_with_backoff(tmp_path):
    async def scenario():
        waits = []
        c = Connector(fail_times=3)
        p, q, _, pf = make_player(tmp_path, ["https://sc/a"], connector=c)
        original = p._wait

        async def spy(timeout):
            if p.state == "backoff" and timeout in (0.01, 0.02, 0.04):
                waits.append(timeout)
            await original(0)

        p._wait = spy
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        await p.stop()
        assert c.calls == 4
        assert p.connect_failures == 3
        assert waits == [0.01, 0.02, 0.04]
    asyncio.run(scenario())


def test_disconnect_reconnects_and_replays_interrupted_track(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a"])
        q.enqueue(user("song"))
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc1 = c.clients[0]
        assert p.now_playing().requested_by == "bryz"
        vc1.connected = False
        vc1.finish()
        p.wake()
        assert await wait_for(lambda: len(c.clients) == 2 and c.clients[1].played)
        assert vc1.disconnected
        assert played_sources(c.clients[1])[0] == "stream:https://example.com/song"
        assert p.tracks_failed == 0
        await p.stop()
    asyncio.run(scenario())


def test_pause_resume_skip_controls(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a", "https://sc/b"])
        assert p.pause() is False and p.resume() is False and p.skip() is None
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        assert p.pause() is True
        assert p.paused and vc.is_paused()
        assert p.pause() is False
        await asyncio.sleep(0.1)
        assert len(vc.played) == 1
        assert p.resume() is True
        assert not p.paused and vc.is_playing()
        skipped = p.skip()
        assert skipped.source == "https://sc/a"
        assert await wait_for(lambda: len(vc.played) == 2)
        assert p.now_playing().source == "https://sc/b"
        assert p.tracks_failed == 0  # skipping quickly is not a failure
        await p.stop()
    asyncio.run(scenario())


def test_skip_while_paused(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a", "https://sc/b"])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        p.pause()
        assert p.skip().source == "https://sc/a"
        assert await wait_for(lambda: p.now_playing() is not None and p.now_playing().source == "https://sc/b")
        assert not p.paused
        await p.stop()
    asyncio.run(scenario())


def test_toggle_autoplay_off_goes_idle_after_current(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a"])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        assert p.toggle_autoplay() is False
        await finish_normally(p, vc)
        assert await wait_for(lambda: p.state == "idle")
        assert len(vc.played) == 1
        assert p.toggle_autoplay(True) is True
        assert await wait_for(lambda: len(vc.played) == 2)
        await p.stop()
    asyncio.run(scenario())


def test_playlist_reload_on_file_change(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, reload_interval=0)
        p.start()
        assert await wait_for(lambda: p.state == "idle")
        pf.write_text("# new\nhttps://sc/new\n", encoding="utf-8")
        future = time.time() + 5
        os.utime(pf, (future, future))
        p.wake()
        assert await wait_for(lambda: p.now_playing() is not None)
        assert p.now_playing().source == "https://sc/new"
        await p.stop()
    asyncio.run(scenario())


def test_playlist_add_and_duplicates_and_failures(tmp_path, monkeypatch):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a"])
        title, count = await p.playlist_add("https://sc/b")
        assert title == "T:https://sc/b" and count == 2
        assert load_playlist_file(pf) == ["https://sc/a", "https://sc/b"]
        assert p.playlist_entries() == ["https://sc/a", "https://sc/b"]
        with pytest.raises(PlayerError, match="already"):
            await p.playlist_add("https://sc/b")
        with pytest.raises(PlayerError):
            await p.playlist_add("bad link")
        with pytest.raises(PlayerError, match="live"):
            await p.playlist_add("https://sc/live")
        with pytest.raises(PlayerError):
            await p.playlist_add("  ")
        assert load_playlist_file(pf) == ["https://sc/a", "https://sc/b"]
    asyncio.run(scenario())


def test_enqueue_validates_online_query(tmp_path, monkeypatch):
    async def fake_resolve_track(query, **kw):
        if "bad" in query:
            raise AudioResolveError("Could not load audio: nope")
        return Track(title="Found", source=query, requested_by=kw.get("requested_by"))

    monkeypatch.setattr(player_mod.audio, "resolve_track", fake_resolve_track)

    async def scenario():
        p, q, c, pf = make_player(tmp_path)
        track, pos = await p.enqueue("some song", requested_by="bryz")
        assert track.title == "Found" and pos == 1 and track.requested_by == "bryz"
        with pytest.raises(PlayerError):
            await p.enqueue("bad")
        with pytest.raises(PlayerError):
            await p.enqueue("   ")
        assert len(p.queue_snapshot()) == 1
    asyncio.run(scenario())


def test_stop_clears_queue_disables_autoplay_and_stops_playback(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a", "https://sc/b"])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        q.enqueue(user("u1"))
        q.enqueue(user("u2"))
        stopped, cleared = p.stop_playback()
        assert stopped is not None and stopped.source == "https://sc/a"
        assert cleared == 2
        assert len(q) == 0
        assert q.autoplay is False
        assert await wait_for(lambda: p.state == "idle")
        await asyncio.sleep(0.15)
        assert len(vc.played) == 1  # nothing restarts after /stop
        assert p.tracks_failed == 0
        assert vc.is_connected() and not vc.disconnected  # stays in the voice channel
        await p.stop()
    asyncio.run(scenario())


def test_play_after_stop_plays_requested_song(tmp_path, monkeypatch):
    async def fake_resolve_track(query, **kw):
        return Track(title="Requested", source=query, webpage_url=query, requested_by=kw.get("requested_by"))

    monkeypatch.setattr(player_mod.audio, "resolve_track", fake_resolve_track)

    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a"])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        p.stop_playback()
        assert await wait_for(lambda: p.state == "idle")
        track, pos = await p.enqueue("https://example.com/new", requested_by="bryz")
        assert await wait_for(lambda: len(vc.played) == 2)
        assert played_sources(vc)[1] == "stream:https://example.com/new"
        assert p.now_playing().requested_by == "bryz"
        assert q.autoplay is False
        # after the requested song ends, autoplay stays off -> idle again
        await finish_normally(p, vc)
        assert await wait_for(lambda: p.state == "idle")
        await asyncio.sleep(0.1)
        assert len(vc.played) == 2
        await p.stop()
    asyncio.run(scenario())


def test_stop_while_paused_and_when_idle(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a"])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        p.pause()
        stopped, _ = p.stop_playback()
        assert stopped is not None and not p.paused
        assert await wait_for(lambda: p.state == "idle")
        assert p.stop_playback() == (None, 0)  # idle: nothing to stop
        await p.stop()
    asyncio.run(scenario())


def test_now_playing_announced_for_each_new_track(tmp_path):
    async def scenario():
        seen = []

        async def announce(track):
            seen.append((track.title, track.is_autoplay))

        p, q, c, pf = make_player(tmp_path, ["https://sc/a", "https://sc/b"], announce=announce)
        q.enqueue(user("song"))
        p.start()
        assert await wait_for(lambda: len(seen) == 1)
        vc = c.clients[0]
        await finish_normally(p, vc)
        assert await wait_for(lambda: len(seen) == 2)
        await p.stop()
        assert seen[0] == ("T:https://example.com/song", False)
        assert seen[1][1] is True
    asyncio.run(scenario())


def test_announce_failure_does_not_interrupt_playback(tmp_path):
    async def scenario():
        calls = []

        async def announce(track):
            calls.append(track.title)
            raise RuntimeError("Forbidden: missing Send Messages")

        p, q, c, pf = make_player(tmp_path, ["https://sc/a", "https://sc/b"], announce=announce)
        p.start()
        assert await wait_for(lambda: len(calls) == 1)
        vc = c.clients[0]
        assert vc.is_playing()
        assert p.now_playing() is not None
        await finish_normally(p, vc)
        assert await wait_for(lambda: len(calls) == 2)
        assert len(vc.played) == 2
        assert p.tracks_failed == 0
        await p.stop()
    asyncio.run(scenario())


def _sources_played(vc):
    return played_sources(vc)


def test_previous_goes_back_one_track(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a", "https://sc/b", "https://sc/c"])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        assert p.previous() is None  # first track: nothing before it
        await finish_normally(p, vc)
        assert played_sources(vc)[1] == "stream:https://sc/b"
        prev = p.previous()
        assert prev is not None and prev.source == "https://sc/a"
        assert await wait_for(lambda: len(vc.played) == 3)
        assert played_sources(vc)[2] == "stream:https://sc/a"
        assert p.tracks_failed == 0
        await p.stop()
    asyncio.run(scenario())


def test_previous_steps_back_repeatedly_without_looping(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a", "https://sc/b", "https://sc/c", "https://sc/d"])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        await finish_normally(p, vc)
        await finish_normally(p, vc)
        assert played_sources(vc)[:3] == ["stream:https://sc/a", "stream:https://sc/b", "stream:https://sc/c"]
        assert p.previous().source == "https://sc/b"
        assert await wait_for(lambda: len(vc.played) == 4)
        assert p.previous().source == "https://sc/a"
        assert await wait_for(lambda: len(vc.played) == 5)
        assert p.previous() is None
        assert played_sources(vc)[3:] == ["stream:https://sc/b", "stream:https://sc/a"]
        # after going back, normal advance continues forward through history order? next new track is fine
        await p.stop()
    asyncio.run(scenario())


def test_previous_empty_history(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path)
        assert p.previous() is None
        p.start()
        assert await wait_for(lambda: p.state == "idle")
        assert p.previous() is None
        await p.stop()
    asyncio.run(scenario())


def test_previous_works_when_autoplay_off_after_stop(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a", "https://sc/b"])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        await finish_normally(p, vc)
        assert played_sources(vc)[1] == "stream:https://sc/b"
        p.stop_playback()
        assert q.autoplay is False
        assert await wait_for(lambda: p.state == "idle")
        prev = p.previous()
        assert prev is not None and prev.source == "https://sc/a"
        assert await wait_for(lambda: len(vc.played) == 3)
        assert played_sources(vc)[2] == "stream:https://sc/a"
        assert q.autoplay is False
        await p.stop()
    asyncio.run(scenario())


def test_next_behaves_like_skip(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a", "https://sc/b"])
        assert p.skip() is None
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        assert p.skip().source == "https://sc/a"
        assert await wait_for(lambda: len(vc.played) == 2)
        assert p.now_playing().source == "https://sc/b"
        await p.stop()
    asyncio.run(scenario())


def test_history_is_bounded(tmp_path):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a"])
        p.history_limit = 3
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        for _ in range(4):
            await finish_normally(p, vc)
        assert len(p.history_snapshot()) <= 3
        await p.stop()
    asyncio.run(scenario())


def test_intermittent_stream_failure_recovers_on_retry(tmp_path):
    async def scenario():
        notes = []

        async def notify(msg):
            notes.append(msg)

        p, q, c, pf = make_player(tmp_path, ["https://sc/a"], notify=notify)
        q.enqueue(user("flaky"))
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        assert played_sources(vc)[0] == "stream:https://example.com/flaky"
        vc.finish()  # first attempt dies immediately (403)
        assert await wait_for(lambda: len(vc.played) == 2)
        assert played_sources(vc)[1] == "stream:https://example.com/flaky"  # retried same song
        assert p.now_playing().source == "https://example.com/flaky"
        await finish_normally(p, vc)  # retry plays normally to the end
        assert await wait_for(lambda: len(vc.played) == 3)
        assert played_sources(vc)[2] == "stream:https://sc/a"
        assert p.tracks_failed == 0
        assert notes == []
        # history should not contain duplicates from the retry
        assert [t.source for t in p.history_snapshot()] == ["https://example.com/flaky", "https://sc/a"]
        await p.stop()
    asyncio.run(scenario())

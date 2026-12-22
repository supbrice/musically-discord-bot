import asyncio
from pathlib import Path

import pytest

from bot import player as player_mod
from bot.audio import AudioResolveError, ResolvedAudio
from bot.config import Config
from bot.models import Track
from bot.player import MusicPlayer, PlayerError
from bot.playlist import LocalPlaylist, MusicQueue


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
        """Simulate the track ending (called from the 'player thread')."""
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
    return ResolvedAudio(stream_url=f"stream:{query}", title=query)


def fake_builder(source, source_type, **kwargs):
    if "missing" in source:
        raise FileNotFoundError(source)
    return (source, source_type, kwargs)


def local(name):
    return Track(title=name, source=f"/music/{name}.mp3", source_type="local")


def web(name):
    return Track(title=name, source=f"https://example.com/{name}", source_type="web", requested_by="bryz", webpage_url=f"https://example.com/{name}")


def make_player(tmp_path, locals_=(), connector=None, **kw):
    cfg = Config(token="x", music_voice_channel_id=1, music_dir=Path(tmp_path))
    q = MusicQueue(LocalPlaylist(locals_, shuffle=False))
    connector = connector or Connector()
    p = MusicPlayer(
        cfg, q, connect=connector, source_builder=fake_builder, web_resolver=fake_resolver,
        idle_timeout=0.05, backoff_initial=0.01, backoff_max=0.04, failure_delay=0.01, rescan_interval=1e9, **kw
    )
    return p, q, connector


async def wait_for(pred, timeout=2.0):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if pred():
            return True
        await asyncio.sleep(0.005)
    return False


def played_sources(vc):
    return [s[0] for s in vc.played]


def test_autoplay_loops_local_tracks(tmp_path):
    async def scenario():
        p, q, c = make_player(tmp_path, [local("a"), local("b")])
        p.start()
        vc_ready = await wait_for(lambda: c.clients and c.clients[0].played)
        assert vc_ready
        vc = c.clients[0]
        for _ in range(3):
            n = len(vc.played)
            vc.finish()
            assert await wait_for(lambda: len(vc.played) > n)
        await p.stop()
        assert played_sources(vc)[:4] == ["/music/a.mp3", "/music/b.mp3", "/music/a.mp3", "/music/b.mp3"]
        assert vc.disconnected
        assert p.state == "stopped"
    asyncio.run(scenario())


def test_user_track_plays_before_autoplay_after_current(tmp_path):
    async def scenario():
        p, q, c = make_player(tmp_path, [local("a"), local("b")])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        assert p.now_playing().title == "a"
        q.enqueue(web("song"))
        p.wake()
        await asyncio.sleep(0.05)
        assert len(vc.played) == 1  # does not interrupt current auto-play track
        vc.finish()
        assert await wait_for(lambda: len(vc.played) == 2)
        assert played_sources(vc)[1] == "stream:https://example.com/song"
        assert p.now_playing().requested_by == "bryz"
        vc.finish()
        assert await wait_for(lambda: len(vc.played) == 3)
        assert played_sources(vc)[2] == "/music/b.mp3"
        await p.stop()
    asyncio.run(scenario())


def test_failed_web_track_is_skipped(tmp_path):
    async def scenario():
        notes = []

        async def notify(msg):
            notes.append(msg)

        p, q, c = make_player(tmp_path, [local("a")], notify=notify)
        q.enqueue(web("bad"))
        q.enqueue(web("good"))
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        assert played_sources(vc)[0] == "stream:https://example.com/good"
        assert p.tracks_failed == 1
        assert notes and "bad" in notes[0]
        await p.stop()
    asyncio.run(scenario())


def test_missing_local_file_skipped_and_failures_do_not_crash(tmp_path):
    async def scenario():
        p, q, c = make_player(tmp_path, [local("missing"), local("ok")])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        assert played_sources(c.clients[0])[0] == "/music/ok.mp3"
        await p.stop()
    asyncio.run(scenario())


def test_all_tracks_failing_backs_off_without_busy_loop(tmp_path):
    async def scenario():
        p, q, c = make_player(tmp_path, [local("missing")])
        p.start()
        await asyncio.sleep(0.3)
        await p.stop()
        assert p.tracks_failed > 0
        assert p.tracks_failed < 200, p.tracks_failed
    asyncio.run(scenario())


def test_idle_when_nothing_to_play_then_wakes_on_enqueue(tmp_path):
    async def scenario():
        p, q, c = make_player(tmp_path)
        p.start()
        assert await wait_for(lambda: p.state == "idle")
        assert c.clients[0].played == []
        q.enqueue(web("later"))
        p.wake()
        assert await wait_for(lambda: p.now_playing() is not None)
        assert p.now_playing().title == "later"
        await p.stop()
    asyncio.run(scenario())


def test_connect_failure_retries_with_backoff(tmp_path):
    async def scenario():
        waits = []
        c = Connector(fail_times=3)
        p, q, _ = make_player(tmp_path, [local("a")], connector=c)
        original = p._wait

        async def spy(timeout):
            if p.state == "backoff":
                waits.append(timeout)
            await original(0)  # don't really sleep in tests

        p._wait = spy
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        await p.stop()
        assert c.calls == 4
        assert p.connect_failures == 3
        assert waits == [0.01, 0.02, 0.04]
    asyncio.run(scenario())


def test_disconnect_reconnects_and_replays_interrupted_user_track(tmp_path):
    async def scenario():
        p, q, c = make_player(tmp_path, [local("a")])
        q.enqueue(web("song"))
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc1 = c.clients[0]
        assert p.now_playing().title == "song"
        vc1.connected = False  # dropped connection
        vc1.finish()
        p.wake()
        assert await wait_for(lambda: len(c.clients) == 2 and c.clients[1].played)
        assert vc1.disconnected
        assert played_sources(c.clients[1])[0] == "stream:https://example.com/song"
        await p.stop()
    asyncio.run(scenario())


def test_pause_resume_skip_controls(tmp_path):
    async def scenario():
        p, q, c = make_player(tmp_path, [local("a"), local("b")])
        assert p.pause() is False and p.resume() is False and p.skip() is None
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        assert p.pause() is True
        assert p.paused and vc.is_paused()
        assert p.pause() is False
        await asyncio.sleep(0.1)
        assert len(vc.played) == 1  # paused: loop does not start another track
        assert p.resume() is True
        assert not p.paused and vc.is_playing()
        skipped = p.skip()
        assert skipped.title == "a"
        assert await wait_for(lambda: len(vc.played) == 2)
        assert p.now_playing().title == "b"
        await p.stop()
    asyncio.run(scenario())


def test_skip_while_paused(tmp_path):
    async def scenario():
        p, q, c = make_player(tmp_path, [local("a"), local("b")])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        p.pause()
        assert p.skip().title == "a"
        assert await wait_for(lambda: p.now_playing() is not None and p.now_playing().title == "b")
        assert not p.paused
        await p.stop()
    asyncio.run(scenario())


def test_toggle_autoplay_off_goes_idle_after_current(tmp_path):
    async def scenario():
        p, q, c = make_player(tmp_path, [local("a")])
        p.start()
        assert await wait_for(lambda: c.clients and c.clients[0].played)
        vc = c.clients[0]
        assert p.toggle_autoplay() is False
        vc.finish()
        assert await wait_for(lambda: p.state == "idle")
        assert len(vc.played) == 1
        assert p.toggle_autoplay(True) is True
        assert await wait_for(lambda: len(vc.played) == 2)
        await p.stop()
    asyncio.run(scenario())


def test_enqueue_local_name_and_bad_link(tmp_path, monkeypatch):
    (Path(tmp_path) / "My Song.mp3").write_bytes(b"")

    async def fake_resolve_track(query, **kw):
        raise AudioResolveError("Could not load audio: nope")

    monkeypatch.setattr(player_mod.audio, "resolve_track", fake_resolve_track)

    async def scenario():
        p, q, c = make_player(tmp_path)
        track, pos = await p.enqueue("my song", requested_by="bryz")
        assert track.source_type == "local" and track.requested_by == "bryz" and pos == 1
        assert not track.is_autoplay
        with pytest.raises(PlayerError):
            await p.enqueue("https://example.com/bad")
        with pytest.raises(PlayerError):
            await p.enqueue("   ")
        assert [t.title for t in p.queue_snapshot()] == ["My Song"]
    asyncio.run(scenario())


def test_rescan_picks_up_new_files(tmp_path):
    async def scenario():
        p, q, c = make_player(tmp_path)
        p.rescan_interval = 0
        p.start()
        assert await wait_for(lambda: p.state == "idle")
        (Path(tmp_path) / "new.mp3").write_bytes(b"")
        p.wake()
        assert await wait_for(lambda: p.now_playing() is not None)
        assert p.now_playing().title == "new"
        await p.stop()
    asyncio.run(scenario())

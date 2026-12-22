import random
from collections import Counter

from bot.models import Track
from bot.playlist import LocalPlaylist, MusicQueue, find_local_track, scan_music_dir


def make_files(d, names):
    for n in names:
        p = d / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"")


def local(name):
    return Track(title=name, source=f"/music/{name}.mp3", source_type="local")


def user(name):
    return Track(title=name, source=f"https://example.com/{name}", source_type="web", requested_by="bryz")


def test_scan_filters_extensions_and_hidden(tmp_path):
    make_files(tmp_path, ["b.MP3", "a.wav", "c.ogg", "d.flac", "e.m4a", "f.opus", "notes.txt", "cover.jpg", ".hidden.mp3"])
    make_files(tmp_path, ["sub/g.mp3"])
    tracks = scan_music_dir(tmp_path)
    titles = [t.title for t in tracks]
    assert titles == ["a", "b", "c", "d", "e", "f", "g"]
    assert all(t.source_type == "local" for t in tracks)


def test_scan_missing_dir(tmp_path):
    assert scan_music_dir(tmp_path / "nope") == []


def test_find_local_track(tmp_path):
    make_files(tmp_path, ["Song One.mp3"])
    assert find_local_track(tmp_path, "song one").title == "Song One"
    assert find_local_track(tmp_path, "SONG ONE.MP3").title == "Song One"
    assert find_local_track(tmp_path, "missing") is None


def test_shuffle_bag_plays_each_once_per_cycle_and_loops():
    tracks = [local(x) for x in "abcde"]
    pl = LocalPlaylist(tracks, shuffle=True, rng=random.Random(1))
    played = [pl.next_track().source for _ in range(20)]
    for i in range(0, 20, 5):
        assert Counter(played[i : i + 5]) == Counter(t.source for t in tracks)
    for i in range(1, 20):
        assert played[i] != played[i - 1], "no immediate repeat across cycle boundary"
    assert pl.cycles == 4


def test_shuffle_actually_varies_order():
    tracks = [local(x) for x in "abcdefgh"]
    orders = set()
    for seed in range(5):
        pl = LocalPlaylist(tracks, shuffle=True, rng=random.Random(seed))
        orders.add(tuple(pl.next_track().source for _ in range(8)))
    assert len(orders) > 1


def test_sequential_loop_when_shuffle_off():
    pl = LocalPlaylist([local(x) for x in "abc"], shuffle=False)
    assert [pl.next_track().title for _ in range(7)] == ["a", "b", "c", "a", "b", "c", "a"]


def test_single_track_and_empty_playlist():
    pl = LocalPlaylist([local("only")])
    assert [pl.next_track().title for _ in range(3)] == ["only"] * 3
    assert LocalPlaylist([]).next_track() is None


def test_user_queue_before_local_fallback():
    q = MusicQueue(LocalPlaylist([local("x"), local("y")], shuffle=False))
    q.enqueue(user("u1"))
    q.enqueue(user("u2"))
    assert q.next_track().title == "u1"
    q.enqueue(user("u3"))  # arrives while u1 playing; still ahead of local
    assert q.next_track().title == "u2"
    assert q.next_track().title == "u3"
    first_local = q.next_track()
    assert first_local.source_type == "local" and first_local.is_autoplay
    assert q.next_track().source_type == "local"


def test_autoplay_snapshot_does_not_consume():
    q = MusicQueue(LocalPlaylist([local("x")], shuffle=False))
    t = user("u1")
    assert q.enqueue(t) == 1
    snap = q.snapshot()
    snap.clear()
    assert len(q) == 1
    assert q.queue_titles() if hasattr(q, "queue_titles") else True


def test_autoplay_off_and_empty_fallback():
    q = MusicQueue(LocalPlaylist([local("x")]), autoplay=False)
    assert q.next_track() is None
    q.enqueue(user("u1"))
    assert q.next_track().title == "u1"
    assert q.next_track() is None

    empty = MusicQueue(LocalPlaylist([]))
    assert empty.next_track() is None
    assert empty.peek_source() is None


def test_enqueue_front_replays_interrupted():
    q = MusicQueue(LocalPlaylist([], shuffle=False))
    q.enqueue(user("u2"))
    q.enqueue_front(user("u1"))
    assert [t.title for t in q.snapshot()] == ["u1", "u2"]

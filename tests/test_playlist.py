import random
from collections import Counter

import pytest

from bot.models import Track
from bot.playlist import (
    MusicQueue,
    OnlinePlaylist,
    append_playlist_entry,
    load_playlist_file,
    parse_playlist_text,
)


def user(name):
    return Track(title=name, source=f"https://example.com/{name}", source_type="web", requested_by="bryz")


def test_parse_ignores_blanks_and_comments():
    text = "# header\n\nhttps://soundcloud.com/a/b\n   \n  # indented comment\n  lofi piano  \nhttps://youtu.be/x\n"
    assert parse_playlist_text(text) == ["https://soundcloud.com/a/b", "lofi piano", "https://youtu.be/x"]


def test_load_file_and_missing(tmp_path):
    p = tmp_path / "playlist.txt"
    p.write_text("# c\nhttps://soundcloud.com/a/b\n", encoding="utf-8")
    assert load_playlist_file(p) == ["https://soundcloud.com/a/b"]
    assert load_playlist_file(tmp_path / "missing.txt") == []


def test_append_entry(tmp_path):
    p = tmp_path / "playlist.txt"
    p.write_text("# c\nhttps://a.example/1", encoding="utf-8")  # no trailing newline
    assert append_playlist_entry(p, "  new   song ") == "new song"
    assert load_playlist_file(p) == ["https://a.example/1", "new song"]
    with pytest.raises(ValueError):
        append_playlist_entry(p, "   ")
    with pytest.raises(ValueError):
        append_playlist_entry(p, "# nope")
    append_playlist_entry(tmp_path / "new.txt", "x")
    assert load_playlist_file(tmp_path / "new.txt") == ["x"]


def test_shuffle_bag_plays_each_once_per_cycle_and_loops():
    entries = [f"song-{x}" for x in "abcde"]
    pl = OnlinePlaylist(entries, shuffle=True, rng=random.Random(1))
    played = [pl.next_track().source for _ in range(20)]
    for i in range(0, 20, 5):
        assert Counter(played[i : i + 5]) == Counter(entries)
    for i in range(1, 20):
        assert played[i] != played[i - 1]
    assert pl.cycles == 4


def test_autoplay_tracks_are_web_and_marked_autoplay():
    t = OnlinePlaylist(["https://soundcloud.com/a/b"], shuffle=False).next_track()
    assert t.source_type == "web" and t.is_autoplay and t.webpage_url == "https://soundcloud.com/a/b"
    s = OnlinePlaylist(["ambient piano"], shuffle=False).next_track()
    assert s.webpage_url is None and s.source == "ambient piano"


def test_sequential_loop_when_shuffle_off():
    pl = OnlinePlaylist(list("abc"), shuffle=False)
    assert [pl.next_track().source for _ in range(7)] == ["a", "b", "c", "a", "b", "c", "a"]


def test_single_entry_and_empty_playlist():
    pl = OnlinePlaylist(["only"])
    assert [pl.next_track().source for _ in range(3)] == ["only"] * 3
    assert OnlinePlaylist([]).next_track() is None


def test_reload_drops_removed_entries():
    pl = OnlinePlaylist(["a", "b", "c"], shuffle=False)
    assert pl.next_track().source == "a"
    pl.set_entries(["a", "c"])
    assert [pl.next_track().source for _ in range(2)] == ["a", "c"]


def test_user_queue_before_autoplay_fallback():
    q = MusicQueue(OnlinePlaylist(["x", "y"], shuffle=False))
    q.enqueue(user("u1"))
    q.enqueue(user("u2"))
    assert q.next_track().title == "u1"
    q.enqueue(user("u3"))
    assert q.next_track().title == "u2"
    assert q.next_track().title == "u3"
    first_auto = q.next_track()
    assert first_auto.source == "x" and first_auto.is_autoplay
    assert q.next_track().source == "y"


def test_snapshot_does_not_consume():
    q = MusicQueue(OnlinePlaylist(["x"], shuffle=False))
    assert q.enqueue(user("u1")) == 1
    snap = q.snapshot()
    snap.clear()
    assert len(q) == 1


def test_autoplay_off_and_empty_fallback():
    q = MusicQueue(OnlinePlaylist(["x"]), autoplay=False)
    assert q.next_track() is None
    q.enqueue(user("u1"))
    assert q.next_track().title == "u1"
    assert q.next_track() is None

    empty = MusicQueue(OnlinePlaylist([]))
    assert empty.next_track() is None
    assert empty.peek_source() is None


def test_enqueue_front_replays_interrupted():
    q = MusicQueue(OnlinePlaylist([], shuffle=False))
    q.enqueue(user("u2"))
    q.enqueue_front(user("u1"))
    assert [t.title for t in q.snapshot()] == ["u1", "u2"]

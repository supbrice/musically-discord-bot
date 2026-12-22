import asyncio
import json

import pytest

from bot import lyrics
from bot.lyrics import LyricsError, chunk_lyrics, clean_title, fetch_lyrics, fetch_lyrics_sync


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Firm Foundation (He Won't) - Maverick City Music (Official Lyric Video)", "Firm Foundation (He Won't) - Maverick City Music"),
        ("For My Good - Maverick City Music | Chandler Moore | Todd Galberth (Official Music Video)", "For My Good - Maverick City Music"),
        ("Song [feat. Someone] | Artist", "Song"),
        ("Title (feat. Artist) [Official Video]", "Title"),
        ("Artist - Track (Lyrics) ft. Guest", "Artist - Track"),
        ("Plain Title", "Plain Title"),
        ("https://soundcloud.com/forss/flickermood", "https://soundcloud.com/forss/flickermood"),
    ],
)
def test_clean_title(raw, expected):
    assert clean_title(raw) == expected


def test_fetch_lyrics_uses_plain_lyrics_and_encodes_query():
    seen = []

    def fake(url):
        seen.append(url)
        return [{"instrumental": True, "plainLyrics": None}, {"plainLyrics": "Line 1\nLine 2"}]

    assert fetch_lyrics_sync("Firm Foundation & more", fake) == "Line 1\nLine 2"
    assert seen[0].startswith(lyrics.LRCLIB_SEARCH)
    assert "Firm%20Foundation%20%26%20more" in seen[0]


def test_fetch_lyrics_not_found():
    assert fetch_lyrics_sync("nothing", lambda url: []) is None
    assert fetch_lyrics_sync("nothing", lambda url: {"error": "x"}) is None
    assert fetch_lyrics_sync("nothing", lambda url: [{"plainLyrics": ""}]) is None


def test_fetch_lyrics_async_runs_in_thread_and_propagates_errors():
    def boom(url):
        raise LyricsError("lyrics service returned HTTP 503")

    with pytest.raises(LyricsError):
        asyncio.run(fetch_lyrics("x", boom))
    assert asyncio.run(fetch_lyrics("x", lambda url: [{"plainLyrics": "la"}])) == "la"


def test_http_errors_become_lyrics_error(monkeypatch):
    import urllib.error

    def fail(req, timeout):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(lyrics.urllib.request, "urlopen", fail)
    with pytest.raises(LyricsError):
        fetch_lyrics_sync("x")


def test_chunk_lyrics_respects_limit_and_preserves_text():
    text = "\n".join(f"line {i} " + "x" * 80 for i in range(120))
    chunks = chunk_lyrics(text)
    assert len(chunks) > 1
    assert all(len(c) <= 1900 for c in chunks)
    assert "\n".join(chunks) == text
    long_line = "y" * 5000
    assert all(len(c) <= 1900 for c in chunk_lyrics(long_line))
    assert "".join(chunk_lyrics(long_line)) == long_line

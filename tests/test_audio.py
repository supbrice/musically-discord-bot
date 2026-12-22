import asyncio

import pytest

from bot import audio
from bot.audio import AudioResolveError, ffmpeg_options, resolve_track, resolve_web


class FakeYDL:
    calls = []

    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error

    def factory(self, options):
        self.options = options
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, target, download=False):
        FakeYDL.calls.append((target, download))
        if self.error:
            raise self.error
        return self.result


@pytest.fixture(autouse=True)
def _reset_calls():
    FakeYDL.calls = []


def run(coro):
    return asyncio.run(coro)


def test_resolve_url_success():
    fake = FakeYDL({"url": "https://cdn.example/stream", "title": "Song", "duration": 125, "webpage_url": "https://example.com/watch?v=1"})
    track = run(resolve_track("https://example.com/watch?v=1", requested_by="bryz", ydl_factory=fake.factory))
    assert track.title == "Song"
    assert track.source_type == "web"
    assert track.source == "https://example.com/watch?v=1"
    assert track.duration == 125.0
    assert track.webpage_url == "https://example.com/watch?v=1"
    assert track.requested_by == "bryz"
    assert FakeYDL.calls == [("https://example.com/watch?v=1", False)]
    assert fake.options["noplaylist"] is True


def test_search_query_uses_ytsearch_and_first_entry():
    fake = FakeYDL({"entries": [None, {"url": "https://cdn/s", "title": "Found"}]})
    res = run(resolve_web("some song", ydl_factory=fake.factory))
    assert res.title == "Found"
    assert FakeYDL.calls[0][0] == "ytsearch1:some song"


def test_search_disabled_rejects_non_url():
    fake = FakeYDL({})
    with pytest.raises(AudioResolveError):
        run(resolve_web("some song", allow_search=False, ydl_factory=fake.factory))
    assert FakeYDL.calls == []


def test_resolver_failure_is_clean_error():
    fake = FakeYDL(error=RuntimeError("Video unavailable"))
    with pytest.raises(AudioResolveError, match="Video unavailable"):
        run(resolve_web("https://example.com/bad", ydl_factory=fake.factory))


@pytest.mark.parametrize("result", [None, {}, {"entries": []}, {"title": "no stream"}])
def test_resolver_empty_results(result):
    fake = FakeYDL(result)
    with pytest.raises(AudioResolveError):
        run(resolve_web("https://example.com/x", ydl_factory=fake.factory))


def test_real_ytdlp_factory_handles_bad_url_without_network():
    # Unsupported URL fails inside yt-dlp before any playback; should become AudioResolveError.
    with pytest.raises(AudioResolveError):
        run(resolve_web("https://unsupported.invalid/nothing", allow_search=False))


def test_ffmpeg_options_web():
    web = ffmpeg_options("web")
    assert web["before_options"] == audio.WEB_BEFORE_OPTIONS
    assert "-reconnect 1" in web["before_options"]
    assert "-reconnect_streamed 1" in web["before_options"]


def test_ffmpeg_web_headers_added():
    web = ffmpeg_options("web", http_headers={"User-Agent": "UA"})
    assert "-headers" in web["before_options"]
    assert "User-Agent: UA" in web["before_options"]


def test_resolved_live_flag():
    fake = FakeYDL({"url": "https://cdn/s", "title": "Radio", "live_status": "is_live"})
    res = run(resolve_web("https://example.com/live", ydl_factory=fake.factory))
    assert res.is_live is True
    fake2 = FakeYDL({"url": "https://cdn/s", "title": "Song", "live_status": "not_live"})
    assert run(resolve_web("https://example.com/song", ydl_factory=fake2.factory)).is_live is False


# ---------------------------------------------------------------- Spotify / Apple Music matching
import json

from bot import linkmatch
from bot.linkmatch import MetadataError, classify_link, resolve_external_query

SPOTIFY = "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"
APPLE = "https://music.apple.com/us/album/never-gonna-give-you-up/1559885420?i=1559885421"


def fake_fetch(mapping):
    def fetch(url):
        for key, value in mapping.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise MetadataError("unexpected url")
    return fetch


def test_classify_links():
    assert classify_link(SPOTIFY).provider == "spotify"
    assert classify_link("https://open.spotify.com/intl-de/track/4cOdK2wGLETKBW3PvgPWqT?si=x").track_id == "4cOdK2wGLETKBW3PvgPWqT"
    assert classify_link("spotify:track:4cOdK2wGLETKBW3PvgPWqT").kind == "track"
    assert classify_link("https://open.spotify.com/album/123").kind == "unsupported"
    a = classify_link(APPLE)
    assert a.provider == "apple" and a.track_id == "1559885421"
    assert classify_link("https://music.apple.com/us/song/x/1559885421").track_id == "1559885421"
    assert classify_link("https://music.apple.com/us/album/x/1559885420").kind == "unsupported"
    assert classify_link("https://www.youtube.com/watch?v=abc") is None
    assert classify_link("rick astley") is None


def test_spotify_oembed_plus_page_artist():
    fetch = fake_fetch({
        "oembed": json.dumps({"title": "Never Gonna Give You Up"}),
        "open.spotify.com/track": '<meta property="og:title" content="Never Gonna Give You Up"/><meta property="og:description" content="Rick Astley · Album · Song · 1987"/>',
    })
    assert resolve_external_query(SPOTIFY, fetch) == "Rick Astley - Never Gonna Give You Up"


def test_spotify_page_only_when_oembed_fails():
    fetch = fake_fetch({
        "oembed": MetadataError("HTTP 500"),
        "open.spotify.com/track": '<meta property="og:title" content="Song &amp; More"/><meta name="music:musician_description" content="Some Artist"/>',
    })
    assert resolve_external_query(SPOTIFY, fetch) == "Some Artist - Song & More"


def test_spotify_metadata_failure():
    fetch = fake_fetch({"oembed": MetadataError("x"), "open.spotify.com/track": MetadataError("x")})
    with pytest.raises(MetadataError):
        resolve_external_query(SPOTIFY, fetch)


def test_apple_itunes_lookup():
    fetch = fake_fetch({"itunes.apple.com/lookup?id=1559885421": json.dumps({"results": [{"trackName": "Never Gonna Give You Up", "artistName": "Rick Astley"}]})})
    assert resolve_external_query(APPLE, fetch) == "Rick Astley - Never Gonna Give You Up"


def test_apple_og_fallback():
    fetch = fake_fetch({
        "itunes.apple.com": json.dumps({"results": []}),
        "music.apple.com": '<meta property="og:title" content="Never Gonna Give You Up by Rick Astley on Apple Music"/>',
    })
    assert resolve_external_query(APPLE, fetch) == "Rick Astley - Never Gonna Give You Up"


def test_apple_metadata_failure():
    fetch = fake_fetch({"itunes.apple.com": MetadataError("x"), "music.apple.com": "<html></html>"})
    with pytest.raises(MetadataError):
        resolve_external_query(APPLE, fetch)


def test_unsupported_links_raise():
    with pytest.raises(MetadataError, match="track"):
        resolve_external_query("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M", fake_fetch({}))
    with pytest.raises(MetadataError, match="album"):
        resolve_external_query("https://music.apple.com/us/album/x/1559885420", fake_fetch({}))


class SearchYDL(FakeYDL):
    def __init__(self, by_prefix):
        super().__init__()
        self.by_prefix = by_prefix
        self.targets = []

    def extract_info(self, target, download=False):
        self.targets.append(target)
        for prefix, value in self.by_prefix.items():
            if target.startswith(prefix):
                if isinstance(value, Exception):
                    raise value
                return value
        raise RuntimeError("unexpected target " + target)


def test_spotify_link_matches_soundcloud_result():
    fetch = fake_fetch({"oembed": json.dumps({"title": "Never Gonna Give You Up"}), "open.spotify.com/track": '<meta name="music:musician_description" content="Rick Astley"/>'})
    ydl = SearchYDL({"scsearch": {"entries": [{"url": "https://cdn/sc", "title": "Rick Astley - Never Gonna Give You Up", "webpage_url": "https://soundcloud.com/x"}]}})
    res = run(resolve_web(SPOTIFY, ydl_factory=ydl.factory, metadata_fetch=fetch))
    assert res.stream_url == "https://cdn/sc"
    assert ydl.targets[0] == "scsearch5:Rick Astley - Never Gonna Give You Up"


def test_spotify_link_falls_back_to_youtube_when_soundcloud_fails_or_live():
    fetch = fake_fetch({"oembed": json.dumps({"title": "Song"}), "open.spotify.com/track": '<meta name="music:musician_description" content="Artist"/>'})
    ydl = SearchYDL({
        "scsearch": {"entries": [{"url": "https://cdn/live", "title": "radio", "is_live": True}]},
        "ytsearch": {"entries": [{"url": "https://cdn/yt", "title": "Artist - Song"}]},
    })
    res = run(resolve_web(SPOTIFY, ydl_factory=ydl.factory, metadata_fetch=fetch))
    assert res.stream_url == "https://cdn/yt"
    assert res.is_live is False

    ydl2 = SearchYDL({"scsearch": RuntimeError("DRM protected"), "ytsearch": {"entries": [{"url": "https://cdn/yt2", "title": "x"}]}})
    assert run(resolve_web(APPLE, ydl_factory=ydl2.factory, metadata_fetch=fake_fetch({"itunes.apple.com": json.dumps({"results": [{"trackName": "Song", "artistName": "Artist"}]})}))).stream_url == "https://cdn/yt2"


def test_external_link_metadata_failure_is_clean():
    fetch = fake_fetch({"oembed": MetadataError("down"), "open.spotify.com/track": MetadataError("down")})
    with pytest.raises(AudioResolveError, match="Spotify"):
        run(resolve_web(SPOTIFY, ydl_factory=SearchYDL({}).factory, metadata_fetch=fetch))


def test_external_link_no_match_is_clean():
    fetch = fake_fetch({"itunes.apple.com": json.dumps({"results": [{"trackName": "S", "artistName": "A"}]})})
    ydl = SearchYDL({"scsearch": {"entries": []}, "ytsearch": {"entries": []}})
    with pytest.raises(AudioResolveError):
        run(resolve_web(APPLE, ydl_factory=ydl.factory, metadata_fetch=fetch))

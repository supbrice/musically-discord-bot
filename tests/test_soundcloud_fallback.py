import asyncio
import json

import pytest

from bot import audio
from bot.audio import AudioResolveError, clean_search_title, is_youtube_url, pick_search_entry, resolve_web

YT = "https://www.youtube.com/watch?v=uOP4s8fOEm0"
BOT_CHECK = RuntimeError("ERROR: [youtube] uOP4s8fOEm0: Sign in to confirm you\u2019re not a bot.")


def run(coro):
    return asyncio.run(coro)


class RoutingYDL:
    """Fake yt-dlp whose result depends on the target prefix."""

    def __init__(self, routes):
        self.routes = routes
        self.targets = []

    def factory(self, options):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, target, download=False):
        self.targets.append(target)
        for key, value in self.routes.items():
            if target == key or target.startswith(key):
                if isinstance(value, Exception):
                    raise value
                return value
        raise RuntimeError("unexpected target " + target)


def oembed_ok(url):
    # Public YouTube oEmbed title for uOP4s8fOEm0 (includes the artist segments used for matching).
    return {"title": "Firm Foundation (He Won\u2019t) [feat. Chandler Moore & Cody Carnes] | Maverick City Music | TRIBL", "author_name": "TRIBL"}


def test_is_youtube_url():
    for u in [YT, "https://youtu.be/uOP4s8fOEm0", "https://music.youtube.com/watch?v=x", "https://m.youtube.com/watch?v=x"]:
        assert is_youtube_url(u)
    for u in ["https://soundcloud.com/forss/flickermood", "https://example.com/youtube.com", "some song"]:
        assert not is_youtube_url(u)


def test_clean_search_title_removes_clutter_and_adds_author():
    assert clean_search_title("Song (Official Video) [Lyrics]", "Artist") == "Song Artist"
    assert clean_search_title("Song (Live) | Artist", None) == "Song | Artist"
    assert clean_search_title("Firm Foundation (He Won\u2019t)", "Maverick City Music - Topic") == "Firm Foundation (He Won\u2019t) Maverick City Music"
    assert clean_search_title("Artist - Song (Official Audio)", "ArtistVEVO") == "Artist - Song"


def test_pick_prefers_full_track_over_preview():
    entries = [
        {"url": "sc/preview", "title": "preview", "duration": 30},
        {"url": "sc/live", "title": "live", "duration": 400, "is_live": True},
        {"url": "sc/full", "title": "full", "duration": 240},
    ]
    assert pick_search_entry(entries)["url"] == "sc/full"
    only_short = [{"url": "sc/p1", "duration": 30}, {"url": "sc/p2", "duration": 30}]
    assert pick_search_entry(only_short)["url"] == "sc/p1"
    assert pick_search_entry([{"url": "sc/live", "is_live": True}]) is None


def test_youtube_bot_check_falls_back_to_soundcloud_via_oembed():
    ydl = RoutingYDL({
        YT: BOT_CHECK,
        "scsearch": {"entries": [
            {"uploader": "TRIBL", "url": "https://cdn.sc/preview", "title": "Firm Foundation preview", "duration": 30, "webpage_url": "https://soundcloud.com/a/p"},
            {"uploader": "Maverick City Music", "url": "https://cdn.sc/full", "title": "Firm Foundation (He Won't)", "duration": 524.8, "webpage_url": "https://soundcloud.com/a/f"},
        ]},
    })
    res = run(resolve_web(YT, ydl_factory=ydl.factory, oembed_fetch=oembed_ok))
    assert res.stream_url == "https://cdn.sc/full"
    assert res.duration == 524.8
    assert ydl.targets[0] == YT
    assert ydl.targets[1].startswith("scsearch10:Firm Foundation")
    assert "Official Lyric Video" not in ydl.targets[1]
    assert "TRIBL" in ydl.targets[1]


def test_youtube_fallback_works_for_youtu_be_and_music_links():
    for url in ["https://youtu.be/abc", "https://music.youtube.com/watch?v=abc"]:
        ydl = RoutingYDL({url: RuntimeError("HTTP Error 403: Forbidden"),
                          "scsearch": {"entries": [{"url": "https://cdn.sc/x", "title": "X Song", "duration": 200}]}})
        res = run(resolve_web(url, ydl_factory=ydl.factory, oembed_fetch=lambda u: {"title": "X Song"}))
        assert res.stream_url == "https://cdn.sc/x"


def test_plain_text_query_youtube_failure_falls_back_to_soundcloud():
    ydl = RoutingYDL({
        "ytsearch1:": RuntimeError("Sign in to confirm you\u2019re not a bot"),
        "scsearch10:firm foundation": {"entries": [{"url": "https://cdn.sc/ff", "title": "Firm Foundation", "duration": 520}]},
    })
    res = run(resolve_web("firm foundation", ydl_factory=ydl.factory))
    assert res.stream_url == "https://cdn.sc/ff"
    assert ydl.targets == ["ytsearch1:firm foundation", "scsearch10:firm foundation"]

    ydl2 = RoutingYDL({
        "ytsearch": RuntimeError("blocked"),
        "scsearch10:firm foundation": {"entries": [{"url": "https://cdn.sc/ff2", "title": "Firm Foundation", "duration": 520}]},
    })
    assert run(resolve_web("ytsearch:firm foundation", ydl_factory=ydl2.factory)).stream_url == "https://cdn.sc/ff2"
    assert ydl2.targets[-1] == "scsearch10:firm foundation"


def test_plain_text_youtube_success_does_not_use_soundcloud():
    ydl = RoutingYDL({"ytsearch1:": {"entries": [{"url": "https://cdn.yt/x", "title": "YT"}]}})
    assert run(resolve_web("some song", ydl_factory=ydl.factory)).stream_url == "https://cdn.yt/x"
    assert ydl.targets == ["ytsearch1:some song"]


def test_soundcloud_candidate_selection_in_search_prefers_full_track():
    ydl = RoutingYDL({
        "ytsearch1:": RuntimeError("blocked"),
        "scsearch": {"entries": [
            {"url": "https://cdn.sc/preview", "title": "Song", "duration": 30},
            {"url": "https://cdn.sc/full", "title": "Song", "duration": 215},
        ]},
    })
    assert run(resolve_web("song", ydl_factory=ydl.factory)).stream_url == "https://cdn.sc/full"


def test_both_youtube_and_soundcloud_fail_clean_error():
    ydl = RoutingYDL({YT: BOT_CHECK, "scsearch": {"entries": []}})
    with pytest.raises(AudioResolveError, match="SoundCloud fallback"):
        run(resolve_web(YT, ydl_factory=ydl.factory, oembed_fetch=oembed_ok))

    ydl2 = RoutingYDL({"ytsearch1:": RuntimeError("blocked"), "scsearch": RuntimeError("sc down")})
    with pytest.raises(AudioResolveError, match="SoundCloud fallback"):
        run(resolve_web("some song", ydl_factory=ydl2.factory))


def test_youtube_oembed_failure_is_clean_error():
    def boom(url):
        raise OSError("offline")

    ydl = RoutingYDL({YT: BOT_CHECK})
    with pytest.raises(AudioResolveError, match="could not read the YouTube video title"):
        run(resolve_web(YT, ydl_factory=ydl.factory, oembed_fetch=boom))
    assert not any(t.startswith("scsearch") for t in ydl.targets)


def test_non_youtube_url_failure_does_not_fall_back():
    url = "https://soundcloud.com/forss/flickermood"
    ydl = RoutingYDL({url: RuntimeError("not found")})
    with pytest.raises(AudioResolveError, match="not found"):
        run(resolve_web(url, ydl_factory=ydl.factory))
    assert ydl.targets == [url]


def test_spotify_match_prefers_full_soundcloud_track():
    fetch_map = {"oembed": json.dumps({"title": "Song"}), "open.spotify.com/track": '<meta name="music:musician_description" content="Artist"/>'}

    def fetch(url):
        for k, v in fetch_map.items():
            if k in url:
                return v
        raise AssertionError(url)

    ydl = RoutingYDL({"scsearch": {"entries": [
        {"url": "https://cdn.sc/preview", "title": "Artist - Song", "duration": 30},
        {"url": "https://cdn.sc/full", "title": "Artist - Song", "duration": 200},
    ]}})
    res = run(resolve_web("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT", ydl_factory=ydl.factory, metadata_fetch=fetch))
    assert res.stream_url == "https://cdn.sc/full"



def test_fallback_rejects_other_artists_remixes_and_uses_preview_last():
    from bot.audio import artist_names, candidate_matches

    title = "For My Good - Maverick City Music | Chandler Moore | Todd Galberth"
    artists = artist_names(title, "TRIBL")
    assert candidate_matches({"title": "For My Good (feat. Todd Galberth, Chandler Moore)", "uploader": "Maverick City Music"}, title, artists)
    assert not candidate_matches({"title": "For My Good", "uploader": "Darius James"}, title, artists)
    firm = "Firm Foundation (He Won't) | Maverick City Music"
    fa = artist_names(firm, "TRIBL")
    assert not candidate_matches({"title": "FIRM FOUNDATION REMIX", "uploader": "Maverick City Music"}, firm, fa)
    hand = "Hand of God (feat. Chandler Moore) | Todd Galberth"
    assert not candidate_matches({"title": "Imaginarium - Hand of God", "uploader": "Nano Records"}, hand, artist_names(hand, "Todd Galberth"))


def test_fallback_uses_preview_only_when_no_full_track():
    ydl = RoutingYDL({
        YT: BOT_CHECK,
        "scsearch": {"entries": [
            {"url": "https://soundcloud.com/a/p", "webpage_url": "https://soundcloud.com/a/p", "title": "Firm Foundation", "uploader": "TRIBL", "duration": 30},
        ]},
        "https://soundcloud.com/a/p": {"url": "https://cdn.sc/preview", "title": "Firm Foundation", "duration": 30, "format_id": "http_mp3_preview"},
    })
    res = run(resolve_web(YT, ydl_factory=ydl.factory, oembed_fetch=oembed_ok))
    assert res.stream_url == "https://cdn.sc/preview"


def test_fallback_skips_drm_candidate_and_takes_next_full_match():
    ydl = RoutingYDL({
        YT: BOT_CHECK,
        "scsearch": {"entries": [
            {"url": "https://api.soundcloud.com/tracks/1", "webpage_url": "https://soundcloud.com/a/drm", "title": "Firm Foundation (He Won't)", "uploader": "TRIBL", "duration": 520},
            {"url": "https://api.soundcloud.com/tracks/2", "webpage_url": "https://soundcloud.com/a/ok", "title": "Firm Foundation (He Won't)", "uploader": "TRIBL", "duration": 500},
        ]},
        "https://soundcloud.com/a/drm": RuntimeError("This video is DRM protected"),
        "https://soundcloud.com/a/ok": {"url": "https://cdn.sc/ok", "title": "Firm Foundation (He Won't)", "duration": 500},
    })
    res = run(resolve_web(YT, ydl_factory=ydl.factory, oembed_fetch=oembed_ok))
    assert res.stream_url == "https://cdn.sc/ok"

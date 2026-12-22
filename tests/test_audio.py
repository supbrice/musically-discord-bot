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


def test_ffmpeg_options_local_vs_web():
    local = ffmpeg_options("local", ffmpeg_path="/opt/ffmpeg")
    assert local == {"executable": "/opt/ffmpeg", "before_options": None, "options": "-vn"}
    web = ffmpeg_options("web")
    assert web["before_options"] == audio.WEB_BEFORE_OPTIONS
    assert "-reconnect 1" in web["before_options"]
    assert "-reconnect_streamed 1" in web["before_options"]


def test_ffmpeg_web_headers_added():
    web = ffmpeg_options("web", http_headers={"User-Agent": "UA"})
    assert "-headers" in web["before_options"]
    assert "User-Agent: UA" in web["before_options"]


def test_build_ffmpeg_source_local_file_decodes(tmp_path):
    import math
    import struct
    import wave

    path = tmp_path / "tone.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"".join(struct.pack("<hh", int(1000 * math.sin(i / 10)), 0) for i in range(4800)))
    src = audio.build_ffmpeg_source(str(path), "local")
    try:
        data = src.read()
        assert len(data) > 0  # 20 ms of 48kHz stereo s16le = 3840 bytes
    finally:
        src.cleanup()


def test_build_ffmpeg_missing_local_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        audio.build_ffmpeg_source(str(tmp_path / "missing.mp3"), "local")

import asyncio

import discord

from bot.main import MusicBot, format_now_playing
from bot.models import Track


def test_format_now_playing():
    auto = Track(title="Flickermood", source="u", duration=213.9, webpage_url="https://soundcloud.com/forss/flickermood")
    assert format_now_playing(auto) == "🎵 Now playing: **Flickermood** (3:33) · auto-play · <https://soundcloud.com/forss/flickermood>"
    req = Track(title="Song", source="u", requested_by="bryz")
    assert format_now_playing(req) == "🎵 Now playing: **Song** · requested by bryz"


class FakeChannel:
    def __init__(self, error=None):
        self.error = error
        self.sent = []
        self.id = 1

    async def send(self, content, **kw):
        if self.error:
            raise self.error
        self.sent.append(content)


def _bot_with_channels(monkeypatch, channels, text_id=None):
    bot = MusicBot.__new__(MusicBot)
    from bot.config import Config
    bot.config = Config(token="x", music_voice_channel_id=100, music_text_channel_id=text_id)
    monkeypatch.setattr(MusicBot, "get_channel", lambda self, cid: channels.get(cid))
    return bot


def test_announce_goes_to_voice_chat_when_no_text_channel(monkeypatch):
    voice = FakeChannel()
    bot = _bot_with_channels(monkeypatch, {100: voice})
    monkeypatch.setattr(discord.abc, "Messageable", FakeChannel)
    asyncio.run(bot._announce_now_playing(Track(title="A", source="a")))
    assert voice.sent == ["🎵 Now playing: **A** · auto-play"]


def test_announce_prefers_text_channel(monkeypatch):
    voice, text = FakeChannel(), FakeChannel()
    bot = _bot_with_channels(monkeypatch, {100: voice, 200: text}, text_id=200)
    monkeypatch.setattr(discord.abc, "Messageable", FakeChannel)
    asyncio.run(bot._announce_now_playing(Track(title="A", source="a")))
    assert text.sent and not voice.sent


def test_announce_forbidden_is_handled(monkeypatch):
    resp = type("R", (), {"status": 403, "reason": "Forbidden"})()
    voice = FakeChannel(error=discord.Forbidden(resp, "Missing Permissions"))
    bot = _bot_with_channels(monkeypatch, {100: voice})
    monkeypatch.setattr(discord.abc, "Messageable", FakeChannel)
    asyncio.run(bot._announce_now_playing(Track(title="A", source="a")))  # must not raise


def test_announce_http_error_is_handled(monkeypatch):
    resp = type("R", (), {"status": 500, "reason": "Server Error"})()
    voice = FakeChannel(error=discord.HTTPException(resp, "boom"))
    bot = _bot_with_channels(monkeypatch, {100: voice})
    monkeypatch.setattr(discord.abc, "Messageable", FakeChannel)
    asyncio.run(bot._announce_now_playing(Track(title="A", source="a")))  # must not raise

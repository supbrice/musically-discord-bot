import pytest

from bot.config import ConfigError, load_config

BASE = {"DISCORD_MUSIC_BOT_TOKEN": "test-token-not-real", "MUSIC_VOICE_CHANNEL_ID": "123456789"}


def test_defaults():
    cfg = load_config(dict(BASE))
    assert cfg.token == "test-token-not-real"
    assert cfg.music_voice_channel_id == 123456789
    assert cfg.guild_id is None
    assert cfg.music_text_channel_id is None
    assert str(cfg.autoplay_playlist_file) == "playlist.txt"
    assert not hasattr(cfg, "music_dir")
    assert cfg.autoplay_shuffle is True
    assert cfg.ffmpeg_path == "ffmpeg"
    assert cfg.log_level == "INFO"


def test_all_values_parsed():
    env = dict(
        BASE,
        GUILD_ID="42",
        MUSIC_TEXT_CHANNEL_ID="77",
        AUTOPLAY_PLAYLIST_FILE="/tmp/list.txt",
        AUTOPLAY_SHUFFLE="no",
        FFMPEG_PATH="/usr/bin/ffmpeg",
        LOG_LEVEL="debug",
    )
    cfg = load_config(env)
    assert (cfg.guild_id, cfg.music_text_channel_id) == (42, 77)
    assert str(cfg.autoplay_playlist_file) == "/tmp/list.txt"
    assert cfg.autoplay_shuffle is False
    assert cfg.ffmpeg_path == "/usr/bin/ffmpeg"
    assert cfg.log_level == "DEBUG"


@pytest.mark.parametrize("missing", ["MUSIC_VOICE_CHANNEL_ID"])
def test_missing_required(missing):
    env = dict(BASE)
    env[missing] = "   "
    with pytest.raises(ConfigError, match=missing):
        load_config(env)


def test_missing_token_key():
    with pytest.raises(ConfigError, match="DISCORD_MUSIC_BOT_TOKEN"):
        load_config({"MUSIC_VOICE_CHANNEL_ID": "1"})


@pytest.mark.parametrize(
    "key,value",
    [
        ("MUSIC_VOICE_CHANNEL_ID", "abc"),
        ("MUSIC_VOICE_CHANNEL_ID", "-5"),
        ("MUSIC_VOICE_CHANNEL_ID", "12.5"),
        ("MUSIC_VOICE_CHANNEL_ID", "0"),
        ("GUILD_ID", "guild"),
        ("MUSIC_TEXT_CHANNEL_ID", "#general"),
    ],
)
def test_invalid_ids(key, value):
    env = dict(BASE)
    env[key] = value
    with pytest.raises(ConfigError, match=key):
        load_config(env)


def test_invalid_bool_and_log_level():
    with pytest.raises(ConfigError, match="AUTOPLAY_SHUFFLE"):
        load_config(dict(BASE, AUTOPLAY_SHUFFLE="maybe"))
    with pytest.raises(ConfigError, match="LOG_LEVEL"):
        load_config(dict(BASE, LOG_LEVEL="LOUD"))


def test_token_not_in_repr():
    cfg = load_config(dict(BASE))
    assert "test-token-not-real" not in repr(cfg)
    assert "test-token-not-real" not in str(cfg)


def test_music_token_preferred_over_bot_token():
    cfg = load_config({"DISCORD_MUSIC_BOT_TOKEN": "music-token", "DISCORD_BOT_TOKEN": "other-token", "MUSIC_VOICE_CHANNEL_ID": "1"})
    assert cfg.token == "music-token"


def test_falls_back_to_bot_token():
    cfg = load_config({"DISCORD_MUSIC_BOT_TOKEN": "  ", "DISCORD_BOT_TOKEN": "other-token", "MUSIC_VOICE_CHANNEL_ID": "1"})
    assert cfg.token == "other-token"


def test_missing_both_tokens():
    with pytest.raises(ConfigError, match="DISCORD_MUSIC_BOT_TOKEN"):
        load_config({"MUSIC_VOICE_CHANNEL_ID": "1"})


def test_dotenv_file_loaded(tmp_path, monkeypatch):
    keys = ["DISCORD_BOT_TOKEN", "DISCORD_MUSIC_BOT_TOKEN", "GUILD_ID", "AUTOPLAY_PLAYLIST_FILE",
            "MUSIC_VOICE_CHANNEL_ID", "LOG_LEVEL", "AUTOPLAY_SHUFFLE", "FFMPEG_PATH", "MUSIC_TEXT_CHANNEL_ID"]
    for key in keys:
        monkeypatch.delenv(key, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("DISCORD_MUSIC_BOT_TOKEN=from-file\nMUSIC_VOICE_CHANNEL_ID=555\n")
    cfg = load_config(dotenv_path=env_file)
    assert cfg.token == "from-file"
    assert cfg.music_voice_channel_id == 555

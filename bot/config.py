"""Load and validate bot settings from .env / environment variables.

The bot token is stored in a field excluded from ``repr`` and is never logged.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional, Union

log = logging.getLogger(__name__)

VALID_LOG_LEVELS = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "NOTSET"}
_TRUE = {"1", "true", "yes", "on", "y"}
_FALSE = {"0", "false", "no", "off", "n"}


class ConfigError(ValueError):
    """Raised when configuration is missing or invalid."""


@dataclass(frozen=True)
class Config:
    token: str = field(repr=False)
    music_voice_channel_id: int
    guild_id: Optional[int] = None
    music_text_channel_id: Optional[int] = None
    autoplay_playlist_file: Path = Path("./playlist.txt")
    autoplay_shuffle: bool = True
    ffmpeg_path: str = "ffmpeg"
    log_level: str = "INFO"


def _clean(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = value.strip()
    return value or None


def _parse_id(name: str, value: Optional[str], *, required: bool) -> Optional[int]:
    value = _clean(value)
    if value is None:
        if required:
            raise ConfigError(f"{name} is required")
        return None
    if not value.isdigit():
        raise ConfigError(f"{name} must be a positive integer Discord ID (got a non-numeric value)")
    parsed = int(value)
    if parsed <= 0:
        raise ConfigError(f"{name} must be a positive integer Discord ID")
    return parsed


def _parse_bool(name: str, value: Optional[str], default: bool) -> bool:
    value = _clean(value)
    if value is None:
        return default
    lowered = value.lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise ConfigError(f"{name} must be a boolean (true/false), got {value!r}")


def load_config(
    env: Optional[Mapping[str, str]] = None,
    *,
    dotenv_path: Optional[Union[str, os.PathLike]] = None,
    use_dotenv: bool = True,
) -> Config:
    """Build a Config.

    ``env`` overrides the process environment (useful for tests). When ``env`` is
    None and ``use_dotenv`` is True, a `.env` file is loaded first (existing
    environment variables win).
    """
    if env is None:
        if use_dotenv:
            from dotenv import load_dotenv

            load_dotenv(dotenv_path=dotenv_path, override=False)
        env = os.environ

    # Prefer the dedicated music bot token; fall back to DISCORD_BOT_TOKEN.
    token = _clean(env.get("DISCORD_MUSIC_BOT_TOKEN")) or _clean(env.get("DISCORD_BOT_TOKEN"))
    if token is None:
        raise ConfigError("DISCORD_MUSIC_BOT_TOKEN (or DISCORD_BOT_TOKEN) is required")

    voice_id = _parse_id("MUSIC_VOICE_CHANNEL_ID", env.get("MUSIC_VOICE_CHANNEL_ID"), required=True)
    guild_id = _parse_id("GUILD_ID", env.get("GUILD_ID"), required=False)
    text_id = _parse_id("MUSIC_TEXT_CHANNEL_ID", env.get("MUSIC_TEXT_CHANNEL_ID"), required=False)

    playlist_file = Path(_clean(env.get("AUTOPLAY_PLAYLIST_FILE")) or "./playlist.txt").expanduser()
    autoplay_shuffle = _parse_bool("AUTOPLAY_SHUFFLE", env.get("AUTOPLAY_SHUFFLE"), True)
    ffmpeg_path = _clean(env.get("FFMPEG_PATH")) or "ffmpeg"
    log_level = (_clean(env.get("LOG_LEVEL")) or "INFO").upper()
    if log_level not in VALID_LOG_LEVELS:
        raise ConfigError(f"LOG_LEVEL must be one of {sorted(VALID_LOG_LEVELS)}")

    cfg = Config(
        token=token,
        music_voice_channel_id=int(voice_id),
        guild_id=guild_id,
        music_text_channel_id=text_id,
        autoplay_playlist_file=playlist_file,
        autoplay_shuffle=autoplay_shuffle,
        ffmpeg_path=ffmpeg_path,
        log_level=log_level,
    )
    log.debug("Loaded config: %r", cfg)
    return cfg

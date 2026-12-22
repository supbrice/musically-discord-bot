"""Web audio resolution with yt-dlp and FFmpeg source construction."""

from __future__ import annotations

import asyncio
import logging
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse

from .models import Track

log = logging.getLogger(__name__)

WEB_BEFORE_OPTIONS = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
OUTPUT_OPTIONS = "-vn"

YDL_OPTIONS: Dict[str, Any] = {
    "format": "bestaudio/best",
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "skip_download": True,
    "extract_flat": False,
    "socket_timeout": 20,
    "retries": 2,
}


class AudioResolveError(Exception):
    """Raised when a URL or search query cannot be turned into a playable stream."""


@dataclass
class ResolvedAudio:
    """Result of resolving a web track right before playback."""

    stream_url: str
    title: str
    duration: Optional[float] = None
    webpage_url: Optional[str] = None
    http_headers: Optional[Dict[str, str]] = None


def is_url(value: str) -> bool:
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _default_ydl_factory(options: Dict[str, Any]) -> Any:
    import yt_dlp

    return yt_dlp.YoutubeDL(options)


def _extract_sync(
    query: str,
    *,
    allow_search: bool,
    ydl_factory: Callable[[Dict[str, Any]], Any],
) -> Dict[str, Any]:
    query = query.strip()
    if not query:
        raise AudioResolveError("Empty query")
    if is_url(query):
        target = query
    elif allow_search:
        target = f"ytsearch1:{query}"
    else:
        raise AudioResolveError("Only http(s) links are supported")

    try:
        with ydl_factory(dict(YDL_OPTIONS)) as ydl:
            info = ydl.extract_info(target, download=False)
    except AudioResolveError:
        raise
    except Exception as exc:  # yt-dlp raises many error types; never crash the player
        raise AudioResolveError(f"Could not load audio: {_short(exc)}") from exc

    if not info:
        raise AudioResolveError("No audio found")
    if "entries" in info:
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise AudioResolveError("No search results found")
        info = entries[0]
    if not info.get("url"):
        raise AudioResolveError("No playable audio stream found")
    return info


def _short(exc: BaseException, limit: int = 200) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _to_resolved(info: Dict[str, Any], fallback_title: str) -> ResolvedAudio:
    duration = info.get("duration")
    try:
        duration = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration = None
    headers = info.get("http_headers")
    return ResolvedAudio(
        stream_url=info["url"],
        title=str(info.get("title") or fallback_title),
        duration=duration,
        webpage_url=info.get("webpage_url") or info.get("original_url"),
        http_headers=dict(headers) if isinstance(headers, dict) else None,
    )


async def resolve_web(
    query: str,
    *,
    allow_search: bool = True,
    ydl_factory: Optional[Callable[[Dict[str, Any]], Any]] = None,
) -> ResolvedAudio:
    """Resolve a URL or search query to a stream URL in a worker thread."""
    factory = ydl_factory or _default_ydl_factory
    info = await asyncio.to_thread(_extract_sync, query, allow_search=allow_search, ydl_factory=factory)
    return _to_resolved(info, query)


async def resolve_track(
    query: str,
    *,
    requested_by: Optional[str] = None,
    allow_search: bool = True,
    ydl_factory: Optional[Callable[[Dict[str, Any]], Any]] = None,
) -> Track:
    """Validate a user request and return a web Track (metadata only).

    The stream URL itself is resolved again at playback time, because stream
    URLs expire.
    """
    resolved = await resolve_web(query, allow_search=allow_search, ydl_factory=ydl_factory)
    return Track(
        title=resolved.title,
        source=query.strip(),
        source_type="web",
        requested_by=requested_by,
        duration=resolved.duration,
        webpage_url=resolved.webpage_url or (query.strip() if is_url(query) else None),
    )


def ffmpeg_options(
    source_type: str,
    *,
    ffmpeg_path: str = "ffmpeg",
    http_headers: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Keyword arguments for discord.FFmpegPCMAudio (without the source)."""
    before: Optional[str] = None
    if source_type == "web":
        parts = [WEB_BEFORE_OPTIONS]
        if http_headers:
            header_lines = "".join(f"{k}: {v}\r\n" for k, v in http_headers.items() if k and v)
            if header_lines:
                parts.append("-headers " + shlex.quote(header_lines))
        before = " ".join(parts)
    return {"executable": ffmpeg_path, "before_options": before, "options": OUTPUT_OPTIONS}


def build_ffmpeg_source(
    source: str,
    source_type: str,
    *,
    ffmpeg_path: str = "ffmpeg",
    http_headers: Optional[Dict[str, str]] = None,
) -> Any:
    """Create a discord.FFmpegPCMAudio for a local file or web stream URL."""
    import discord

    if source_type == "local" and not Path(source).is_file():
        raise FileNotFoundError(source)
    opts = ffmpeg_options(source_type, ffmpeg_path=ffmpeg_path, http_headers=http_headers)
    return discord.FFmpegPCMAudio(source, **opts)

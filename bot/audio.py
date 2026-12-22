"""Web audio resolution with yt-dlp and FFmpeg source construction."""

from __future__ import annotations

import asyncio
import logging
import shlex
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse

from .models import Track
from .linkmatch import MetadataError, classify_link, resolve_external_query

log = logging.getLogger(__name__)

WEB_BEFORE_OPTIONS = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
OUTPUT_OPTIONS = "-vn"

YDL_OPTIONS: Dict[str, Any] = {
    # Prefer m4a (AAC) audio; some YouTube webm/opus URLs intermittently return HTTP 403.
    "format": "bestaudio[ext=m4a]/bestaudio/best",
    # Node is installed on the lab box; yt-dlp enables only deno by default.
    "js_runtimes": {"node": {}},
    # YouTube: the tv_simply client returned stream URLs that did not 403 in repeated lab tests,
    # while the default clients (VISIONOS / TVHTML5) intermittently returned HTTP 403.
    "extractor_args": {"youtube": {"player_client": ["tv_simply"]}},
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
    is_live: bool = False


def is_url(value: str) -> bool:
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _default_ydl_factory(options: Dict[str, Any]) -> Any:
    import yt_dlp

    return yt_dlp.YoutubeDL(options)


def _is_live(info: Dict[str, Any]) -> bool:
    return bool(info.get("is_live")) or info.get("live_status") in ("is_live", "is_upcoming")


def _run_ydl(target: str, ydl_factory: Callable[[Dict[str, Any]], Any]) -> Dict[str, Any]:
    try:
        with ydl_factory(dict(YDL_OPTIONS)) as ydl:
            info = ydl.extract_info(target, download=False)
    except Exception as exc:  # yt-dlp raises many error types; never crash the player
        raise AudioResolveError(f"Could not load audio: {_short(exc)}") from exc
    return info or {}


def _first_entry(info: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if "entries" in info:
        entries = [e for e in (info.get("entries") or []) if e]
        return entries[0] if entries else None
    return info or None


def _search_sync(
    search: str,
    *,
    ydl_factory: Callable[[Dict[str, Any]], Any],
    providers: tuple[str, ...] = ("ytsearch1",),
    skip_live: bool = False,
    count: int = 5,
) -> Dict[str, Any]:
    """Search providers in order; return the first usable (non-live) result."""
    last_error: Optional[str] = None
    for provider in providers:
        n = count if skip_live else 1
        prefix = provider.replace("1", str(n)) if provider.endswith("1") else provider
        try:
            info = _run_ydl(f"{prefix}:{search}", ydl_factory)
        except AudioResolveError as exc:
            last_error = str(exc)
            continue
        entries = [e for e in (info.get("entries") or []) if e] if "entries" in info else ([info] if info else [])
        for entry in entries:
            if skip_live and _is_live(entry):
                continue
            if entry.get("url"):
                return entry
            # Flat search results may lack a stream URL; resolve the entry page.
            page = entry.get("webpage_url") or entry.get("url")
            if page:
                try:
                    full = _first_entry(_run_ydl(page, ydl_factory))
                except AudioResolveError as exc:
                    last_error = str(exc)
                    continue
                if full and full.get("url") and not (skip_live and _is_live(full)):
                    return full
        last_error = last_error or "No search results found"
    raise AudioResolveError(last_error or "No search results found")


def _extract_sync(
    query: str,
    *,
    allow_search: bool,
    ydl_factory: Callable[[Dict[str, Any]], Any],
    metadata_fetch: Optional[Callable[[str], str]] = None,
) -> Dict[str, Any]:
    query = query.strip()
    if not query:
        raise AudioResolveError("Empty query")

    external = classify_link(query) if (is_url(query) or query.startswith("spotify:")) else None
    if external is not None:
        try:
            search = resolve_external_query(query, metadata_fetch)
        except MetadataError as exc:
            raise AudioResolveError(f"Could not read {external.provider.title().replace('Apple', 'Apple')} link info: {exc}") from exc
        if not search:
            raise AudioResolveError("Could not match that link")
        info = _search_sync(
            search,
            ydl_factory=ydl_factory,
            providers=("scsearch1", "ytsearch1"),
            skip_live=True,
        )
        info = dict(info)
        info["_matched_from"] = query
        if not info.get("url"):
            raise AudioResolveError("No playable audio match found")
        return info

    if is_url(query):
        info = _run_ydl(query, ydl_factory)
        if not info:
            raise AudioResolveError("No audio found")
        entry = _first_entry(info)
        if not entry:
            raise AudioResolveError("No search results found")
        info = entry
    elif allow_search:
        info = _search_sync(query, ydl_factory=ydl_factory, providers=("ytsearch1",))
    else:
        raise AudioResolveError("Only http(s) links are supported")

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
        is_live=bool(info.get("is_live")) or info.get("live_status") in ("is_live", "is_upcoming"),
    )


async def resolve_web(
    query: str,
    *,
    allow_search: bool = True,
    ydl_factory: Optional[Callable[[Dict[str, Any]], Any]] = None,
    metadata_fetch: Optional[Callable[[str], str]] = None,
) -> ResolvedAudio:
    """Resolve a URL or search query to a stream URL in a worker thread.

    Spotify and Apple Music track links are matched to an online audio result
    through public metadata plus a SoundCloud/YouTube search.
    """
    factory = ydl_factory or _default_ydl_factory
    info = await asyncio.to_thread(
        _extract_sync, query, allow_search=allow_search, ydl_factory=factory, metadata_fetch=metadata_fetch
    )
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
    """Create a discord.FFmpegPCMAudio for a stream URL or file path."""
    import discord

    opts = ffmpeg_options(source_type, ffmpeg_path=ffmpeg_path, http_headers=http_headers)
    return discord.FFmpegPCMAudio(source, **opts)

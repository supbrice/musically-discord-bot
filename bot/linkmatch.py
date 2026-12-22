"""Spotify / Apple Music link matching via public metadata (no API keys, no DRM bypass).

A Spotify or Apple Music track link is turned into an "Artist - Title" search
query using public metadata endpoints. The audio itself is then found by
searching SoundCloud, then YouTube, with yt-dlp. No audio is taken from
Spotify or Apple Music.
"""

from __future__ import annotations

import html
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

log = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; MusicallyBot/0.1; +https://github.com/supbrice/musically-discord-bot)"
HTTP_TIMEOUT = 15

_SPOTIFY_TRACK = re.compile(r"^/(?:intl-[a-z-]+/)?track/([A-Za-z0-9]+)")
_SPOTIFY_OTHER = re.compile(r"^/(?:intl-[a-z-]+/)?(album|playlist|artist|episode|show)/")
_APPLE_ID_IN_PATH = re.compile(r"/(?:song|album)/[^/]+/(\d+)")
_APPLE_SONG_PATH = re.compile(r"/song/[^/]+/(\d+)")


class MetadataError(Exception):
    """Raised when public metadata for a Spotify/Apple Music link cannot be read."""


@dataclass
class ExternalTrack:
    provider: str  # "spotify" | "apple"
    kind: str  # "track" | "unsupported"
    track_id: Optional[str] = None
    url: str = ""
    reason: str = ""


FetchFn = Callable[[str], str]


def http_get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            charset = resp.headers.get_content_charset() or "utf-8"
            return resp.read().decode(charset, errors="replace")
    except urllib.error.HTTPError as exc:
        raise MetadataError(f"metadata request failed (HTTP {exc.code})") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise MetadataError(f"metadata request failed ({exc.__class__.__name__})") from exc


def classify_link(value: str) -> Optional[ExternalTrack]:
    """Return ExternalTrack if value is a Spotify or Apple Music link, else None."""
    value = value.strip()
    if value.startswith("spotify:"):
        parts = value.split(":")
        if len(parts) >= 3 and parts[1] == "track":
            return ExternalTrack("spotify", "track", parts[2], f"https://open.spotify.com/track/{parts[2]}")
        return ExternalTrack("spotify", "unsupported", url=value, reason="Only Spotify track links are supported")
    try:
        parsed = urllib.parse.urlparse(value)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host in ("open.spotify.com", "spotify.com", "www.spotify.com"):
        m = _SPOTIFY_TRACK.match(parsed.path)
        if m:
            tid = m.group(1)
            return ExternalTrack("spotify", "track", tid, f"https://open.spotify.com/track/{tid}")
        other = _SPOTIFY_OTHER.match(parsed.path)
        what = other.group(1) if other else "link"
        return ExternalTrack("spotify", "unsupported", url=value, reason=f"Only Spotify track links are supported (got a Spotify {what})")
    if host in ("music.apple.com", "itunes.apple.com", "geo.music.apple.com"):
        qs = urllib.parse.parse_qs(parsed.query)
        if qs.get("i") and qs["i"][0].isdigit():
            return ExternalTrack("apple", "track", qs["i"][0], value)
        song = _APPLE_SONG_PATH.search(parsed.path)
        if song:
            return ExternalTrack("apple", "track", song.group(1), value)
        if "/album/" in parsed.path:
            return ExternalTrack("apple", "unsupported", url=value, reason="That is an Apple Music album link. Use a song link or the album link with ?i=<song id>.")
        return ExternalTrack("apple", "unsupported", url=value, reason="Only Apple Music song links are supported")
    return None


def _meta(page: str, prop: str) -> Optional[str]:
    for pattern in (
        rf'<meta[^>]+(?:property|name)=["\']{re.escape(prop)}["\'][^>]*content=["\']([^"\']*)["\']',
        rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]*(?:property|name)=["\']{re.escape(prop)}["\']',
    ):
        m = re.search(pattern, page, re.IGNORECASE)
        if m and m.group(1).strip():
            return html.unescape(m.group(1)).strip()
    return None


def _clean(text: str) -> str:
    return " ".join(text.split())


def spotify_metadata(link: ExternalTrack, fetch: FetchFn = http_get) -> tuple[str, str]:
    """Return (title, artist) for a Spotify track."""
    title = artist = ""
    try:
        data = json.loads(fetch("https://open.spotify.com/oembed?url=" + urllib.parse.quote(link.url, safe="")))
        title = _clean(str(data.get("title") or ""))
    except (MetadataError, ValueError):
        pass
    try:
        page = fetch(link.url)
        title = title or (_meta(page, "og:title") or "")
        artist = _meta(page, "music:musician_description") or ""
        if not artist:
            desc = _meta(page, "og:description") or ""
            # og:description looks like "Rick Astley · Album · Song · 1987"
            artist = desc.split("·")[0].strip() if desc else ""
    except MetadataError:
        if not title:
            raise
    if not title:
        raise MetadataError("could not read the Spotify track title")
    return _clean(title), _clean(artist)


def apple_metadata(link: ExternalTrack, fetch: FetchFn = http_get) -> tuple[str, str]:
    """Return (title, artist) for an Apple Music song."""
    if link.track_id:
        try:
            data = json.loads(fetch(f"https://itunes.apple.com/lookup?id={link.track_id}"))
            for item in data.get("results") or []:
                if item.get("trackName"):
                    return _clean(item["trackName"]), _clean(str(item.get("artistName") or ""))
        except (MetadataError, ValueError, AttributeError):
            pass
    try:
        page = fetch(link.url)
    except MetadataError:
        raise
    title = _meta(page, "og:title") or ""
    if not title:
        m = re.search(r"<title>(.*?)</title>", page, re.IGNORECASE | re.DOTALL)
        title = html.unescape(m.group(1)).strip() if m else ""
    # og:title is often "Song Name - Song by Artist" or "Song by Artist"
    artist = ""
    m = re.match(r"^(.*?)\s+by\s+(.*?)(?:\s+on Apple Music)?$", title)
    if m:
        left, artist = m.group(1), m.group(2)
        # "Song - Song by Artist" -> take part before " - " if repeated
        title = left.split(" - ")[0] if " - " in left else left
    title = re.sub(r"\s+on Apple Music$", "", title).strip()
    if not title:
        raise MetadataError("could not read the Apple Music song title")
    return _clean(title), _clean(artist)


def search_query_for(title: str, artist: str) -> str:
    return _clean(f"{artist} - {title}" if artist else title)


def resolve_external_query(value: str, fetch: Optional[FetchFn] = None) -> Optional[str]:
    """If value is a Spotify/Apple Music link, return an "Artist - Title" query.

    Returns None if value is not such a link. Raises MetadataError on failure
    or unsupported link types.
    """
    link = classify_link(value)
    if link is None:
        return None
    if link.kind != "track":
        raise MetadataError(link.reason)
    fetch = fetch or http_get
    if link.provider == "spotify":
        title, artist = spotify_metadata(link, fetch)
    else:
        title, artist = apple_metadata(link, fetch)
    query = search_query_for(title, artist)
    log.info("Matched %s link to search: %s", link.provider, query)
    return query

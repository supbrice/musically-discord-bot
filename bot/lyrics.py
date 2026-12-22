"""Lyrics lookup via the free, no-API-key LRCLIB public API."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, List, Optional

log = logging.getLogger(__name__)

LRCLIB_SEARCH = "https://lrclib.net/api/search?q="
HTTP_TIMEOUT = 10.0
USER_AGENT = "Musically Discord music bot (LAB/PORTFOLIO)"
CHUNK_LIMIT = 1900

_NOISE_WORDS = (
    r"official|lyrics?|lyric video|audio|video|visuali[sz]er|music video|hd|hq|4k|"
    r"remaster(?:ed)?|explicit|mv|m/v|feat\.?|ft\.?"
)
_BRACKETED = re.compile(r"[\(\[][^\)\]]*[\)\]]")
_NOISE_IN_BRACKET = re.compile(r"\b(?:" + _NOISE_WORDS + r")\b", re.IGNORECASE)
_FEAT = re.compile(r"\b(?:feat\.?|ft\.|featuring)\s+.*$", re.IGNORECASE)


def clean_title(title: str) -> str:
    """Remove noisy YouTube suffixes so a lyrics search matches better.

    Examples:
      "Firm Foundation (He Won't) - Maverick City Music (Official Lyric Video)"
        -> "Firm Foundation (He Won't) - Maverick City Music"
      "Song [feat. Someone] | Artist" -> "Song"
    Parentheses that are part of the song name, like "(He Won't)", are kept.
    """
    text = " ".join((title or "").split())
    if "|" in text:
        text = text.split("|", 1)[0]

    def drop_noise(match: "re.Match[str]") -> str:
        return "" if _NOISE_IN_BRACKET.search(match.group(0)) else match.group(0)

    text = _BRACKETED.sub(drop_noise, text)
    text = _FEAT.sub("", text)
    text = re.sub(r"\s+", " ", text).strip(" -\u2013\u2014|")
    return text.strip()


class LyricsError(Exception):
    """Lyrics service could not be reached or returned bad data."""


def _fetch_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise LyricsError(f"lyrics service returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise LyricsError(f"lyrics request failed ({exc.__class__.__name__})") from exc


def fetch_lyrics_sync(query: str, fetcher: Optional[Callable[[str], Any]] = None) -> Optional[str]:
    """Return plain lyrics for a query, or None if LRCLIB has no match."""
    url = LRCLIB_SEARCH + urllib.parse.quote(query)
    data = (fetcher or _fetch_json)(url)
    if not isinstance(data, list):
        return None
    # Prefer a result that has plain lyrics and is not instrumental.
    for item in data:
        if isinstance(item, dict) and not item.get("instrumental") and (item.get("plainLyrics") or "").strip():
            return item["plainLyrics"].strip()
    return None


async def fetch_lyrics(query: str, fetcher: Optional[Callable[[str], Any]] = None) -> Optional[str]:
    """Run the HTTP lookup in a worker thread so the Discord event loop is not blocked."""
    return await asyncio.to_thread(fetch_lyrics_sync, query, fetcher)


def chunk_lyrics(text: str, limit: int = CHUNK_LIMIT) -> List[str]:
    """Split lyrics into Discord-safe messages (<= limit chars), breaking on lines."""
    chunks: List[str] = []
    current = ""
    for line in text.splitlines() or [text]:
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = line if not current else current + "\n" + line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return [c for c in chunks if c.strip()] or []

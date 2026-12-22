"""Web audio resolution with yt-dlp and FFmpeg source construction."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional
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

OEMBED_TIMEOUT = 8.0
MIN_FULL_TRACK_SECONDS = 60.0
_YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")
_YTSEARCH_PREFIX = re.compile(r"^ytsearch\d*:", re.IGNORECASE)
_BRACKETED = re.compile(r"[\(\[\u3010][^\)\]\u3011]*[\)\]\u3011]")
_NOISE = re.compile(
    r"\b(?:official|lyrics?|lyric video|audio|video|visuali[sz]er|music video|hd|hq|4k|live|"
    r"remaster(?:ed)?|explicit|mv|m/v)\b",
    re.IGNORECASE,
)


def is_youtube_url(value: str) -> bool:
    try:
        host = (urlparse(value.strip()).hostname or "").lower()
    except ValueError:
        return False
    return any(host == h or host.endswith("." + h) for h in _YOUTUBE_HOSTS)


def clean_search_title(title: str, author: Optional[str] = None) -> str:
    """Remove YouTube title clutter and add the channel name when it helps the search."""
    text = " ".join((title or "").split())

    def drop(match: "re.Match[str]") -> str:
        return "" if _NOISE.search(match.group(0)) else match.group(0)

    text = _BRACKETED.sub(drop, text)
    text = re.sub(r"\s+", " ", text).strip(" -\u2013\u2014")
    author = re.sub(r"\s*-\s*Topic$", "", (author or "").strip(), flags=re.IGNORECASE)
    author = re.sub(r"VEVO$", "", author, flags=re.IGNORECASE).strip()
    if author and author.casefold() not in text.casefold():
        text = f"{text} {author}".strip()
    return text


def youtube_oembed(url: str, timeout: float = OEMBED_TIMEOUT) -> Dict[str, Any]:
    """Look up a YouTube video's public title/author via oEmbed (no API key)."""
    endpoint = "https://www.youtube.com/oembed?url=" + urllib.parse.quote(url.strip(), safe="") + "&format=json"
    req = urllib.request.Request(endpoint, headers={"User-Agent": "Musically Discord music bot (LAB/PORTFOLIO)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data if isinstance(data, dict) else {}


def _duration(entry: Dict[str, Any]) -> Optional[float]:
    try:
        return float(entry["duration"]) if entry.get("duration") is not None else None
    except (TypeError, ValueError):
        return None


def pick_search_entry(entries: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """First non-live playable entry with duration >= 60 s, else first non-live playable entry.

    SoundCloud Go+ tracks often appear in search as 30-second preview snippets.
    """
    usable = [e for e in entries if e and not _is_live(e) and (e.get("url") or e.get("webpage_url"))]
    for entry in usable:
        d = _duration(entry)
        if d is not None and d >= MIN_FULL_TRACK_SECONDS:
            return entry
    return usable[0] if usable else None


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


def _is_preview(full: Dict[str, Any], entry: Dict[str, Any]) -> bool:
    if "preview" in str(full.get("format_id") or "").lower():
        return True
    d = _duration(full) if _duration(full) is not None else _duration(entry)
    return d is not None and d < MIN_FULL_TRACK_SECONDS


def _ignoring_errors(
    ydl_factory: Callable[[Dict[str, Any]], Any],
) -> Callable[[Dict[str, Any]], Any]:
    """Factory for searches: skip entries that fail (e.g. DRM-protected SoundCloud tracks)

    instead of failing the whole search.
    """
    def factory(options: Dict[str, Any]) -> Any:
        opts = dict(options)
        opts["ignoreerrors"] = True
        # List results without extracting each track: full extraction aborts the whole
        # search when one SoundCloud result is DRM protected. Each candidate is then
        # resolved individually from its page URL.
        opts["extract_flat"] = "in_playlist"
        return ydl_factory(opts)
    return factory


_FEAT_TEXT = re.compile(r"\b(?:feat\.?|ft\.|featuring)\s+.*$", re.IGNORECASE)
_MATCH_STOP = {"the", "a", "an", "and", "of", "feat", "ft", "official", "video", "audio", "lyrics", "lyric"}


def _norm_words(text: str) -> List[str]:
    text = (text or "").casefold().replace("’", "'")
    return re.findall(r"[a-z0-9']+", text)


def song_name_from_query(query: str) -> str:
    """Best-effort song name: text before ' | ', ' - ' artist separator, or '(feat'."""
    text = " ".join((query or "").split())
    text = text.split(" | ", 1)[0]
    text = re.split(r"\s+[-–]\s+", text, maxsplit=1)[0]
    # Drop trailing performance notes such as "Live From Reflect".
    text = re.sub(r"\s+live\s+(?:from|at|in)\b.*$", "", text, flags=re.IGNORECASE)
    return text.strip()


def title_matches_song(candidate_title: str, query: str) -> bool:
    """True when the candidate title contains the song name from the query.

    Used for the SoundCloud fallback so a DRM-protected original does not get
    replaced by an unrelated search result.
    """
    # The channel name may have been appended after the title; it is not part of the song name.
    song = song_name_from_query(query.split(" | ", 1)[0])
    song_words = _norm_words(_BRACKETED.sub(" ", song)) or _norm_words(song)
    cand = " ".join(_norm_words(candidate_title))
    phrase = " ".join(song_words)
    if phrase and phrase in cand:
        return True
    core = [w for w in song_words if w not in _MATCH_STOP]
    if len(core) < 2:
        return False
    # Same significant words in the same order, allowing a few words in between.
    words = cand.split()
    for start, w in enumerate(words):
        if w != core[0]:
            continue
        pos, ok = start, True
        for need in core[1:]:
            window = words[pos + 1 : pos + 4]
            if need not in window:
                ok = False
                break
            pos = pos + 1 + window.index(need)
        if ok:
            return True
    return False


_VERSION_WORDS = re.compile(
    r"\b(?:remix|sped up|slowed|nightcore|instrumental|karaoke|cover|lofi|lo-fi|8d|mashup|type beat)\b",
    re.IGNORECASE,
)


def artist_names(title: str, author: Optional[str] = None) -> List[str]:
    """Artist names from a YouTube title (' | ' segments, ' - Artist') and the channel name."""
    names: List[str] = []
    parts = [p.strip() for p in (title or "").split(" | ")]
    names.extend(p for p in parts[1:] if p)
    head = parts[0] if parts else ""
    split = re.split(r"\s+[-–]\s+", head, maxsplit=1)
    if len(split) == 2:
        names.append(split[1])
    for m in re.finditer(r"[\(\[]\s*(?:feat\.?|ft\.|featuring)\s+([^\)\]]+)[\)\]]", title or "", re.IGNORECASE):
        names.extend(x.strip() for x in re.split(r",|&|\band\b", m.group(1)) if x.strip())
    if author:
        names.append(re.sub(r"\s*-\s*Topic$", "", author.strip(), flags=re.IGNORECASE))
    cleaned: List[str] = []
    for n in names:
        n = _BRACKETED.sub(" ", n)
        n = " ".join(n.split()).strip(" -")
        if n and n.casefold() not in {c.casefold() for c in cleaned}:
            cleaned.append(n)
    return cleaned


def candidate_matches(entry: Dict[str, Any], title: str, artists: List[str]) -> bool:
    """SoundCloud fallback candidate must be the same song and, when artists are known, by one of them."""
    cand_title = str(entry.get("title") or "")
    if not title_matches_song(cand_title, title):
        return False
    if _VERSION_WORDS.search(cand_title) and not _VERSION_WORDS.search(title):
        return False
    if not artists:
        return True
    haystack = " ".join(_norm_words(cand_title + " " + str(entry.get("uploader") or "")))
    for artist in artists:
        words = [w for w in _norm_words(artist) if w not in {"the", "official", "music"}]
        phrase = " ".join(_norm_words(artist))
        if phrase and phrase in haystack:
            return True
        if words and all(w in haystack.split() for w in words):
            return True
    return False


def _youtube_fallback_query(
    url: str, oembed_fetch: Optional[Callable[[str], Dict[str, Any]]]
) -> Optional[tuple[str, str, str]]:
    try:
        data = (oembed_fetch or youtube_oembed)(url)
    except Exception as exc:  # network errors, 401/404 for private videos
        log.info("YouTube oEmbed lookup failed (%s)", exc.__class__.__name__)
        return None
    title = str(data.get("title") or "")
    query = clean_search_title(title, data.get("author_name"))
    if not query:
        return None
    return query, clean_search_title(title) or query, str(data.get("author_name") or "")


def _search_sync(
    search: str,
    *,
    ydl_factory: Callable[[Dict[str, Any]], Any],
    providers: tuple[str, ...] = ("ytsearch1",),
    skip_live: bool = False,
    count: int = 5,
    title_matcher: Optional[Callable[[Dict[str, Any]], bool]] = None,
) -> Dict[str, Any]:
    """Search providers in order; return the first usable result.

    SoundCloud searches prefer a non-live result of at least 60 seconds (full track)
    over short preview snippets.
    """
    last_error: Optional[str] = None
    for provider in providers:
        prefer_full = skip_live or provider.startswith("scsearch")
        n = count if prefer_full else 1
        prefix = provider.replace("1", str(n)) if provider.endswith("1") else provider
        try:
            factory = _ignoring_errors(ydl_factory) if provider.startswith("scsearch") else ydl_factory
            info = _run_ydl(f"{prefix}:{search}", factory)
        except AudioResolveError as exc:
            last_error = str(exc)
            continue
        entries = [e for e in (info.get("entries") or []) if e] if "entries" in info else ([info] if info else [])
        if title_matcher is not None:
            entries = [e for e in entries if title_matcher(e)]
            if not entries:
                last_error = "No SoundCloud result matched the song title"
                continue
        if prefer_full:
            entries = [e for e in entries if not _is_live(e)]
            ordered: List[Dict[str, Any]] = []
            chosen = pick_search_entry(entries)
            if chosen is not None:
                ordered.append(chosen)
            ordered.extend(e for e in entries if e is not chosen)
            entries = ordered
        previews: List[Dict[str, Any]] = []
        for entry in entries:
            if skip_live and _is_live(entry):
                continue
            flat = "api.soundcloud.com/" in str(entry.get("url") or "") or (
                bool(entry.get("webpage_url")) and "formats" not in entry and entry.get("protocol") is None
                and str(entry.get("url") or "") == str(entry.get("webpage_url"))
            )
            if entry.get("url") and not (prefer_full and flat):
                return entry
            # Flat search results are not stream URLs; resolve the entry page.
            page = entry.get("webpage_url") or entry.get("url")
            if page:
                try:
                    full = _first_entry(_run_ydl(page, ydl_factory))
                except AudioResolveError as exc:
                    last_error = str(exc)
                    continue
                if full and full.get("url") and not ((skip_live or prefer_full) and _is_live(full)):
                    if prefer_full and _duration(entry) is not None and full.get("duration") is None:
                        full = dict(full, duration=entry.get("duration"))
                    if title_matcher is not None and _is_preview(full, entry):
                        # 30-second SoundCloud Go+ preview: keep only as a last resort.
                        previews.append(full)
                        continue
                    return full
        if previews:
            log.info("SoundCloud fallback only found a preview snippet for %r", search)
            return previews[0]
        last_error = last_error or "No search results found"
    raise AudioResolveError(last_error or "No search results found")


def _soundcloud_fallback(
    query: str,
    *,
    ydl_factory: Callable[[Dict[str, Any]], Any],
    original_error: str,
    match_title: Optional[str] = None,
    artist_hint: Optional[str] = None,
) -> Dict[str, Any]:
    match_against = match_title or query
    artists = artist_names(match_against, artist_hint)
    song_only = song_name_from_query(match_against.split(" | ", 1)[0])
    song_only = " ".join(_BRACKETED.sub(" ", song_only).split()) or song_only
    searches = [query] + ([song_only] if song_only and song_only.casefold() != query.casefold() else [])
    errors: List[str] = []
    info: Optional[Dict[str, Any]] = None
    for search in searches:
        try:
            info = _search_sync(
                search,
                ydl_factory=ydl_factory,
                providers=("scsearch10",),
                skip_live=True,
                count=10,
                title_matcher=lambda entry: candidate_matches(entry, match_against, artists),
            )
            break
        except AudioResolveError as exc:
            errors.append(str(exc))
            info = None
    if info is None:
        exc = AudioResolveError(errors[-1] if errors else "No search results found")
        raise AudioResolveError(
            f"{original_error}; SoundCloud fallback for '{query}' also failed: {_short(exc, 120)}"
        ) from exc
    info = dict(info)
    info["_fallback_from"] = "youtube"
    log.info("YouTube failed; using SoundCloud fallback %r for search %r", info.get("title"), query)
    return info


def _extract_sync(
    query: str,
    *,
    allow_search: bool,
    ydl_factory: Callable[[Dict[str, Any]], Any],
    metadata_fetch: Optional[Callable[[str], str]] = None,
    oembed_fetch: Optional[Callable[[str], Dict[str, Any]]] = None,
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
        try:
            info = _run_ydl(query, ydl_factory)
            if not info:
                raise AudioResolveError("No audio found")
            entry = _first_entry(info)
            if not entry or not entry.get("url"):
                raise AudioResolveError("No playable audio stream found")
            info = entry
        except AudioResolveError as exc:
            if not is_youtube_url(query):
                raise
            found = _youtube_fallback_query(query, oembed_fetch)
            search = found[0] if found else None
            match_title = found[1] if found else None
            artist_hint = found[2] if found else None
            if not search:
                raise AudioResolveError(
                    f"{_short(exc)}; SoundCloud fallback skipped: could not read the YouTube video title"
                ) from exc
            info = _soundcloud_fallback(
                search, ydl_factory=ydl_factory, original_error=_short(exc), match_title=match_title,
                artist_hint=artist_hint,
            )
    elif allow_search:
        text = _YTSEARCH_PREFIX.sub("", query).strip() or query
        try:
            info = _search_sync(query if _YTSEARCH_PREFIX.match(query) else text, ydl_factory=ydl_factory, providers=("ytsearch1",))
        except AudioResolveError as exc:
            info = _soundcloud_fallback(text, ydl_factory=ydl_factory, original_error=_short(exc))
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
    oembed_fetch: Optional[Callable[[str], Dict[str, Any]]] = None,
) -> ResolvedAudio:
    """Resolve a URL or search query to a stream URL in a worker thread.

    Spotify and Apple Music track links are matched to an online audio result
    through public metadata plus a SoundCloud/YouTube search.
    """
    factory = ydl_factory or _default_ydl_factory
    info = await asyncio.to_thread(
        _extract_sync, query, allow_search=allow_search, ydl_factory=factory, metadata_fetch=metadata_fetch, oembed_fetch=oembed_fetch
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

"""Online auto-play playlist file, shuffle-bag looping, and priority queue."""

from __future__ import annotations

import logging
import random
from collections import deque
from pathlib import Path
from typing import Iterable, List, Optional, Union

from .models import Track

log = logging.getLogger(__name__)


def parse_playlist_text(text: str) -> List[str]:
    """Parse playlist text: one entry per line; ignore blanks and # comments."""
    entries: List[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        entries.append(line)
    return entries


def load_playlist_file(path: Union[str, Path]) -> List[str]:
    """Return entries from the playlist file. A missing file gives an empty list."""
    p = Path(path)
    if not p.is_file():
        log.warning("Auto-play playlist file %s does not exist; online auto-play has no entries", p)
        return []
    return parse_playlist_text(p.read_text(encoding="utf-8"))


def append_playlist_entry(path: Union[str, Path], entry: str) -> str:
    """Append one entry as a new line. Returns the cleaned entry.

    Raises ValueError for empty entries, comments, or multi-line input.
    """
    cleaned = " ".join(entry.split())
    if not cleaned:
        raise ValueError("Entry is empty")
    if cleaned.startswith("#"):
        raise ValueError("Entries cannot start with '#'")
    p = Path(path)
    prefix = ""
    if p.exists():
        existing = p.read_text(encoding="utf-8")
        if existing and not existing.endswith("\n"):
            prefix = "\n"
    with p.open("a", encoding="utf-8") as fh:
        fh.write(prefix + cleaned + "\n")
    return cleaned


def entry_to_track(entry: str) -> Track:
    return Track(title=entry, source=entry, source_type="web", webpage_url=entry if entry.startswith(("http://", "https://")) else None)


class OnlinePlaylist:
    """Looping online auto-play playlist.

    Shuffle mode uses a shuffle bag: every entry plays once per cycle, in a
    random order, before the bag refills. The first entry of a new cycle is not
    the same as the last entry of the previous cycle (when there is more than
    one entry).
    """

    def __init__(
        self,
        entries: Iterable[str] = (),
        *,
        shuffle: bool = True,
        rng: Optional[random.Random] = None,
    ) -> None:
        self._entries: List[str] = list(entries)
        self.shuffle = shuffle
        self._rng = rng or random.Random()
        self._bag: List[str] = []
        self._last: Optional[str] = None
        self.cycles = 0

    def __len__(self) -> int:
        return len(self._entries)

    @property
    def entries(self) -> List[str]:
        return list(self._entries)

    def set_entries(self, entries: Iterable[str]) -> None:
        """Replace the playlist (e.g. after the file changed) and reset the cycle."""
        self._entries = list(entries)
        self._bag = []

    def _refill(self) -> None:
        bag = list(self._entries)
        if self.shuffle:
            self._rng.shuffle(bag)
            # bag is popped from the end, so the first played item is bag[-1]
            if len(bag) > 1 and self._last is not None and bag[-1] == self._last:
                bag[0], bag[-1] = bag[-1], bag[0]
        else:
            bag.reverse()  # so popping from the end yields file order
        self._bag = bag
        self.cycles += 1

    def next_track(self) -> Optional[Track]:
        if not self._entries:
            return None
        if not self._bag:
            self._refill()
        # Drop bag items that were removed by a reload.
        while self._bag and self._bag[-1] not in self._entries:
            self._bag.pop()
        if not self._bag:
            self._refill()
        entry = self._bag.pop()
        self._last = entry
        return entry_to_track(entry)


class MusicQueue:
    """User-requested tracks first (FIFO), then online auto-play fallback."""

    def __init__(self, autoplay_playlist: Optional[OnlinePlaylist] = None, *, autoplay: bool = True) -> None:
        self._user: deque[Track] = deque()
        self.autoplay_playlist = autoplay_playlist if autoplay_playlist is not None else OnlinePlaylist()
        self.autoplay = autoplay

    def __len__(self) -> int:
        return len(self._user)

    def enqueue(self, track: Track) -> int:
        """Add a user track to the end of the queue; returns its 1-based position."""
        self._user.append(track)
        return len(self._user)

    def enqueue_front(self, track: Track) -> None:
        """Put a track back at the front (used when playback was interrupted)."""
        self._user.appendleft(track)

    def clear(self) -> int:
        n = len(self._user)
        self._user.clear()
        return n

    def snapshot(self) -> List[Track]:
        return list(self._user)

    @property
    def has_user_tracks(self) -> bool:
        return bool(self._user)

    def next_track(self) -> Optional[Track]:
        if self._user:
            return self._user.popleft()
        if self.autoplay:
            return self.autoplay_playlist.next_track()
        return None

    def peek_source(self) -> Optional[str]:
        """Where the next track would come from: 'user', 'autoplay', or None."""
        if self._user:
            return "user"
        if self.autoplay and len(self.autoplay_playlist) > 0:
            return "autoplay"
        return None

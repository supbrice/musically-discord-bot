"""Local music folder scanning, shuffle-bag auto-play playlist, and priority queue."""

from __future__ import annotations

import logging
import random
from collections import deque
from pathlib import Path
from typing import Iterable, List, Optional, Union

from .models import Track

log = logging.getLogger(__name__)

AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg", ".flac", ".m4a", ".opus"}


def scan_music_dir(music_dir: Union[str, Path], *, recursive: bool = True) -> List[Track]:
    """Return local tracks for audio files in ``music_dir``, sorted by path.

    A missing directory returns an empty list (auto-play simply idles).
    """
    root = Path(music_dir)
    if not root.is_dir():
        log.warning("Music directory %s does not exist; local auto-play has no tracks", root)
        return []
    iterator: Iterable[Path] = root.rglob("*") if recursive else root.iterdir()
    files = [
        p for p in iterator
        if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS and not p.name.startswith(".")
    ]
    files.sort(key=lambda p: str(p.relative_to(root)).lower())
    return [Track(title=p.stem, source=str(p), source_type="local") for p in files]


def find_local_track(music_dir: Union[str, Path], query: str) -> Optional[Track]:
    """Find a local track by file name or title (case-insensitive)."""
    q = query.strip().lower()
    if not q:
        return None
    for track in scan_music_dir(music_dir):
        name = Path(track.source).name.lower()
        if q in (name, track.title.lower()):
            return Track(title=track.title, source=track.source, source_type="local")
    return None


class LocalPlaylist:
    """Looping local playlist.

    Shuffle mode uses a shuffle bag: every track plays once per cycle, in a
    random order, before the bag refills. When a new cycle starts, the first
    track of the new cycle is not the same as the last track of the previous
    cycle (when there is more than one track).
    """

    def __init__(
        self,
        tracks: Iterable[Track] = (),
        *,
        shuffle: bool = True,
        rng: Optional[random.Random] = None,
    ) -> None:
        self._tracks: List[Track] = list(tracks)
        self.shuffle = shuffle
        self._rng = rng or random.Random()
        self._bag: List[Track] = []
        self._index = 0
        self._last: Optional[Track] = None
        self.cycles = 0

    def __len__(self) -> int:
        return len(self._tracks)

    @property
    def tracks(self) -> List[Track]:
        return list(self._tracks)

    def set_tracks(self, tracks: Iterable[Track]) -> None:
        """Replace the library (e.g. after adding files) and reset the cycle."""
        self._tracks = list(tracks)
        self._bag = []
        self._index = 0

    def _refill(self) -> None:
        bag = list(self._tracks)
        if self.shuffle:
            self._rng.shuffle(bag)
            # bag is popped from the end, so the first played item is bag[-1]
            if len(bag) > 1 and self._last is not None and bag[-1].source == self._last.source:
                bag[0], bag[-1] = bag[-1], bag[0]
        else:
            bag.reverse()  # so popping from the end yields sorted order
        self._bag = bag
        self.cycles += 1

    def next_track(self) -> Optional[Track]:
        if not self._tracks:
            return None
        if not self._bag:
            self._refill()
        track = self._bag.pop()
        self._last = track
        base = track
        return Track(title=base.title, source=base.source, source_type="local")


class MusicQueue:
    """User-requested tracks first (FIFO), then local auto-play fallback."""

    def __init__(self, local: Optional[LocalPlaylist] = None, *, autoplay: bool = True) -> None:
        self._user: deque[Track] = deque()
        self.local = local if local is not None else LocalPlaylist()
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
            return self.local.next_track()
        return None

    def peek_source(self) -> Optional[str]:
        """Where the next track would come from: 'user', 'local', or None."""
        if self._user:
            return "user"
        if self.autoplay and len(self.local) > 0:
            return "local"
        return None

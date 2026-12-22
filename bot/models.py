"""Data models shared across the music bot."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

SourceType = Literal["local", "web"]


@dataclass
class Track:
    """A playable track.

    For ``local`` tracks, ``source`` is a file path.
    For ``web`` tracks, ``source`` is the original URL or search query
    (resolved to a fresh stream URL right before playback), and
    ``webpage_url`` is the page the audio came from.
    """

    title: str
    source: str
    source_type: SourceType
    requested_by: Optional[str] = None
    duration: Optional[float] = None
    webpage_url: Optional[str] = None

    @property
    def is_autoplay(self) -> bool:
        return self.source_type == "local" and self.requested_by is None

    def display(self) -> str:
        if self.duration:
            total = int(self.duration)
            length = f" ({total // 60}:{total % 60:02d})"
        else:
            length = ""
        return f"{self.title}{length}"

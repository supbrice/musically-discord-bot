"""Data models shared across the music bot."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class Track:
    """An online playable track.

    ``source`` is the original URL or search query. It is resolved to a fresh
    stream URL with yt-dlp right before playback, so stream URLs never expire
    while a track waits in the queue. ``webpage_url`` is the page the audio
    came from, when known.
    """

    title: str
    source: str
    source_type: str = "web"
    requested_by: Optional[str] = None
    duration: Optional[float] = None
    webpage_url: Optional[str] = None

    @property
    def is_autoplay(self) -> bool:
        return self.requested_by is None

    def display(self) -> str:
        if self.duration:
            total = int(self.duration)
            length = f" ({total // 60}:{total % 60:02d})"
        else:
            length = ""
        return f"{self.title}{length}"

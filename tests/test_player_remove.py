import asyncio

import pytest

from bot.player import PlayerError
from bot.playlist import load_playlist_file
from tests.test_player import make_player


def test_player_playlist_remove_reloads_immediately(tmp_path, monkeypatch):
    async def scenario():
        p, q, c, pf = make_player(tmp_path, ["https://sc/a", "https://sc/b"])
        with pf.open("a") as fh:
            fh.write("https://sc/c\n")
        p.reload_playlist()
        removed, number, remaining = p.playlist_remove("2")
        assert (removed, number, remaining) == ("https://sc/b", 2, 2)
        assert p.playlist_entries() == ["https://sc/a", "https://sc/c"]
        assert load_playlist_file(pf) == ["https://sc/a", "https://sc/c"]
        removed, number, remaining = p.playlist_remove("SC/C")
        assert number == 2 and p.playlist_entries() == ["https://sc/a"]
        with pytest.raises(PlayerError):
            p.playlist_remove("nope")
    asyncio.run(scenario())

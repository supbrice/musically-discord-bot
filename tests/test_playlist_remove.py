from bot.playlist import PlaylistRemoveError, load_playlist_file, remove_playlist_entry
import pytest

TEXT = """# header comment
https://soundcloud.com/forss/flickermood

# middle comment
https://www.youtube.com/watch?v=uOP4s8fOEm0
Ambient Piano instrumental
"""


def _write(tmp_path):
    p = tmp_path / "playlist.txt"
    p.write_text(TEXT, encoding="utf-8")
    return p


def test_remove_by_number_preserves_comments(tmp_path):
    p = _write(tmp_path)
    removed, number, remaining = remove_playlist_entry(p, "2")
    assert removed.endswith("uOP4s8fOEm0") and number == 2 and remaining == 2
    text = p.read_text()
    assert "# header comment" in text and "# middle comment" in text
    assert "uOP4s8fOEm0" not in text
    assert load_playlist_file(p) == ["https://soundcloud.com/forss/flickermood", "Ambient Piano instrumental"]
    assert not (tmp_path / "playlist.txt.tmp").exists()


def test_remove_by_case_insensitive_substring(tmp_path):
    p = _write(tmp_path)
    removed, number, remaining = remove_playlist_entry(p, "ambient PIANO")
    assert removed == "Ambient Piano instrumental" and number == 3 and remaining == 2
    assert "Ambient Piano" not in p.read_text()


def test_remove_errors(tmp_path):
    p = _write(tmp_path)
    with pytest.raises(PlaylistRemoveError, match="no entry #9"):
        remove_playlist_entry(p, "9")
    with pytest.raises(PlaylistRemoveError, match="No playlist entry matches"):
        remove_playlist_entry(p, "zzz")
    with pytest.raises(PlaylistRemoveError, match="matches 2 entries"):
        remove_playlist_entry(p, "https")
    with pytest.raises(PlaylistRemoveError):
        remove_playlist_entry(p, "   ")
    assert p.read_text() == TEXT  # nothing changed on errors


def test_remove_keeps_missing_trailing_newline_safe(tmp_path):
    p = tmp_path / "playlist.txt"
    p.write_text("# c\nhttps://a\nhttps://b", encoding="utf-8")
    remove_playlist_entry(p, "1")
    assert load_playlist_file(p) == ["https://b"]

"""Save state slot discovery, deletion, and PNG thumbnail handling."""

import os
from pathlib import Path

import pytest

from tubeplay.games import states


def _sample_rgba(width: int, height: int, colour: tuple[int, int, int, int]) -> bytes:
    return bytes(colour) * (width * height)


def test_slot_paths_match_retroarch_conventions(tmp_path: Path) -> None:
    assert states.state_path(tmp_path, "Mario", 0) == tmp_path / "Mario.state"
    assert states.state_path(tmp_path, "Mario", 1) == tmp_path / "Mario.state1"
    assert states.state_path(tmp_path, "Mario", 9) == tmp_path / "Mario.state9"
    assert states.screenshot_path(tmp_path, "Mario", 0) == tmp_path / "Mario.state.png"
    assert states.screenshot_path(tmp_path, "Mario", 3) == tmp_path / "Mario.state3.png"


def test_list_and_delete_slots(tmp_path: Path) -> None:
    slot0 = states.state_path(tmp_path, "Sonic", 0)
    shot0 = states.screenshot_path(tmp_path, "Sonic", 0)
    slot4 = states.state_path(tmp_path, "Sonic", 4)
    slot0.write_bytes(b"state0")
    shot0.write_bytes(b"png0")
    slot4.write_bytes(b"state4")
    os.utime(slot0, (1_700_000_000, 1_700_000_000))
    os.utime(slot4, (1_700_000_500, 1_700_000_500))

    found = states.list_slots(tmp_path, "Sonic")
    assert len(found) == states.SLOTS
    assert found[0].exists and found[0].has_screenshot
    assert found[4].exists and not found[4].has_screenshot
    assert not found[1].exists and not found[1].has_screenshot
    assert found[0].modified == pytest.approx(1_700_000_000)

    states.delete_slot(tmp_path, "Sonic", 0)
    states.delete_slot(tmp_path, "Sonic", 7)  # Missing slot does not fail.
    assert not slot0.exists()
    assert not shot0.exists()
    assert slot4.exists()


def test_png_write_and_load_thumbnail_round_trip(tmp_path: Path) -> None:
    pytest.importorskip("gi")
    path = tmp_path / "Game.state.png"
    rgba = _sample_rgba(16, 12, (200, 80, 40, 255))
    states.write_png(path, 16, 12, rgba)
    assert path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    loaded = states.load_thumbnail(path, 148, 110, aspect=4 / 3)
    assert loaded is not None
    width, height, pixels = loaded
    assert (width, height) == (147, 110)
    assert len(pixels) == width * height * 4
    assert pixels[:4] == bytes((200, 80, 40, 255))

    # Handheld aspect ratio (Game Boy 160x144) fits height and narrows width.
    gb = states.load_thumbnail(path, 148, 110, aspect=160 / 144)
    assert gb is not None
    assert gb[0] < 148 and gb[1] == 110


def test_load_thumbnail_handles_missing_or_corrupt_files(tmp_path: Path) -> None:
    assert states.load_thumbnail(tmp_path / "missing.png", 148, 110) is None
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not a png")
    assert states.load_thumbnail(broken, 148, 110) is None


def test_scale_rgba_and_fit_size() -> None:
    assert states.fit_size(160, 120, 148, 110, 4 / 3) == (147, 110)
    assert states.fit_size(240, 160, 148, 110, 240 / 160) == (148, 99)
    src = _sample_rgba(4, 4, (10, 20, 30, 255))
    w, h, dst = states.scale_rgba(4, 4, src, 8, 6)
    assert (w, h) == (8, 6)
    assert len(dst) == 8 * 6 * 4
    assert dst[:4] == bytes((10, 20, 30, 255))

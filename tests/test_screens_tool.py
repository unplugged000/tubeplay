"""tools/screens.py draws the TV's screens into files, with no display at all."""

import ctypes.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
PNG = b"\x89PNG\r\n\x1a\n"


def size(png: Path) -> tuple[int, int]:
    data = png.read_bytes()
    assert data[:8] == PNG
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def test_every_screen_is_drawn_into_a_file(tmp_path: Path) -> None:
    if ctypes.util.find_library("SDL3") is None:
        pytest.skip("SDL3 is not installed")
    # The tool takes the display away from SDL itself. Here it has none to begin with.
    environment = {
        name: value
        for name, value in os.environ.items()
        if name not in ("DISPLAY", "WAYLAND_DISPLAY")
    }
    done = subprocess.run(
        [sys.executable, str(ROOT / "tools/screens.py"), str(tmp_path)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    names = ["home", "games", "long", "favorites", "emulator", "message", "settings", "audio"]
    names += ["colors", "filters", "filter", "signal", "pattern"]
    in_game = ["menu", "slots", "discs", "cheats", "options", "global"]
    names += in_game
    assert done.stdout.split() == [str(tmp_path / f"{name}.png") for name in names]
    sizes = {name: size(tmp_path / f"{name}.png") for name in names}
    assert {sizes.pop(name) for name in in_game} == {(320, 240)}
    assert set(sizes.values()) == {(960, 720)}
    # Two screens with the same frame around them still differ.
    assert (tmp_path / "home.png").read_bytes() != (tmp_path / "favorites.png").read_bytes()
    assert not list(tmp_path.glob("*.bmp"))

    unknown = subprocess.run(
        [sys.executable, str(ROOT / "tools/screens.py"), str(tmp_path), "nothing"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert unknown.returncode != 0
    assert "no such screen: nothing" in unknown.stderr

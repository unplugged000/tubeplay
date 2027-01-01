"""Compare the scaling shader's output with the expected lines and dots.

Run inside the simulated TV:

    python3 tools/simtv.py -- python3 tools/shader_check.py [WORD]

With a word, it runs only the cases whose name contains it.
"""

import math
import os
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import gi

sys.path.insert(0, str(Path(__file__).parent.parent))
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf  # noqa: E402

from tools.filter_model import filtered_line  # noqa: E402
from tubeplay.base.settings import Filter, Handheld, PictureArea, Scaler  # noqa: E402
from tubeplay.base.timing import GameTiming, make_mode  # noqa: E402
from tubeplay.crt.picture import (  # noqa: E402
    UPRIGHT_SHARE,
    Picture,
    handheld_picture,
    picture_dots,
    place_area,
)
from tubeplay.play.retroarch import Launch, RetroArch  # noqa: E402

BUILD = Path(__file__).parent.parent / "build"
MODE = make_mode(GameTiming(60, 240))
AREA = place_area(PictureArea(), MODE.width, MODE.lines)
SHRUNK = place_area(PictureArea(shift_x=10, shift_y=2, width=90, height=216), 2560, 240)

NATIVE = 640  # What the Nintendo 64 core delivers at 1x.
UPSCALED = Picture(native_width=NATIVE)
UPSCALED_SHARP = Picture(native_width=NATIVE, sharp=True)

# A name with "dots" checks one line's dots. The others check one dot of each line.
CASES = {
    "240 lines": ("320x240", AREA, Picture()),
    "224 lines": ("256x224", AREA, Picture()),
    "480 lines": ("640x480", AREA, Picture()),
    "448 lines": ("512x448", AREA, Picture()),
    "256 lines": ("320x256", AREA, Picture()),
    "gba original": ("240x160", AREA, handheld_picture(Handheld.ORIGINAL, 240, 160, 240)),
    "gba full": ("240x160", AREA, handheld_picture(Handheld.FULL, 240, 160, 240)),
    "gba stretched": ("240x160", AREA, handheld_picture(Handheld.STRETCHED, 240, 160, 240)),
    "gba full sharp": (
        "240x160",
        AREA,
        replace(handheld_picture(Handheld.FULL, 240, 160, 240), scaler=Scaler.SHARP),
    ),
    "gba full fsr live": (
        "240x160",
        AREA,
        replace(handheld_picture(Handheld.FULL, 240, 160, 240), scaler=Scaler.FSR),
    ),
    "gb full": ("160x144", AREA, handheld_picture(Handheld.FULL, 160, 144, 240)),
    "smaller area": ("320x224", SHRUNK, Picture()),
    "sharp 240 in 216": ("320x240", SHRUNK, Picture(sharp=True)),
    "sharp 480 in 216": ("640x480", SHRUNK, Picture(sharp=True)),
    "sharp 480 in 240": ("640x480", AREA, Picture(sharp=True)),
    "sharp 224 in 240": ("256x224", AREA, Picture(sharp=True)),
    "changed live": ("320x224", SHRUNK, Picture()),
    "2x 240 lines": ("1280x480", AREA, UPSCALED),
    "4x 240 lines": ("2560x960", AREA, UPSCALED),
    "8x 240 lines": ("5120x1920", AREA, UPSCALED),
    "2x 480 lines": ("1280x960", AREA, UPSCALED),
    "4x 480 lines": ("2560x1920", AREA, UPSCALED),
    "1x 480 lines": ("640x480", AREA, UPSCALED),
    "4x 240 in 216": ("2560x960", SHRUNK, UPSCALED),
    "sharp 4x 240 in 216": ("2560x960", SHRUNK, UPSCALED_SHARP),
    "sharp 2x 480 in 216": ("1280x960", SHRUNK, UPSCALED_SHARP),
    "dots 320": ("320x240", AREA, Picture()),
    "dots 4x": ("2560x960", AREA, UPSCALED),
    "dots 8x in 90%": ("5120x1920", SHRUNK, UPSCALED),
}
# A name with "filter" checks every dot of a line in color against filter_model.py.
CASES |= {
    f"filter {which.value} {columns}": (f"{columns}x240", AREA, Picture(filter=which))
    for which in list(Filter)[1:]
    for columns in (256, 320, 512, 640)
}
CASES |= {
    "filter genesis-composite 320 in 90%": (
        "320x224",
        SHRUNK,
        Picture(filter=Filter.GENESIS_COMPOSITE),
    ),
    "filter genesis-notch-low 320 in 90%": (
        "320x224",
        SHRUNK,
        Picture(filter=Filter.GENESIS_NOTCH_LOW, sharp=True),
    ),
    "filter snes-composite gba": (
        "240x160",
        AREA,
        replace(handheld_picture(Handheld.ORIGINAL, 240, 160, 240), filter=Filter.SNES_COMPOSITE),
    ),
    "filter ntsc-notch-low 384 live": ("384x224", AREA, Picture(filter=Filter.NTSC_NOTCH_LOW)),
}
# Vertical arcade games, which their core delivers lying on its side. The last
# number is the quarter turns, anticlockwise, that stand the picture upright.
UPRIGHT = Picture(UPRIGHT_SHARE, sharp=True)
TURNED = {
    "upright 288 turn 3": ("288x224", AREA, UPRIGHT, 3),
    "upright 288 turn 1": ("288x224", AREA, UPRIGHT, 1),
    # More than 300 rows, which are a tall screen's and not a 480-line signal's.
    "upright 320 turn 3": ("320x240", AREA, UPRIGHT, 3),
    "upright 256 even turn 1": ("256x224", AREA, replace(UPRIGHT, sharp=False), 1),
    "upright 288 in 216 turn 3": ("288x224", SHRUNK, UPRIGHT, 3),
    "dots upright turn 3": ("288x224", AREA, UPRIGHT, 3),
    "dots upright turn 1": ("288x224", AREA, UPRIGHT, 1),
    # A game whose screen hung upside down in its cabinet.
    "upside down turn 2": ("320x224", AREA, Picture(), 2),
    "dots upside down turn 2": ("320x240", AREA, Picture(), 2),
}
CASES |= {name: (size, area, picture) for name, (size, area, picture, _) in TURNED.items()}
TURNS = {name: turns for name, (*_, turns) in TURNED.items()}


def average(start: float, end: float) -> float:
    """Return the level of a part of the test pattern, averaged as light."""
    total = 0.0
    for at in range(int(start), math.ceil(end)):
        weight = min(end, at + 1) - max(start, at)
        total += weight * ((at * 53) % 256 / 255) ** 2.2
    return float(255 * (total / (end - start)) ** (1 / 2.2))


def expected_dots(source: int, area: Any, picture: Picture, turns: int = 0) -> list[float]:
    """Work out the level of each dot of a TV line. `source` is what lies along it."""
    dots = picture_dots(area, picture)
    left = area.x + (area.width - dots) // 2
    out = [0.0] * MODE.width
    for x in range(dots):
        start, end = x * source / dots, (x + 1) * source / dots
        if turns in (2, 3):  # The TV's left edge shows the source's last.
            start, end = source - end, source - start
        out[left + x] = average(start, end)
    return out


def _lanczos2(d: float) -> float:
    x = abs(d)
    if x < 1e-5:
        return 1.0
    if x >= 2.0:
        return 0.0
    px = math.pi * x
    return (math.sin(px) / px) * (math.sin(0.5 * px) / (0.5 * px))


def _row_linear(row: int, source: int) -> float:
    at = max(0, min(source - 1, row))
    return float(((at * 53) % 256 / 255) ** 2.2)


def _vertical_lanczos_ar(y: int, source: int, lines: int) -> float:
    cy = max(0, min(lines - 1, y))
    sy = (cy + 0.5) * source / lines - 0.5
    base = math.floor(sy)
    f = sy - base
    c = [_row_linear(base + offset, source) for offset in (-1, 0, 1, 2)]
    w = [_lanczos2(offset - f) for offset in (-1, 0, 1, 2)]
    val = sum(ci * wi for ci, wi in zip(c, w, strict=True)) / sum(w)
    return max(min(c[1], c[2]), min(max(c[1], c[2]), val))


def _cas_vertical(up: float, mid: float, dn: float, peak: float = 0.24) -> float:
    mn, mx = min(up, mid, dn), max(up, mid, dn)
    amp = math.sqrt(max(0.0, min(1.0, min(mn + 0.06, 1.06 - mx) / max(mx, 0.06))))
    w = amp * (-peak)
    return max(0.0, min(1.0, (mid + w * (up + dn)) / (1.0 + 2.0 * w)))


def expected(width: int, source: int, area: Any, picture: Picture, turns: int = 0) -> list[float]:
    """Work out each TV line's level from the rules in tubeplay/data/crt.slang.

    `source` is what lies down the TV: the game's rows, or its columns when it
    stands upright.
    """
    rows = width // picture.native_width if picture.native_width else 1
    game = source // rows
    tall_signal = game > 300 and not turns % 2
    lines = picture.lines or (-(-game // 2) if tall_signal else game)
    lines = min(lines, area.height)
    top = area.y + (area.height - lines) // 2
    out = [0.0] * 240
    if turns == 0 and picture.scaler is Scaler.SHARP and lines > game:
        for y in range(lines):
            up = _vertical_lanczos_ar(y - 1, source, lines)
            mid = _vertical_lanczos_ar(y, source, lines)
            dn = _vertical_lanczos_ar(y + 1, source, lines)
            out[top + y] = 255 * (_cas_vertical(up, mid, dn) ** (1 / 2.2))
        return out
    for y in range(lines):
        start, end = y * source / lines, (y + 1) * source / lines
        if picture.sharp and lines < game:
            start, end = (rows * int(edge / rows + 0.5005) for edge in (start, end))
        if turns in (1, 2):  # The TV's top line shows the source's last.
            start, end = source - end, source - start
        out[top + y] = average(start, end)
    return out


def pattern_for(name: str) -> str:
    """Return the test core's pattern that shows what a case checks."""
    kind = name.split()[0]
    if kind == "filter":
        return "colors"
    # On its side, the source's columns become the TV's lines.
    return "dots" if (kind == "dots") != bool(TURNS.get(name, 0) % 2) else "rows"


def start(name: str, area: Any, picture: Picture) -> RetroArch:
    folder = BUILD / "shader-check" / name.replace(" ", "-")
    shots = folder / "screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    for old in shots.glob("*.png"):
        old.unlink()
    launch = Launch(
        core=BUILD / "tubeplay_test_libretro.so",
        content=None,
        mode=MODE,
        area=area,
        picture=picture,
        monitor=1,
        saves=folder / "saves",
        states=folder / "states",
        bios=folder / "bios",
        extra={"audio_enable": "false", "video_gpu_screenshot": "true"},
    )
    return RetroArch(launch, folder)


def picture_from(game: RetroArch, name: str) -> Any:
    shots = game.log.parent / "screenshots"
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline and game.process.poll() is None:
        for path in shots.glob("*.png"):
            try:
                return GdkPixbuf.Pixbuf.new_from_file(str(path))
            except Exception:  # noqa: S110 - the file is still being written
                pass
        game.command("SCREENSHOT")
        time.sleep(0.4)
    print(f"BAD {name}: no picture, exit {game.process.poll()}, {list(game.problems())}")
    return None


def change_live(game: RetroArch, area: Any, picture: Picture) -> None:
    """Resize the picture of a running game, and forget its older screenshots."""
    picture_from(game, "before the change")
    game.place(area, picture)
    time.sleep(1)
    for old in (game.folder / "screenshots").glob("*.png"):
        old.unlink()


def check_filter(name: str, row: bytes, step: int) -> bool:
    size, area, picture = CASES[name]
    columns = int(size.split("x")[0])
    line = [
        ((x * 53) % 256 / 255, (x * 97 + 31) % 256 / 255, (x * 151 + 77) % 256 / 255)
        for x in range(columns)
    ]
    dots = picture_dots(area, picture)
    left = area.x + (area.width - dots) // 2
    want = [(0.0, 0.0, 0.0)] * MODE.width
    want[left : left + dots] = filtered_line(picture.filter, line, dots)
    worst = max(
        abs(row[x * step + part] - 255 * want[x][part])
        for x in range(MODE.width)
        for part in range(3)
    )
    print(f"{'ok ' if worst <= 1.5 else 'BAD'} {name}: worst error {worst:.2f}", flush=True)
    return worst <= 1.5


def check(name: str, game: RetroArch) -> bool:
    size, area, picture = CASES[name]
    image = picture_from(game, name)
    if image is None:
        return False
    data, stride, step = image.get_pixels(), image.get_rowstride(), image.get_n_channels()
    if (image.get_width(), image.get_height()) != (2560, 240):
        print(f"BAD {name}: the output is {image.get_width()}x{image.get_height()}")
        return False
    if name.startswith("filter"):
        return check_filter(name, data[120 * stride : 120 * stride + 2560 * step], step)
    row = data[120 * stride : 120 * stride + 2560 * step : step]
    columns, lines = map(int, size.split("x"))
    turns = TURNS.get(name, 0)
    across, down = (lines, columns) if turns % 2 else (columns, lines)
    if picture.scaler is Scaler.FSR:
        got = [data[y * stride + 1280 * step] for y in range(240)]
        top = area.y + (area.height - picture.lines) // 2
        bars_black = all(v == 0 for v in got[:top] + got[top + picture.lines :])
        active = got[top : top + picture.lines]
        box = expected(columns, down, area, replace(picture, scaler=Scaler.BOX), turns)
        box_active = box[top : top + picture.lines]
        differs = any(abs(a - b) > 5 for a, b in zip(active, box_active, strict=True))
        no_errs = not any(
            "[ERROR]" in line and "Slang" in line for line in game.log_text().splitlines()
        )
        lit = [x for x, level in enumerate(row) if level]
        share = (lit[-1] - lit[0] + 1) / area.width if lit else 0.0
        good = bars_black and differs and no_errs and abs(share - picture.width_share) < 0.002
        status = "ok " if good else "BAD"
        print(
            f"{status} {name}: bars={bars_black}, differs={differs}, width {share:.3f}",
            flush=True,
        )
        return good
    if name.startswith("dots"):
        got, want = list(row), expected_dots(across, area, picture, turns)
    else:
        got = [data[y * stride + 1280 * step] for y in range(240)]
        want = expected(columns, down, area, picture, turns)
    worst = max(abs(a - b) for a, b in zip(got, want, strict=True))
    lit = [x for x, level in enumerate(row) if level]
    share = (lit[-1] - lit[0] + 1) / area.width if lit else 0.0
    # The first column of the dots is black, so their width does not show.
    good = worst <= 1.5 and (name.startswith("dots") or abs(share - picture.width_share) < 0.002)
    print(
        f"{'ok ' if good else 'BAD'} {name}: worst error {worst:.2f}, width {share:.3f}",
        flush=True,
    )
    return good


def main() -> None:
    names = [name for name in CASES if len(sys.argv) < 2 or sys.argv[1] in name]
    good = True
    # A few at a time: enough to be quick, few enough to leave the GPU alone.
    for at in range(0, len(names), 4):
        running: dict[str, RetroArch] = {}
        try:
            for name in names[at : at + 4]:
                size, area, picture = CASES[name]
                os.environ["TUBEPLAY_TEST"] = f"{size}@60:{pattern_for(name)}"
                os.environ["TUBEPLAY_TEST_TURNS"] = str(TURNS.get(name, 0))
                live = name.endswith("live")
                running[name] = start(name, AREA if live else area, Picture() if live else picture)
            for name, game in running.items():
                if name.endswith("live"):
                    change_live(game, *CASES[name][1:])
                good &= check(name, game)
        finally:
            for game in running.values():
                game.process.terminate()
            for game in running.values():
                game.stop(3)
    raise SystemExit(0 if good else 1)


if __name__ == "__main__":
    main()

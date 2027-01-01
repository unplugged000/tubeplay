"""Where a game's picture goes inside a CRT mode, as shader parameters."""

from dataclasses import dataclass

from tubeplay.base.settings import Filter, Handheld, PictureArea, Scaler

TV_ASPECT = 4 / 3
# A game line is one TV line, and 240 of them fill the height of a 4:3 screen.
TV_LINES = 240
# A vertical arcade game stands upright: a 3:4 screen as tall as the TV's.
UPRIGHT_SHARE = (3 / 4) / TV_ASPECT


@dataclass(frozen=True)
class Area:
    """The picture area in dots and lines of one CRT mode."""

    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class Picture:
    """The picture inside the area. Zero lines means as many as the game has."""

    width_share: float = 1.0
    lines: int = 0
    # Merge a few whole lines when the game has too many, instead of blending all.
    sharp: bool = False
    # The width a core delivers at 1x, if it can render in a higher resolution.
    native_width: int = 0
    filter: Filter = Filter.OFF
    scaler: Scaler = Scaler.BOX


def place_area(area: PictureArea, width: int, lines: int) -> Area:
    dots = round(width * area.width / 100)
    height = min(area.height, lines)
    return Area(
        x=(width - dots) // 2 + round(area.shift_x * width / 1000),
        y=(lines - height) // 2 + area.shift_y,
        width=dots,
        height=height,
    )


def handheld_picture(mode: Handheld, dots: int, rows: int, area_lines: int) -> Picture:
    """Return the picture for a handheld with a square-pixel screen."""
    aspect = dots / rows
    if mode is Handheld.STRETCHED:
        return Picture(1.0, area_lines)
    if mode is Handheld.FULL:
        if aspect >= TV_ASPECT:
            return Picture(1.0, round(area_lines * TV_ASPECT / aspect))
        return Picture(aspect / TV_ASPECT, area_lines)
    return Picture(aspect / TV_ASPECT * rows / TV_LINES)


def picture_dots(area: Area, picture: Picture) -> int:
    """Return how many dots of a TV line the picture covers, as crt.slang does."""
    return int(area.width * round(picture.width_share, 4) + 0.5)


def fsr_size(area: Area, picture: Picture) -> tuple[int, int]:
    """Return FSR's square-pixel size. It has the TV's lines, so crt.slang only places it."""
    lines = min(picture.lines, area.height)
    dots = max(1, round(area.height * TV_ASPECT * round(picture.width_share, 4)))
    return dots, lines


def shader_parameters(area: Area, picture: Picture) -> dict[str, str]:
    return {
        "TP_AREA_X": str(area.x),
        "TP_AREA_Y": str(area.y),
        "TP_AREA_W": str(area.width),
        "TP_AREA_H": str(area.height),
        "TP_WIDTH": f"{picture.width_share:.4f}",
        "TP_LINES": str(picture.lines),
        "TP_SHARP": str(int(picture.sharp)),
        "TP_NATIVE_W": str(picture.native_width),
    }

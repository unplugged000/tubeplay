"""The buttons of a controller, as small pictures inside a line of text.

The letters on the buttons differ from controller to controller, and tubeplay
goes by position. So a face button is a diamond of four buttons with that one
lit. The others are keys with their name on them.

A text holds a button as one character, from the part of Unicode that is free
for private use: f"{CONFIRM} Keep". `draw` puts the picture in its place.
"""

from typing import Protocol

from tubeplay.screens.palettes import Colour, Palette

SOUTH, EAST, WEST, NORTH = "\ue000", "\ue001", "\ue002", "\ue003"
SIDES = "\ue004"  # Left and Right of the direction buttons.
SELECT, L, R, R2 = "\ue005", "\ue006", "\ue007", "\ue008"
# What the face buttons do in the TV browser and in the in-game menu. See `_ROLES` in tv.py.
CONFIRM, BACK, EMULATOR, FAVORITE = EAST, SOUTH, WEST, NORTH

# Where each button of the diamond stands: its left edge and its top.
_DIAMOND = {NORTH: (3, 0), WEST: (0, 3), EAST: (6, 3), SOUTH: (3, 6)}
_KEYS = {SELECT: "SELECT", L: "L", R: "R", R2: "R2"}
# The width and the height of a diamond. A picture begins one line above its text.
SIZE = 9
_HEART = (".##.##.", "#######", "#######", ".#####.", "..###..", "...#...")
HEART_WIDTH = len(_HEART[0])


class Surface(Protocol):
    """What is drawn on: the `Canvas` of ingame.py, or the `Screen` of tv.py."""

    def box(self, x: int, y: int, width: int, height: int, colour: Colour, /) -> None: ...

    def text(self, x: int, y: int, text: str, colour: Colour, letter: int, /) -> None: ...


def _wide(char: str, letter: int) -> int:
    if char in _KEYS:
        return len(_KEYS[char]) * letter + 4
    return SIZE if char in _DIAMOND or char == SIDES else letter


def width(text: str, letter: int = 8) -> int:
    """Return how wide a text is whose letters are `letter` wide."""
    return sum(_wide(char, letter) for char in text)


def clip(text: str, room: int, letter: int = 8) -> str:
    """Return as much of a text as fits."""
    while width(text, letter) > room:
        text = text[:-1]
    return text


def draw(
    on: Surface, x: int, y: int, text: str, colour: Colour, palette: Palette, letter: int = 8
) -> None:
    """Write a text with the pictures of its buttons."""
    words = ""
    for char in text:
        if char not in _KEYS and char not in _DIAMOND and char != SIDES:
            words += char
            continue
        if words:
            on.text(x, y, words, colour, letter)
            x, words = x + width(words, letter), ""
        if char in _KEYS:
            _draw_key(on, x, y, _KEYS[char], palette, letter)
        else:
            _draw_round(on, x, y - 1, char, palette)
        x += _wide(char, letter)
    if words:
        on.text(x, y, words, colour, letter)


def _draw_key(on: Surface, x: int, y: int, name: str, palette: Palette, letter: int) -> None:
    """Draw a key with round corners, and its name in the color of the background."""
    wide = len(name) * letter + 3
    on.box(x + 1, y - 1, wide - 2, SIZE, palette.dim)
    on.box(x, y, wide, SIZE - 2, palette.dim)
    on.text(x + 2, y, name, palette.background, letter)


def _draw_round(on: Surface, x: int, y: int, char: str, palette: Palette) -> None:
    """Draw the diamond of face buttons, or the cross of the direction buttons."""
    if char == SIDES:
        on.box(x + 3, y, 3, SIZE, palette.dim)
        on.box(x, y + 3, SIZE, 3, palette.dim)
        on.box(x, y + 3, 3, 3, palette.bright)
        on.box(x + 6, y + 3, 3, 3, palette.bright)
        return
    for button, (left, top) in _DIAMOND.items():
        if button == char:
            on.box(x + left, y + top, 3, 3, palette.bright)
            continue
        # Without its corners, and so rounder and smaller than the lit one.
        on.box(x + left + 1, y + top, 1, 3, palette.dim)
        on.box(x + left, y + top + 1, 3, 1, palette.dim)


def draw_heart(on: Surface, x: int, y: int, colour: Colour) -> None:
    """Draw the mark of a favorite. It is as high as a capital letter."""
    for line, row in enumerate(_HEART):
        left = row.index("#")
        for part in row.strip(".").split("."):
            on.box(x + left, y + line, len(part), 1, colour)
            left += len(part) + 1

"""The buttons of a controller, as small pictures inside a line of text.

The letters on the buttons differ from controller to controller, and tubeplay
goes by position. So a face button is a diamond of four buttons with that one
lit. The others are keys with their name on them.

A text holds a button as one character, from the part of Unicode that is free
for private use: f"{CONFIRM} Keep". `Scene.line` in draw.py puts the picture in its place.
"""

SOUTH, EAST, WEST, NORTH = "\ue000", "\ue001", "\ue002", "\ue003"
SIDES = "\ue004"  # Left and Right of the direction buttons.
SELECT, L, R, R2 = "\ue005", "\ue006", "\ue007", "\ue008"
# What the face buttons do in the TV browser and in the in-game menu. See window.py.
CONFIRM, BACK, EMULATOR, FAVORITE = EAST, SOUTH, WEST, NORTH

# Where each button of the diamond stands: its left edge and its top.
DIAMOND = {NORTH: (3, 0), WEST: (0, 3), EAST: (6, 3), SOUTH: (3, 6)}
KEYS = {SELECT: "SELECT", L: "L", R: "R", R2: "R2"}
# The width and the height of a diamond. A picture begins one line above its text.
SIZE = 9
HEART = (".##.##.", "#######", "#######", ".#####.", "..###..", "...#...")
HEART_WIDTH = len(HEART[0])


def width(text: str, letter: int = 8) -> int:
    """Return how wide a text is whose letters are `letter` wide."""
    return sum(
        len(KEYS[char]) * letter + 4
        if char in KEYS
        else (SIZE if char in DIAMOND or char == SIDES else letter)
        for char in text
    )


def clip(text: str, room: int, letter: int = 8) -> str:
    """Return as much of a text as fits."""
    while width(text, letter) > room:
        text = text[:-1]
    return text

"""Compare one end-to-end test played with two versions: what the player saw, and what other
programs were told. For a change that is meant to change nothing: `./check --e2e --against`.
"""

import difflib
import json
from pathlib import Path
from typing import Any

# What each channel tells. Channels do not wait for each other, so each keeps its own order.
CHANNELS = {
    "the TV and GNOME": ("helper", "gnome", "loan"),
    "the sound": ("wpctl", "pw-metadata"),
    "the game": ("game",),
    "the priority of the game": ("rtkit",),
    "the PC app": ("says",),
    "the screen": ("shot",),
    "the controller": ("rumble",),
}
# So much of 255 may differ in a picture. Nobody can see that.
SAME_COLOUR = 2
# How many lines to show of each difference.
LINES = 28


def _same_pictures(before: Path, now: Path, one: list[Any], two: list[Any]) -> None:
    """Give pictures that nobody can tell apart the same number."""
    from PIL import Image, ImageChops  # Only a comparison needs it.

    numbers = {event[2]: event for event in one if event[1] == "shot"}
    for event in two:
        twin = numbers.get(event[2]) if event[1] == "shot" else None
        if twin is None or twin[3:] == event[3:]:
            continue
        pictures = [Image.open(f / f"{event[2]}.png").convert("RGB") for f in (before, now)]
        if pictures[0].size == pictures[1].size:
            most = ImageChops.difference(pictures[0], pictures[1]).getextrema()
            if max(high for _, high in most) <= SAME_COLOUR:  # type: ignore[misc]
                event[3:] = twin[3:]


def _channel(trace: list[list[Any]], kinds: tuple[str, ...]) -> list[str]:
    """Return the events of a channel without their times, as lines of text."""
    lines: list[str] = []
    for _, *event in trace:
        if event[0] in kinds:
            lines += json.dumps(event, indent=1, sort_keys=True).splitlines()
    return lines


def differences(before: Path, now: Path) -> list[str]:
    one, two = (json.loads((folder / "trace.json").read_text()) for folder in (before, now))
    _same_pictures(before, now, one["trace"], two["trace"])
    pairs = {
        name: (_channel(one["trace"], kinds), _channel(two["trace"], kinds))
        for name, kinds in CHANNELS.items()
    }
    for name in sorted(one["files"].keys() | two["files"].keys()):
        texts = [json.dumps(each["files"].get(name), indent=1).splitlines() for each in (one, two)]
        pairs[f"the file {name}"] = texts[0], texts[1]
    found = []
    for name, (old, new) in pairs.items():
        if old != new:
            lines = list(difflib.unified_diff(old, new, lineterm="", n=1))[2 : 2 + LINES]
            found += [f"{name} differs", *("  " + line[:220] for line in lines)]
    return found

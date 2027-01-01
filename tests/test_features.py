"""docs/features.md has a line for each setting, menu entry and command, and for no other."""

import inspect
import re
from dataclasses import fields
from pathlib import Path

from tubeplay import __main__ as command_line
from tubeplay.base.settings import Settings
from tubeplay.screens.ingame import InGameMenu

FEATURES = Path(__file__).parent.parent / "docs/features.md"


def test_every_feature_has_a_line() -> None:
    names = {field.name for field in fields(Settings)}
    # From the source, because most entries depend on the game.
    menu = inspect.getsource(vars(InGameMenu)["main_items"].fget)
    names |= set(re.findall(r'\("([^"]+)", ', menu))
    names |= set(re.findall(r"^python3 -m (tubeplay \w+)", command_line.__doc__ or "", re.M))

    lines = re.findall(r"<!-- (.+) -->$", FEATURES.read_text(), re.M)
    listed = {name for line in lines for name in line.split(", ")}
    assert listed == names, (
        f"docs/features.md: no line for {sorted(names - listed)}, "
        f"and nothing in the code for {sorted(listed - names)}. "
        "Say what a new feature does for players, and name it in a comment on that line."
    )

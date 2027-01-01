"""Keeps the player's own files safe from everything that uses the tests.

pytest gives each test files of its own (conftest.py). But a script can use the stand-ins
without pytest, and a button that they press then changes the player's real settings.
"""

import os
import sys
from pathlib import Path

_OWN = tuple(
    str(Path.home() / folder / "tubeplay") for folder in (".config", ".local/share", ".local/state")
)
_CHANGES = {
    "os.link",
    "os.mkdir",
    "os.remove",
    "os.rename",
    "os.rmdir",
    "os.symlink",
    "os.truncate",
}


def _spare_the_players_files(event: str, arguments: tuple[object, ...]) -> None:
    """Refuse to change them. Nothing can undo an audit hook, and it holds for every thread."""
    if event == "open":
        flags = arguments[2]
        if not isinstance(flags, int) or not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            return
    elif event not in _CHANGES:
        return
    for name in arguments[:2]:
        if isinstance(name, str | bytes | os.PathLike):
            path = os.path.abspath(os.fsdecode(name))  # noqa: PTH100 - it opens nothing
            if any(path == own or path.startswith(own + "/") for own in _OWN):
                raise PermissionError(f"a test tried to change the player's own {path}")


sys.addaudithook(_spare_the_players_files)

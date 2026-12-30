"""Open a recomp in a window on the PC, where the player changes its own settings.

Those settings are made for a mouse and a keyboard. On the TV, a controller can get into
them and not out again. The game uses the same folder as on the TV, so what the player
changes here holds there as well. Only the settings that tubeplay always writes differ:
see `File` in recomps.py.
"""

import os
import subprocess
import time
from pathlib import Path

from tubeplay.games import recomps
from tubeplay.games.originals import Found
from tubeplay.games.recomps import Recomp, RecompError

# A game that ends with an error this soon did not start. Later, some crash while closing.
TOO_SOON = 5.0


def can_open(recomp: Recomp, found: Found | None) -> bool:
    """Return whether the game has settings of its own, and can start at once."""
    return bool(recomp.menu_key) and found is not None and recomps.installed(recomp)


def play(recomp: Recomp, found: Found, saves: Path) -> None:
    """Run the game until the player closes it. Raises RecompError or OSError."""
    place = recomps.prepare(recomp, found, saves, lambda _: None, on_pc=True)
    arguments = recomp.pc_arguments or recomp.arguments
    command = [str(place.program), *(place.fill(part, recomp) for part in arguments)]
    started = time.monotonic()
    game = subprocess.Popen(
        command,
        cwd=place.fill(recomp.folder, recomp),
        env=dict(os.environ) | recomps.environment(recomp, place, on_pc=True),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # It goes on when the PC app is closed.
        start_new_session=True,
    )
    failed = game.wait() != 0 and time.monotonic() < started + TOO_SOON
    recomps.share_files(recomp, saves)
    if failed:
        raise RecompError("it stopped by itself")

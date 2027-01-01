"""Follow changes in tubeplay's own code while it runs. For its developers.

Off, unless "Follow code changes" is on in the PC app. Then new code

- in the game list ends the session and starts it again. The TV goes dark
  meanwhile;
- during a game replaces the in-game menu, also while it is open. The game goes on;
- is there after Relaunch, which then starts the game from a new session.

An edit is seldom one step, and half of one could end a game. So the files have
to be left alone for a moment, and then another Python has to load them and to
draw the in-game menu, before this program takes them.
"""

import importlib
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from tubeplay.base import paths
from tubeplay.games.cheats import Cheat
from tubeplay.games.library import Game
from tubeplay.games.systems import BY_FOLDER

PACKAGE = paths.PROJECT / "tubeplay"
# How long the files have to stay as they are, and how often to look, in seconds.
SETTLED, LOOK_EVERY = 1.0, 0.5
# The game that a new session starts with, by its key.
FIRST_GAME = "TUBEPLAY_FIRST_GAME"
# What the in-game menu consists of, in the order in which the parts need each other.
_MENU = ("font", "palettes", "icons", "draw", "pages", "menu", "tv")

# Name, time and size of each file.
type Version = tuple[tuple[str, int, int], ...]


def version_of(folder: Path) -> Version:
    """Return what tells one version of the code from another."""
    found = []
    for path in sorted(folder.rglob("*.py")):
        try:
            now = path.stat()
        except OSError:
            continue  # An editor is replacing it.
        found.append((str(path), now.st_mtime_ns, now.st_size))
    return tuple(found)


# As early as possible: a change after this is news.
_STARTED = version_of(PACKAGE)


def _try() -> subprocess.Popen[bytes]:
    """Try the code on the disk in a program of its own. Its errors go to the log."""
    return subprocess.Popen(
        [sys.executable, "-m", "tubeplay.screens.live"],
        cwd=paths.PROJECT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    )


class Code:
    """Knows when there is new code that can run."""

    def __init__(
        self,
        folder: Path = PACKAGE,
        running: Version = _STARTED,
        clock: Callable[[], float] = time.monotonic,
        attempt: Callable[[], subprocess.Popen[bytes]] = _try,
    ) -> None:
        self.folder, self.running = folder, running
        self.clock, self.attempt = clock, attempt
        self.found, self.since, self.next_look = running, clock(), 0.0
        self.trial: subprocess.Popen[bytes] | None = None
        self.good: bool | None = None  # None: not tried yet.

    def ready(self) -> Version | None:
        """Return the new version once it has proved that it runs. This never waits."""
        now = self.clock()
        if now >= self.next_look:
            self.next_look = now + LOOK_EVERY
            self._look(now)
        return self.found if self.good and self.found != self.running else None

    def _look(self, now: float) -> None:
        found = version_of(self.folder)
        if found != self.found:
            self.found, self.since, self.good = found, now, None
            if self.trial is not None:
                self.trial.kill()
                self.trial.wait()
                self.trial = None
        elif self.good is None and found != self.running and now - self.since >= SETTLED:
            if self.trial is None:
                self.trial = self.attempt()
            elif (status := self.trial.poll()) is not None:
                self.good, self.trial = status == 0, None


def draw_menus() -> None:
    """Draw every list of the in-game menu once, for an error to show up here."""
    from tubeplay.screens import draw, menu, palettes

    nothing = Path("/nonexistent")
    session: Any = SimpleNamespace(
        library=SimpleNamespace(states=lambda _: nothing, discs=lambda _: []),
        cheats=[Cheat("Cheat", "code")],
        cheats_on=[],
        core_title="Core",
        thumbnail_aspect=lambda _: 4 / 3,
        handheld_unscaled_reason=lambda _: "",
        cable_filter_on=lambda: False,
    )
    running: Any = SimpleNamespace(disc=lambda: (0, 2), live_options=nothing)
    app: Any = SimpleNamespace(sound=lambda: ("100%", "On"), turn_volume=None, mute=None, keep=None)
    # No overlay, and nobody who does what the menu asks for: no button is pressed here.
    rest: Any = [None, app, *[lambda **_: None] * 4]
    game = Game(BY_FOLDER["nintendo_gb"], Path("Game.gb"), "Game")
    shown = menu.Menu(session, game, running, *rest)
    for row in shown.build("main").rows:
        shown.pages.restart()
        if row.open is not None:
            shown.pages.open(row.open)
        scene = draw.menu(shown.pages, next(iter(palettes.PALETTES.values())), 9)
        draw.pixels(scene)


def reload_menu() -> Callable[[], None]:
    """Replace the code of the in-game menu in this program. Return the way back.

    A function that runs already goes on as it was, and finds the new code in
    everything that it calls from then on. If the new code fails, all is as before.
    """
    modules = [importlib.import_module(f"tubeplay.screens.{name}") for name in _MENU]
    before = [dict(vars(module)) for module in modules]

    def undo() -> None:
        for module, old in zip(modules, before, strict=True):
            now = vars(module)
            now.update(old)
            for name in now.keys() - old.keys():
                del now[name]

    try:
        for module in modules:
            importlib.reload(module)
        draw_menus()
    except Exception:
        undo()
        raise
    return undo


def start_again(first: str) -> None:
    """Become a new session, and start a game right away unless `first` is empty.

    The TV has to be off. The PC app notices nothing but the news: the
    program keeps its number and its pipes.
    """
    os.environ[FIRST_GAME] = first
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(sys.executable, sys.orig_argv)  # noqa: S606 - this very command


if __name__ == "__main__":
    importlib.import_module("tubeplay.screens.tv")
    draw_menus()

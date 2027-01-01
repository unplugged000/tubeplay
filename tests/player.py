"""A player in front of the TV, and stand-ins for a game that runs.

Everything above them is the real code: the lists, the session, and the loop of tv.py.
"""

import struct
from collections.abc import Callable, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tubeplay.base import paths, sdl, settings
from tubeplay.base.settings import Settings
from tubeplay.base.timing import GameTiming, make_mode
from tubeplay.games import states
from tubeplay.games.cheats import Cheat
from tubeplay.games.library import Game, Library
from tubeplay.games.systems import BY_FOLDER
from tubeplay.play.overlay import CAPTURE_BYTES, HEADER_SIZE, MENU_BYTES, Overlay
from tubeplay.play.session import Session
from tubeplay.screens import tv
from tubeplay.screens.browser import Browser
from tubeplay.screens.draw import Scene
from tubeplay.screens.menu import Menu
from tubeplay.screens.pages import Level, Page, Pages, Row
from tubeplay.screens.saver import Saver
from tubeplay.screens.window import Action

GAME = Game(BY_FOLDER["nintendo_snes"], Path("Game.sfc"), "Game")
LONG = "The Game With A Name That Does Not Fit (Europe)"


class Player:
    """Presses buttons in a stack of lists, and reads the list on the screen."""

    def __init__(self, pages: Pages) -> None:
        self.pages = pages

    def press(self, *actions: Action) -> None:
        for action in actions:
            self.pages.press(action)

    @property
    def page(self) -> Page:
        return self.pages.now()[0]

    @property
    def level(self) -> Level:
        return self.pages.now()[1]

    @property
    def row(self) -> Row:
        row = self.pages.selected
        assert row is not None
        return row

    @property
    def title(self) -> str:
        return self.page.title

    @property
    def labels(self) -> list[str]:
        return [row.label for row in self.page.rows]

    @property
    def values(self) -> dict[str, str]:
        return {row.label: row.value for row in self.page.rows}

    def to(self, label: str) -> None:
        """Move down to a row."""
        for _ in self.page.rows:
            if self.row.label == label:
                return
            self.press(Action.DOWN)
        raise AssertionError(f"no {label} in {self.labels}")

    def go(self, *labels: str) -> None:
        """Move down to each row, and press the button that confirms."""
        for label in labels:
            self.to(label)
            self.press(Action.CONFIRM)


def words(scene: Scene) -> list[tuple[float, float, str]]:
    """Return the texts of a picture, with their places."""
    return [(part[1], part[2], part[3]) for part in scene.parts if part[0] == "text"]


class App:
    """The rest of the TV browser, as far as its lists ask it for something."""

    def __init__(self) -> None:
        self.did: list[object] = []
        self.volume = ""  # Empty while the PC plays the sound.

    def keep(self, update: Callable[[Settings], Settings] | None = None, **values: Any) -> None:
        settings.change(update, **values)

    def play(self, game: Game) -> None:
        self.did.append(game.title)

    def open_tuner(self) -> None:
        self.did.append("tuner")

    def exit(self) -> None:
        self.did.append("exit")

    def turn_volume(self, step: int) -> None:
        self.did.append(("volume", step))

    def mute(self, step: int) -> None:
        self.did.append(("mute", step))

    def sound(self) -> tuple[str, str] | None:
        return (self.volume, "On") if self.volume else None


class BrowserPlayer(Player):
    """A player in the TV browser of a Library."""

    def __init__(self, root: Path) -> None:
        self.app, self.library = App(), Library(root)
        self.browser = Browser(self.library, self.app)
        super().__init__(self.browser.pages)


class Running:
    """A game in RetroArch."""

    def __init__(self, folder: Path, drive: tuple[int, int] | None = None) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.folder, self.drive = folder, drive
        self.live_options, self.live_choices = folder / "options.txt", folder / "choices.txt"
        self.launch = SimpleNamespace(mode=make_mode(GameTiming(60, 224)), lease=None)
        self.did: list[str] = []
        self.process, self.returncode = self, None
        self.saves = True

    def poll(self) -> int | None:
        return self.returncode

    def disc(self) -> tuple[int, int] | None:
        return self.drive

    def pause(self) -> None:
        self.did.append("pause")

    def resume(self, *, reset: bool = False) -> None:
        self.did.append("reset" if reset else "resume")

    def stop(self, _timeout: float = 5) -> None:
        self.did.append("stop")

    def save_state(self, slot: int) -> None:
        self.did.append(f"save {slot}")
        if self.saves:
            self.folder.mkdir(parents=True, exist_ok=True)
            states.state_path(self.folder, GAME.name, slot).write_text("a state")

    def load_state(self, slot: int) -> None:
        self.did.append(f"load {slot}")

    def set_cheats(self, codes: Sequence[str]) -> None:
        self.did.append(f"cheats {' '.join(codes)}".rstrip())

    def cable_filter(self) -> str:
        return ""

    def lease_status(self) -> str:
        return "shown"

    def place(self, *_: object) -> None:
        """Do nothing."""


def session_with(root: Path, game: Game, running: Any, *cheats: Cheat) -> Session:
    """Return a session with a game that runs."""
    (root / "roms").mkdir(parents=True, exist_ok=True)
    settings.change(library=str(root))
    session = Session(tv.WindowOutput())
    session.game, session.playing = running, game
    session.cheats, session.core_title = list(cheats), "A Core"
    session.overlay = Overlay(root / "overlay.bin")
    return session


def capture(overlay: Overlay, colour: tuple[int, int, int]) -> bytes:
    """Do what tvoverlay.c does with a request for a picture of the game."""
    (asked,) = struct.unpack_from("<I", overlay._mem, 28)
    picture = bytes((*colour, 255)) * (CAPTURE_BYTES // 4)
    start = HEADER_SIZE + MENU_BYTES
    overlay._mem[start : start + CAPTURE_BYTES] = picture
    struct.pack_into("<I", overlay._mem, 32, asked)
    return picture


class MenuPlayer(Player):
    """A player in the in-game menu."""

    def __init__(
        self,
        root: Path,
        *cheats: Cheat,
        game: Game = GAME,
        drive: tuple[int, int] | None = None,
        running: Any = None,
    ) -> None:
        states_dir = Library(root).states(game.system)
        given: Any = Running(states_dir, drive)
        self.running = given if running is None else running
        self.session = session_with(root, game, self.running, *cheats)
        assert self.session.overlay is not None
        self.overlay, self.app = self.session.overlay, App()
        self.did: list[str] = []  # What the menu asked the loop for.
        self.menu = Menu(
            self.session,
            game,
            self.running,
            self.overlay,
            self.app,
            resume=lambda *, reset=False: self.did.append("reset" if reset else "resume"),
            close=lambda again: self.did.append("relaunch" if again else "close"),
            draw=lambda: self.did.append("draw"),
            hands=SimpleNamespace(
                let_go=lambda: self.did.append("let go"), forget=lambda: self.did.append("forget")
            ),
        )
        super().__init__(self.menu.pages)
        self.menu.open()


# --- The loop ---


class Clock:
    """The time, which passes only when a test says so."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    monotonic = __call__

    def sleep(self, seconds: float) -> None:
        self.now += seconds


# In a step of a script: a controller that was in use goes away.
LOST = "lost"
type Step = tuple[float, Sequence[Action | str]]


class Script:
    """The controllers: each wait takes the next step, after which the session ends.

    A step is the seconds that pass before it, and the buttons.
    """

    def __init__(self, clock: Clock, steps: Sequence[Step]) -> None:
        self.clock, self.steps, self.app = clock, list(steps), None
        self.held: Action | None = None
        self.touched = self.lost_pad = self.window_changed = self.on_setting = False
        self.pads: list[object] = []
        self.waits: list[float] = []
        self.limits: list[int] = []  # For the rumble.
        self.reloads = 0
        self.log: list[str] = []
        self.client = self
        self.end: Callable[[], None] = lambda: None

    def rumble(self, percent: int) -> None:
        self.limits.append(percent)

    def reload(self) -> None:
        self.reloads += 1

    def wait(self, seconds: float) -> tuple[list[Action], bool]:
        self.touched = self.lost_pad = False
        if not seconds:
            return [], False  # While a thread works.
        self.waits.append(seconds)
        if not self.steps:
            self.end()
            return [], False
        passed, events = self.steps.pop(0)
        self.clock.now += passed
        actions = [event for event in events if isinstance(event, Action)]
        self.touched, self.lost_pad = bool(actions), LOST in events
        return actions, False

    def let_go(self) -> None:
        self.log.append("let go")

    def forget(self) -> None:
        self.touched = False


class Shown:
    """The TV browser's window. It keeps the pictures."""

    def __init__(self) -> None:
        self.pictures: list[Scene] = []

    def size(self) -> tuple[int, int]:
        return 2560, 240

    def show(self, scene: Scene, *_: object) -> None:
        self.pictures.append(scene)

    def close(self) -> None:
        """Do nothing."""


class Loop:
    """The loop of tv.py with a session, a window and a script of buttons."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        session: Session,
        steps: Sequence[Step] = (),
        clock: Clock | None = None,
    ) -> None:
        self.clock, self.window = clock or Clock(), Shown()
        self.inputs = Script(self.clock, steps)
        self.reports: list[dict[str, object]] = []
        self.overlaid: list[bytes] = []
        self.commands: list[str] = []
        monkeypatch.setattr(sdl, "load", lambda: None)
        monkeypatch.setattr(tv, "time", self.clock)
        monkeypatch.setattr(tv, "Window", lambda *_, **__: self.window)
        monkeypatch.setattr(tv, "Inputs", lambda _: self.inputs)
        monkeypatch.setattr(
            tv, "report", lambda state, **more: self.reports.append({"state": state, **more})
        )
        commands: Any = SimpleNamespace(read=self._read)
        self.app = tv.TvApp(session, commands, windowed=True)
        self.app.saver = Saver(self.clock)
        self.inputs.end = lambda: setattr(self.app, "stopping", True)
        overlay = session.overlay
        if overlay is not None:
            show = overlay.show

            def keep(frame: bytes) -> None:
                self.overlaid.append(frame)
                show(frame)

            monkeypatch.setattr(overlay, "show", keep)

    def _read(self) -> list[str]:
        commands, self.commands = self.commands, []
        return commands

    @property
    def titles(self) -> list[str]:
        """Return the first text of each picture in the window."""
        return [words(scene)[0][2] for scene in self.window.pictures]


def loop_in_a_game(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    steps: Sequence[Step],
    *cheats: Cheat,
    drive: tuple[int, int] | None = None,
    running: Any = None,
) -> tuple[Loop, Any]:
    """Play the steps while a game runs. Return the loop, and the game."""
    monkeypatch.setattr(paths, "CORE_OPTIONS", root / "core-options")
    running = running or Running(Library(root).states(GAME.system), drive)
    session = session_with(root, GAME, running, *cheats)
    monkeypatch.setattr(session, "finish", lambda _game: setattr(session, "game", None))
    loop = Loop(monkeypatch, session, steps)
    loop.inputs.log = running.did  # In one list, for their order.
    assert session.overlay is not None
    loop.app.menu = loop.app._make_menu(GAME, running, session.overlay)
    while not loop.app.stopping and session.game is not None:
        loop.app.turn()
    return loop, running

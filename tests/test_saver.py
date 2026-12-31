"""The screen saver: when a still picture goes dark, and what brings it back."""

import json
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_tv import LONG, PAD, FakeClient, FakeSdl, Pictures, names
from tubeplay.base import settings
from tubeplay.base.settings import Filter, Settings
from tubeplay.games import recomps
from tubeplay.games.cheats import Cheat
from tubeplay.games.library import Game, Library
from tubeplay.games.records import Lists
from tubeplay.games.systems import BY_FOLDER, RECOMPS, System
from tubeplay.input.evdev import EV_ABS, EV_KEY, Event
from tubeplay.play import session
from tubeplay.play.overlay import MENU_BYTES
from tubeplay.play.stage import Stage
from tubeplay.screens import saver, tv
from tubeplay.screens.browser import Action, Browser
from tubeplay.screens.ingame import CommandKind, InGameMenu, MenuCommand, render_saver
from tubeplay.screens.saver import Saver

BLACK = bytes((0, 0, 0, 255))


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_still_picture_goes_dark_and_a_press_brings_it_back() -> None:
    clock = Clock()
    resting = Saver(3, clock)
    clock.now += 179
    assert not resting.rest()
    assert not resting.touch()  # Nothing to wake. The three minutes start again.
    clock.now += 179
    assert not resting.rest()
    clock.now += 1
    assert resting.rest()
    assert resting.rest()
    assert resting.touch()
    assert not resting.dark
    assert not resting.touch()


def test_never_means_never() -> None:
    clock = Clock()
    resting = Saver(0, clock)
    clock.now += 100_000
    assert not resting.rest()


def test_the_word_moves_and_stays_on_the_screen() -> None:
    clock = Clock()
    resting = Saver(1, clock)
    clock.now += 60
    assert resting.rest()
    places = set()
    for _ in range(200):
        x, y = resting.place()
        assert x >= 16 and x + 8 * len(saver.WORD) <= 320 - 16
        assert y >= 16 and y + 8 <= 240 - 16
        places.add((x, y))
        assert resting.place() == (x, y)  # It stands still between two hops.
        clock.now += saver.HOP_SECONDS
    assert len(places) > 50


def test_the_dark_picture_is_black_but_for_its_word() -> None:
    frame = render_saver((40, 100))
    assert len(frame) == MENU_BYTES
    lit = [at for at in range(0, len(frame), 4) if frame[at : at + 4] != BLACK]
    assert lit
    assert all(40 <= at // 4 % 320 < 40 + 8 * len(saver.WORD) for at in lit)
    assert all(100 <= at // 4 // 320 < 108 for at in lit)
    assert max(frame[lit[0] : lit[0] + 3]) < 128  # Dim: it is not there to light the room.


def test_the_setting_survives_and_rejects_other_numbers(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    assert Settings().screen_saver == 5
    settings.save(Settings(screen_saver=0), path)
    assert settings.load(path).screen_saver == 0
    for bad in (7, True, "10", None, 3.0):
        path.write_text(json.dumps({"screen_saver": bad}))
        assert settings.load(path).screen_saver == 5


def test_a_button_without_a_meaning_still_counts_as_a_press(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tv, "PadClient", FakeClient)
    inputs = tv.Inputs(FakeSdl())
    client: Any = inputs.client
    assert inputs.wait(0.01) == ([], False)
    assert not inputs.touched
    client.events = [(PAD, Event(EV_KEY, 0x13B, 1))]  # Start does nothing in the TV browser.
    assert inputs.wait(1.0) == ([], False)
    assert inputs.touched
    client.events = [(PAD, Event(EV_KEY, 0x13B, 0))]  # Letting go is not a press.
    assert inputs.wait(0.01) == ([], False)
    assert not inputs.touched


# In a step of the script: a controller that was in use goes away.
LOST = "lost"
Step = tuple[float, Sequence[Action | str]]


class Script:
    """Stands in for the controllers: each wait takes one step of the script."""

    held = None
    window_changed = False

    def __init__(self, app: tv.TvApp, clock: Clock, steps: list[Step]) -> None:
        self.app, self.clock, self.steps = app, clock, steps
        self.touched = self.lost_pad = False
        # Where a wait for the menu's buttons is written down, if anywhere.
        self.log: list[str] | None = None
        self.limits: list[int] = []  # For the rumble of the controllers.
        self.client = SimpleNamespace(rumble=self.limits.append)

    def wait(self, _seconds: float) -> tuple[list[Action], bool]:
        self.touched = self.lost_pad = False
        if not self.steps:
            self.app.stopping = True
            return [], False
        passed, events = self.steps.pop(0)
        self.clock.now += passed
        actions = [event for event in events if isinstance(event, Action)]
        self.touched, self.lost_pad = bool(actions), LOST in events
        return actions, False

    def let_go(self, seconds: float) -> None:
        if self.log is not None:
            self.log.append(f"let go, {seconds:g} s at most")

    def forget(self) -> None:
        self.touched = False


def make_app(tmp_path: Path, clock: Clock, steps: list[Step]) -> tv.TvApp:
    (tmp_path / "roms/nintendo_snes").mkdir(parents=True, exist_ok=True)
    (tmp_path / "roms/nintendo_snes/Game.sfc").touch()
    app = tv.TvApp.__new__(tv.TvApp)
    app.session = SimpleNamespace(  # type: ignore[assignment]
        signal_moved=lambda: False, settings=Settings(), in_emulator=lambda game: game
    )
    app.relaunch, app.again, app.menu_code = False, None, None
    app.still = False
    app.commands = SimpleNamespace(read=list)  # type: ignore[assignment]
    app.windowed, app.pattern, app.stopping = True, False, False
    app.pattern_slow, app.tuner, app.volume_due = False, None, None
    app.standing, app.standing_since, app.slid = (), 0.0, 0
    app.menu_standing, app.menu_standing_since, app.menu_slid = (), 0.0, ()
    app.library_stamp, app.next_library_look = (), float("inf")
    app.saver = Saver(1, clock)
    app.browser = Browser(Library(tmp_path), Lists(), save=lambda _: None)
    app.inputs = Script(app, clock, steps)  # type: ignore[assignment]
    return app


def test_the_tv_browser_goes_dark_and_the_first_press_only_wakes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    steps: list[Step] = [
        (0, [Action.DOWN, Action.DOWN]),  # To the system.
        (59, []),
        (2, []),  # A minute has passed.
        (30, []),
        (1, [Action.CONFIRM]),  # Only wakes: the system does not open.
        (1, [Action.CONFIRM]),
    ]
    app = make_app(tmp_path, clock, steps)
    drawn: list[tuple[bool, str]] = []
    monkeypatch.setattr(app, "draw", lambda: drawn.append((app.saver.dark, app.browser.page.title)))
    app.run()
    assert drawn == [
        (False, "tubeplay"),
        (False, "tubeplay"),
        (True, "tubeplay"),
        (False, "tubeplay"),
        (False, "Super Nintendo"),
    ]


def test_a_long_name_slides_while_the_cursor_stands_on_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(tv, "time", SimpleNamespace(monotonic=clock))
    (tmp_path / "roms/nintendo_snes").mkdir(parents=True)
    (tmp_path / f"roms/nintendo_snes/{LONG}.sfc").touch()
    steps: list[Step] = [
        (0, [Action.DOWN, Action.DOWN, Action.CONFIRM, Action.DOWN]),  # To the long name.
        (0.5, []),
        (0.5, []),  # It still stands: no new picture.
        (0.5, []),  # After a second and a half the first character has left.
        (0.05, []),
        (0.1, []),  # And the second.
    ]
    app = make_app(tmp_path, clock, steps)
    screen: Any = Pictures()
    app.screen = screen
    app.run()
    rows = [names(picture)[1] for picture in screen.pictures[1:]]
    assert rows == [LONG[:33] + "..", LONG[1:34] + "..", LONG[2:35] + ".."]
    # The loop looks often enough to slide evenly, and only while a name slides.
    waits: list[float] = []
    app.stopping, app.inputs.steps = False, [(0, [Action.UP]), (0, [])]  # type: ignore[attr-defined]
    wait = app.inputs.wait

    def counted(seconds: float) -> tuple[list[Action], bool]:
        waits.append(seconds)
        return wait(seconds)

    monkeypatch.setattr(app.inputs, "wait", counted)
    app.run()
    assert waits == [0.02, 0.1, 0.1]


class FakeOverlay:
    def __init__(self) -> None:
        self.shown: list[bytes] = []
        self.hidden = 0
        self.wanted: list[int] = []
        self.bumped = 0
        self.limits: list[int] = []  # Not its own: see in_a_game().

    def show(self, frame: bytes) -> None:
        self.shown.append(frame)

    def hide(self) -> None:
        self.hidden += 1

    def request_capture(self) -> int:
        return 1

    def want_disc(self, disc: int) -> None:
        self.wanted.append(disc)

    def bump_options(self) -> None:
        self.bumped += 1

    def capture_ready(self, _token: int) -> bool:
        return False


def in_a_game(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: Clock,
    steps: list[Step],
    drive: tuple[int, int] | None = None,
    cheats: Sequence[Cheat] = (),
    switch: Callable[[Game, Collection[int]], str | None] = lambda *_: None,
    *,
    waits: bool = False,
) -> tuple[bool, list[str], FakeOverlay]:
    """Run the wait for a game with a script. Return its answer, the commands and the overlay.

    `drive` is the disc in the game's drive and the number of its discs. `cheats`
    are the game's, all off, and `switch` is asked to switch them. With `waits`,
    the commands also say when the menu waited for its buttons to be let go.
    """
    app = make_app(tmp_path, clock, steps)
    commands: list[str] = []
    if waits:
        app.inputs.log = commands  # type: ignore[attr-defined]
    ended = SimpleNamespace(poll=lambda: 0 if app.stopping else None)

    def resume(*, reset: bool = False) -> None:
        commands.extend(["PAUSE_TOGGLE", "RESET"] if reset else ["PAUSE_TOGGLE"])

    running = SimpleNamespace(
        process=ended,
        command=commands.append,
        pause=lambda: commands.append("PAUSE_TOGGLE"),
        resume=resume,
        stop=lambda: None,
        disc=lambda: drive,
    )
    overlay = FakeOverlay()

    def switch_cheats(game: Game, chosen: Collection[int]) -> str | None:
        failed = switch(game, chosen)
        if failed is None:
            on = [cheat.code for at, cheat in enumerate(cheats) if at in chosen]
            app.session.cheats_on = on
        return failed

    library = SimpleNamespace(
        states=lambda _system: tmp_path / "states", discs=lambda _game: ["One", "Two"]
    )
    app.session = SimpleNamespace(  # type: ignore[assignment]
        game=running,
        overlay=overlay,
        library=library,
        lost_tv=lambda: False,
        adjust=lambda: False,
        thumbnail_aspect=lambda _game: 4 / 3,
        settings=Settings(),
        audio=SimpleNamespace(sink=None),
        cable_filter_on=lambda: False,
        cheats=list(cheats),
        cheats_on=[],
        switch_cheats=switch_cheats,
    )
    monkeypatch.setattr(app, "_load_menu_options", lambda *_: None)
    overlay.limits = app.inputs.limits  # type: ignore[attr-defined]
    game = Game(BY_FOLDER["nintendo_snes"], Path("Game.sfc"), "Game")
    return app._wait_for_game(game), commands, overlay


def test_the_in_game_menu_goes_dark_but_a_running_game_never_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    steps: list[Step] = [
        (600, []),  # Ten minutes of a game that runs: nothing happens.
        (0, [Action.MENU]),
        (59, []),
        (1, []),  # The menu has stood still for a minute.
        (1, []),
        (saver.HOP_SECONDS, []),  # The word hops.
        (1, [Action.CONFIRM]),  # Only wakes: the cursor is on Resume, and the menu stays.
        (1, [Action.MENU]),  # Closes the menu.
    ]
    lost_tv, commands, overlay = in_a_game(tmp_path, monkeypatch, clock, steps)
    assert lost_tv is False
    assert commands == ["PAUSE_TOGGLE", "PAUSE_TOGGLE"]
    menu, dark, hopped, woken = overlay.shown
    assert menu == woken
    assert dark != menu and hopped not in (dark, menu)
    assert dark[3::4] == menu[3::4]  # As opaque as the menu: the paused game stays hidden.
    assert sum(1 for at in range(0, len(dark), 4) if dark[at : at + 4] != BLACK) < 400


def test_the_controller_does_not_rumble_while_the_menu_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A game that is paused cannot stop a rumble that it began."""
    strength = Settings().rumble
    opened, closed = (1, [Action.MENU]), (1, [Action.BACK])
    _, _, overlay = in_a_game(tmp_path / "a", monkeypatch, Clock(), [opened, (1, []), closed])
    assert overlay.limits == [0, strength, strength]  # The last one is for the game's end.
    ended: list[Step] = [opened, (1, [Action.UP, *[Action.CONFIRM] * 2])]  # Close Game.
    _, _, overlay = in_a_game(tmp_path / "b", monkeypatch, Clock(), ended)
    assert overlay.limits == [0, strength]


def test_a_lost_controller_pauses_the_game_and_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[Step] = [(1, [Action.MENU]), (1, [Action.MENU])]
    _, commands, by_hand = in_a_game(tmp_path / "a", monkeypatch, Clock(), opened)
    assert commands == ["PAUSE_TOGGLE", "PAUSE_TOGGLE"]

    lost: list[Step] = [
        (1, [LOST]),  # The game pauses, and the menu says why.
        (1, [LOST]),  # Another one goes: the menu stays.
        (1, [Action.CONFIRM]),  # Resume, with a controller that works.
    ]
    _, commands, overlay = in_a_game(tmp_path / "b", monkeypatch, Clock(), lost)
    assert commands == ["PAUSE_TOGGLE", "PAUSE_TOGGLE"]
    assert overlay.shown[0] == overlay.shown[1]
    assert overlay.shown[0] != by_hand.shown[0]
    assert overlay.hidden >= 1


def test_the_game_runs_again_only_when_the_menus_button_is_let_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Back is the game's B button: the press that closes the menu is not for the game."""
    let_go = f"let go, {tv.LET_GO_SECONDS:g} s at most"
    paused = (1, [Action.MENU])
    disc = [Action.DOWN, Action.DOWN, Action.DOWN, Action.CONFIRM, Action.DOWN, Action.CONFIRM]
    sure = [Action.CONFIRM, Action.CONFIRM]  # The first press only asks.
    ways: dict[str, tuple[list[Action], list[str]]] = {
        "Back": ([Action.BACK], [let_go, "PAUSE_TOGGLE"]),
        "Resume": ([Action.CONFIRM], [let_go, "PAUSE_TOGGLE"]),
        "the button that opened the menu": ([Action.MENU], [let_go, "PAUSE_TOGGLE"]),
        "Change Disc": (disc, [let_go, "PAUSE_TOGGLE"]),
        # The game starts again only then, too: its first frames belong to the player.
        "Console Reset": ([*[Action.UP] * 3, *sure], [let_go, "PAUSE_TOGGLE", "RESET"]),
        # A game that is closed has nothing to wait for.
        "Relaunch": ([Action.UP, Action.UP, *sure], []),
        "Close Game": ([Action.UP, *sure], []),
    }
    for way, (presses, then) in ways.items():
        steps: list[Step] = [paused, (1, presses)]
        _, commands, _ = in_a_game(tmp_path / way, monkeypatch, Clock(), steps, (0, 2), waits=True)
        assert commands == ["PAUSE_TOGGLE", *then], way


def test_a_relaunched_game_starts_again_unless_it_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def play(*endings: tuple[bool, str | None], stop: bool = False) -> tuple[int, list[str], Any]:
        """Return how often the game ran, what was reported, and the message on the TV.

        Each ending says whether the player chose Relaunch, and what went wrong.
        """
        app = make_app(tmp_path, Clock(), [])
        told: list[str] = []
        ran = iter(endings)
        launched: list[Game] = []
        problems: list[str | None] = []

        def wait_for_game(_game: Game) -> bool:
            app.relaunch, problem = next(ran)
            problems.append(problem)
            app.stopping = stop
            return False

        app.inputs = SimpleNamespace(pads=[], forget=lambda: None)  # type: ignore[assignment]
        app.session = SimpleNamespace(  # type: ignore[assignment]
            in_emulator=lambda game: game,
            launch=lambda game, *_: launched.append(game),
            finish=lambda _game: problems.pop(),
            slow=None,
            settings=Settings(),
        )
        for name in ("_say", "_prepare", "_report_playing"):
            monkeypatch.setattr(app, name, lambda *_: None)
        monkeypatch.setattr(app, "_wait_for_game", wait_for_game)
        monkeypatch.setattr(tv, "report", lambda state, **_: told.append(state))
        app.play(Game(BY_FOLDER["nintendo_snes"], Path("Game.sfc"), "Game"))
        return len(launched), told, app.browser.message

    start = "starting game"
    assert play((False, None)) == (1, [start, "browsing"], None)
    # The PC app hears of the game list only when the player is back in it.
    twice = [(True, None), (True, None), (False, None)]
    assert play(*twice) == (3, [start, start, start, "browsing"], None)
    # The reason stays on the TV, instead of a game that fails again and again.
    assert play((True, "It crashed.")) == (1, [start, "browsing"], "It crashed.")
    assert play((True, None), stop=True) == (1, [start, "browsing"], None)


def test_tubeplays_settings_change_from_the_menu_of_a_game(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = make_app(tmp_path, Clock(), [])
    told: list[dict[str, object]] = []
    monkeypatch.setattr(tv, "report_settings", told.append)
    core_filter = [False]

    def choose(system: System, chosen: Filter) -> None:
        app.session.settings = replace(app.session.settings, filters={system.folder: chosen})

    def choose_scaler(chosen: settings.Scaler) -> None:
        app.session.settings = replace(app.session.settings, handheld_scaler=chosen)

    def turn(step: int) -> None:
        volume = app.session.settings.volume + 5 * step
        app.session.settings = replace(app.session.settings, volume=volume)

    app.session = SimpleNamespace(  # type: ignore[assignment]
        settings=Settings(gba_picture=settings.Handheld.FULL),
        audio=SimpleNamespace(sink="tv"),
        muted=False,
        cable_filter_on=lambda: core_filter[0],
        choose_filter=choose,
        choose_scaler=choose_scaler,
        handheld_unscaled_reason=lambda g: session.handheld_unscaled_reason(
            app.session.settings, g.system, 240
        ),
        turn_volume=turn,
        choose=lambda **changes: setattr(
            app.session, "settings", replace(app.session.settings, **changes)
        ),
        keep=lambda: None,
    )
    game = Game(BY_FOLDER["nintendo_snes"], Path("Game.sfc"), "Game")
    menu = InGameMenu("Game", "Super Nintendo", tmp_path, "Game", has_options=False)

    def shown() -> list[tuple[str, str, bool]]:
        menu.set_settings(app._menu_settings(game))
        return [(one.label, one.value, one.fixed) for one in menu.settings]

    def change(key: str, step: int) -> None:
        app._change_menu_setting(
            game, menu, MenuCommand(CommandKind.CHANGE_SETTING, key=key, step=step)
        )

    sound = [("Volume", "100%", False), ("Sound", "On", False)]
    assert shown() == [("Filter", "Off", False), *sound, ("Rumble", "50%", False)]
    # Right and the button that confirms go on, Left goes back, and around.
    for step, name in ((1, "SNES Composite"), (0, "Genesis Composite"), (-1, "SNES Composite")):
        change("filter", step)
        assert menu.settings[0].value == name
    for name in ("Off", "NTSC Notch + Low"):
        change("filter", -1)
        assert menu.settings[0].value == name
    assert told[0] == {"filters": {"nintendo_snes": "snes-composite"}}
    change("volume", 1)
    assert menu.settings[1].value == "105%"
    assert app.volume_due is not None  # Saved once the player leaves it alone.
    # The rumble is saved at once, and ends at none and at all of it.
    change("rumble", -1)
    assert menu.settings[3].value == "40%"
    assert told[-1] == {"rumble": 40}
    for _ in range(9):
        change("rumble", -1)
    assert menu.settings[3].value == "Off"
    for _ in range(12):
        change("rumble", 1)
    assert menu.settings[3].value == "100%"
    # Where a filter does nothing, the row says so, and why.
    core_filter[0] = True
    assert shown()[0] == ("Filter", "-", True)
    assert menu.settings[0].info == settings.CORE_FILTER_ON
    game = Game(BY_FOLDER["nintendo_n64"], Path("Game.z64"), "Game")
    assert shown()[0] == ("Filter", "-", True)
    # Handhelds gain a Scaling row; FSR disables the analog filter row.
    core_filter[0] = False
    gba = Game(BY_FOLDER["nintendo_gba"], Path("Advance.gba"), "Advance")
    game = gba
    assert shown()[:2] == [("Filter", "Off", False), ("Scaling", "Box (even)", False)]
    for step, name, key in (
        (1, "Sharp (Lanczos)", "sharp"),
        (1, "Edge-adaptive (FSR)", "fsr"),
        (1, "Box (even)", "box"),
    ):
        change("scaler", step)
        assert menu.settings[1].value == name
        assert told[-1] == {"handheld_scaler": key}
        assert menu.settings[0].fixed is (key == "fsr")
    app.session.settings = replace(app.session.settings, gba_picture=settings.Handheld.ORIGINAL)
    assert shown()[1] == ("Scaling", "-", True)
    assert menu.settings[1].info == "Applies when shown full screen."
    game = Game(BY_FOLDER["nintendo_n64"], Path("Game.z64"), "Game")
    # The sound comes from the PC: there is nothing to set on the TV.
    app.session.audio.sink = None
    assert [label for label, _, _ in shown()] == ["Filter", "Rumble"]
    # A choice that cannot be saved still holds, and the menu says so.
    core_filter[0], game = False, Game(BY_FOLDER["nintendo_snes"], Path("Game.sfc"), "Game")
    monkeypatch.setattr(app.session, "keep", lambda: "The disk is full")
    change("filter", 1)
    assert (menu.settings[0].value, menu.notice_danger) == ("Off", True)


def test_a_disc_chosen_in_the_menu_goes_in_when_the_game_runs_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def steps(*more: Step) -> list[Step]:
        to_the_fourth_entry = [Action.DOWN, Action.DOWN, Action.DOWN, Action.CONFIRM]
        return [(1, [Action.MENU]), (1, to_the_fourth_entry), *more]

    second = (1, [Action.DOWN, Action.CONFIRM])
    _, commands, overlay = in_a_game(tmp_path / "a", monkeypatch, Clock(), steps(second), (0, 2))
    assert overlay.wanted == [1]
    assert commands == ["PAUSE_TOGGLE", "PAUSE_TOGGLE"]  # Paused, and running again.
    assert overlay.hidden >= 1
    # A game with one disc, or without a drive, has no such entry: the same
    # buttons open the core options, and the game stays paused.
    for number, drive in enumerate([(0, 1), None]):
        folder = tmp_path / str(number)
        _, commands, overlay = in_a_game(folder, monkeypatch, Clock(), steps(), drive)
        assert overlay.wanted == []
        assert commands == ["PAUSE_TOGGLE"]


def test_cheats_switched_in_the_menu_reach_the_game(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = [Cheat("Infinite Lives", "AA"), Cheat("Infinite Energy", "BB+CC")]
    asked: list[set[int]] = []

    def switch(_game: Game, chosen: Collection[int]) -> str | None:
        asked.append(set(chosen))
        return "Too many cheats are on" if len(chosen) > 1 else None

    steps: list[Step] = [
        (1, [Action.MENU]),
        (1, [Action.DOWN, Action.DOWN, Action.DOWN, Action.CONFIRM]),  # The fourth entry.
        (1, [Action.DOWN, Action.CONFIRM]),  # The second cheat goes on.
        (1, [Action.UP, Action.CONFIRM]),  # The first is refused.
        (1, [Action.REMOVE]),  # All off.
        (1, [Action.MENU]),
    ]
    _, commands, overlay = in_a_game(
        tmp_path / "a", monkeypatch, Clock(), steps, cheats=found, switch=switch
    )
    assert asked == [{1}, {0, 1}, set()]
    assert overlay.bumped == 2  # The wrapper core is told of what was switched.
    assert commands == ["PAUSE_TOGGLE", "PAUSE_TOGGLE"]  # The game stays paused meanwhile.
    # A game without cheats has no such entry.
    _, commands, overlay = in_a_game(tmp_path / "b", monkeypatch, Clock(), steps[:3])
    assert overlay.bumped == 0


class SlowStage(Stage):
    """Stands in for a recomp that takes a while to save, with an impatient player."""

    def __init__(self, app: tv.TvApp, meanwhile: Callable[[], None]) -> None:
        spec = SimpleNamespace(quick_save=recomps.TWINE.quick_save, reset="")
        self.launch: Any = SimpleNamespace(lease=None, spec=spec)
        self.process: Any = SimpleNamespace(poll=lambda: 0 if app.stopping else None)
        self.told: list[str] = []
        self.meanwhile = meanwhile

    def curtain(self) -> None:
        return None

    def pause(self) -> None:
        self.told.append("pause")

    def resume(self, *, reset: bool = False) -> None:
        del reset
        self.told.append("resume")

    def stop(self, timeout: float = 0) -> None:
        del timeout
        self.told.append("stop")

    def save_state(self, target: Path) -> bool:
        self.told.append(f"save {target.name}")
        self.meanwhile()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
        return True

    def load_state(self, source: Path) -> None:
        self.told.append(f"load {source.name}")


def test_a_recomp_saves_once_however_often_the_player_presses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = make_app(tmp_path, Clock(), [])
    monkeypatch.setattr(tv, "PadClient", FakeClient)
    app.inputs = tv.Inputs(FakeSdl())
    client: Any = app.inputs.client

    def press(code: int) -> None:
        client.events += [(PAD, Event(EV_KEY, code, value)) for value in (1, 0)]

    def down() -> None:
        client.events += [(PAD, Event(EV_ABS, 0x11, value)) for value in (1, 0)]

    a, b, home = (partial(press, code) for code in (0x131, 0x130, 0x13C))
    running = SlowStage(app, a)
    app.session = SimpleNamespace(  # type: ignore[assignment]
        game=running,
        overlay=FakeOverlay(),
        library=SimpleNamespace(states=lambda _: tmp_path / "states"),
        lost_tv=lambda: False,
        adjust=lambda: False,
        thumbnail_aspect=lambda _: 4 / 3,
        settings=Settings(),
        audio=SimpleNamespace(sink=None),
        cable_filter_on=lambda: False,
        cheats=[],
        cheats_on=[],
    )
    # Save State and its first slot. Back, Load State, and the slot that was saved last,
    # which asks once.
    turns = iter([home, down, a, a, None, None, b, down, a, a, a, None])

    def commands() -> None:
        if (turn := next(turns, "end")) == "end":
            app.stopping = True
        elif callable(turn):
            turn()

    monkeypatch.setattr(app, "_commands", commands)
    app._wait_for_game(Game(RECOMPS, Path(recomps.TWINE.key), "A Game"))
    state = f"{recomps.TWINE.key}.state"
    # To load, the game has to run first: it reads the key itself.
    assert running.told == ["pause", f"save {state}", "resume", f"load {state}", "stop"]


def test_a_long_cheat_slides_in_the_in_game_menu_and_still_rests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(tv, "time", SimpleNamespace(monotonic=clock))
    long_cheat = "Infinite Energy for Player One and Player Two in Every Stage"
    found = [Cheat(long_cheat, "AA"), Cheat("Short", "BB")]
    open_cheats = [Action.DOWN, Action.DOWN, Action.DOWN, Action.CONFIRM]
    steps: list[Step] = [
        (0, [Action.MENU]),
        (0, open_cheats),  # Lands on the long cheat.
        (0.5, []),
        (0.5, []),  # Still standing: no new frame.
        (0.5, []),  # Past SLIDE_WAIT + SLIDE_STEP: first character leaves.
        (0.2, []),  # Second character leaves.
        (60.0, []),  # Screen saver still activates even while a name slides.
        (1.0, [Action.CONFIRM]),  # First press only wakes the menu, restarting from offset 0.
        (0, [Action.DOWN]),  # Move to the short cheat: stops sliding.
        (2.0, []),  # Short cheat does not redraw.
        (0, [Action.MENU]),
    ]
    _, _, overlay = in_a_game(tmp_path, monkeypatch, clock, steps, cheats=found)
    # 1 main + 4 open + 2 slide + 1 saver dark + 1 wake + 1 move down = 10 frames.
    assert len(overlay.shown) == 10
    cheats_initial, slide_one, slide_two = overlay.shown[4], overlay.shown[5], overlay.shown[6]
    woken = overlay.shown[8]
    assert slide_one != cheats_initial
    assert slide_two not in (cheats_initial, slide_one)
    assert woken == cheats_initial

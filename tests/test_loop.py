"""The loop of tv.py: the screen saver, the in-game menu, and games that end."""

import json
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.player import (
    GAME,
    LONG,
    LOST,
    Clock,
    Loop,
    MenuPlayer,
    Running,
    Step,
    loop_in_a_game,
    words,
)
from tests.test_browser import touch
from tests.test_tv import PAD, FakeClient, FakeSdl, rows
from tubeplay.base import paths, settings
from tubeplay.base.settings import Settings
from tubeplay.games import recomps
from tubeplay.games.cheats import Cheat
from tubeplay.games.library import Game
from tubeplay.games.records import LISTS
from tubeplay.games.systems import RECOMPS
from tubeplay.input.evdev import EV_ABS, EV_KEY, Event
from tubeplay.play.overlay import MENU_BYTES, Overlay
from tubeplay.play.session import Session, SessionError
from tubeplay.play.stage import Stage
from tubeplay.screens import draw, saver, tv, window
from tubeplay.screens.draw import SLIDE_STEP, SLIDE_WAIT
from tubeplay.screens.saver import Saver
from tubeplay.screens.window import Action

BLACK = bytes((0, 0, 0, 255))


@pytest.fixture(autouse=True)
def own_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "CORE_OPTIONS", tmp_path / "core-options")


def test_a_still_picture_goes_dark_and_a_press_brings_it_back() -> None:
    clock = Clock()
    resting = Saver(clock)

    def rests() -> bool:
        resting.rest(3)
        return resting.dark

    clock.now += 179
    assert not rests()
    assert not resting.touch()  # Nothing to wake. The three minutes start again.
    clock.now += 179
    assert not rests()
    clock.now += 1
    assert rests()
    assert rests()
    assert resting.touch()
    assert not resting.dark
    assert not resting.touch()
    clock.now += 100_000
    resting.rest(0)  # Never means never.
    assert not resting.dark


def test_the_word_moves_and_stays_on_the_screen() -> None:
    clock = Clock()
    resting = Saver(clock)
    places = set()
    for _ in range(200):
        ((x, y, word),) = words(resting.scene())
        assert word == saver.WORD
        assert x >= 16 and x + 8 * len(saver.WORD) <= 320 - 16
        assert y >= 16 and y + 8 <= 240 - 16
        places.add((x, y))
        assert resting.scene() == resting.scene()  # It stands still between two hops.
        clock.now += saver.HOP_SECONDS
    assert len(places) > 50


def test_the_dark_picture_is_black_but_for_its_word() -> None:
    scene = Saver(Clock()).scene()
    frame, ((left, top, _),) = draw.pixels(scene), words(scene)
    assert len(frame) == MENU_BYTES
    lit = [at for at in range(0, len(frame), 4) if frame[at : at + 4] != BLACK]
    assert lit
    assert all(left <= at // 4 % 320 < left + 8 * len(saver.WORD) for at in lit)
    assert all(top <= at // 4 // 320 < top + 8 for at in lit)
    assert max(frame[lit[0] : lit[0] + 3]) < 128  # Dim: it is not there to light the room.


def test_the_setting_survives_and_rejects_other_numbers() -> None:
    assert Settings().screen_saver == 5
    settings.change(lambda _: Settings(screen_saver=0))
    assert settings.load().screen_saver == 0
    for bad in (7, True, "10", None, 3.0):
        paths.SETTINGS.write_text(json.dumps({"screen_saver": bad}))
        assert settings.load().screen_saver == 5


def test_a_button_without_a_meaning_still_counts_as_a_press(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(window, "PadClient", FakeClient)
    inputs = window.Inputs(FakeSdl())
    client: Any = inputs.client
    assert inputs.wait(0.01) == ([], False)
    assert not inputs.touched
    client.events = [(PAD, Event(EV_KEY, 0x13B, 1))]  # Start does nothing in the TV browser.
    assert inputs.wait(1.0) == ([], False)
    assert inputs.touched
    client.events = [(PAD, Event(EV_KEY, 0x13B, 0))]  # Letting go is not a press.
    assert inputs.wait(0.01) == ([], False)
    assert not inputs.touched


def browsing(
    root: Path, monkeypatch: pytest.MonkeyPatch, steps: Sequence[Step], clock: Clock | None = None
) -> Loop:
    """Return the loop with a Library that has one game, before it runs."""
    touch(root, "nintendo_snes/Game.sfc")
    settings.change(library=str(root), screen_saver=5)
    return Loop(monkeypatch, Session(tv.WindowOutput()), steps, clock)


def test_the_tv_browser_goes_dark_and_the_first_press_only_wakes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: list[Step] = [
        (0, [Action.DOWN, Action.DOWN]),  # To the system.
        (299, []),
        (2, []),  # Five minutes have passed.
        (1, []),
        (1, [Action.CONFIRM]),  # Only wakes: the system does not open.
        (1, [Action.CONFIRM]),
    ]
    loop = browsing(tmp_path, monkeypatch, steps)
    loop.app.run()
    seen = [title for at, title in enumerate(loop.titles) if title != loop.titles[at - 1]]
    assert seen == ["tubeplay", "Super Nintendo"]
    dark = [words(scene) for scene in loop.window.pictures if len(scene.parts) == 2]
    assert dark and all(len(texts) == 1 for texts in dark)
    woken = loop.window.pictures.index(loop.window.pictures[-2])
    assert loop.window.pictures[woken] == loop.window.pictures[1]


def test_a_long_name_slides_while_the_cursor_stands_on_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    touch(tmp_path, f"nintendo_snes/{LONG}.sfc")
    steps: list[Step] = [
        (0, [Action.DOWN, Action.DOWN, Action.CONFIRM, Action.DOWN]),  # To the long name.
        (0.5, []),
        (0.5, []),  # It still stands: no new picture.
        (0.5, []),  # After a second and a half the first character has left.
        (0.05, []),
        (0.1, []),  # And the second.
        (0, [Action.UP]),
        (0, []),
    ]
    loop = browsing(tmp_path, monkeypatch, steps)
    loop.app.run()
    names = [rows(scene)[1] for scene in loop.window.pictures if len(rows(scene)) == 2]
    assert names == [LONG[:33] + "..", LONG[1:34] + "..", LONG[2:35] + "..", LONG[:33] + ".."]
    # The loop looks often enough to slide evenly, and only while a name slides.
    assert loop.inputs.waits == [0.1, *[0.02] * 6, 0.1, 0.1]


def test_the_window_is_drawn_again_when_it_lost_its_picture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = browsing(tmp_path, monkeypatch, [(0.3, [])] * 4)
    loop.app.show()
    loop.app.turn()
    assert len(loop.window.pictures) == 1  # Nothing has changed.
    loop.inputs.window_changed = True
    loop.app.turn()
    assert len(loop.window.pictures) == 2
    assert not loop.inputs.window_changed
    loop.clock.now += tv.DRAW_SECONDS  # Also now and then, if nobody told.
    loop.app.turn()
    assert len(loop.window.pictures) == 3


def test_a_change_in_the_pc_app_reaches_the_controllers_and_the_lists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = browsing(tmp_path, monkeypatch, [])
    touch(tmp_path, "sega_smd/Game.md")
    loop.commands = ["reload"]
    settings.change(rumble=20)
    loop.app.turn()
    assert loop.inputs.reloads == 1  # It can be about the buttons of a controller.
    assert loop.inputs.limits[-1] == 20
    assert "Mega Drive / Genesis" in rows(loop.window.pictures[-1])[3]


def test_the_in_game_menu_goes_dark_but_a_running_game_never_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: list[Step] = [
        (600, []),  # Ten minutes of a game that runs: nothing happens.
        (0, [Action.MENU]),
        (299, []),
        (1, []),  # The menu has stood still for five minutes.
        (1, []),
        (saver.HOP_SECONDS, []),  # The word hops.
        (1, [Action.CONFIRM]),  # Only wakes: the cursor is on Resume, and the menu stays.
        (1, [Action.MENU]),  # Closes the menu.
    ]
    loop, game = loop_in_a_game(tmp_path, monkeypatch, steps)
    assert game.did == ["pause", "let go", "resume", "stop"]
    menu, dark, hopped, woken = loop.overlaid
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
    loop, _ = loop_in_a_game(tmp_path / "a", monkeypatch, [opened, (1, []), closed])
    assert loop.inputs.limits == [strength, 0, strength]
    ended: list[Step] = [opened, (1, [Action.UP, *[Action.CONFIRM] * 2])]  # Close Game.
    loop, _ = loop_in_a_game(tmp_path / "b", monkeypatch, ended)
    assert loop.inputs.limits == [strength, 0, strength]


def test_a_lost_controller_pauses_the_game_and_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[Step] = [(1, [Action.MENU]), (1, [Action.MENU])]
    by_hand, _ = loop_in_a_game(tmp_path / "a", monkeypatch, opened)
    lost: list[Step] = [
        (1, [LOST]),  # The game pauses, and the menu says why.
        (1, [LOST]),  # Another one goes: the menu stays.
        (1, [Action.CONFIRM]),  # Resume, with a controller that works.
    ]
    loop, game = loop_in_a_game(tmp_path / "b", monkeypatch, lost)
    assert game.did == ["pause", "let go", "resume", "stop"]
    assert len(loop.overlaid) == 1
    assert loop.overlaid[0] != by_hand.overlaid[0]


def test_the_game_runs_again_only_when_the_menus_button_is_let_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Back is the game's B button: the press that closes the menu is not for the game."""
    disc = [Action.DOWN, Action.DOWN, Action.DOWN, Action.CONFIRM, Action.DOWN, Action.CONFIRM]
    sure = [Action.CONFIRM, Action.CONFIRM]  # The first press only asks.
    ways: dict[str, tuple[list[Action], list[str]]] = {
        "Back": ([Action.BACK], ["let go", "resume"]),
        "Resume": ([Action.CONFIRM], ["let go", "resume"]),
        "the button that opened the menu": ([Action.MENU], ["let go", "resume"]),
        "Change Disc": (disc, ["let go", "resume"]),
        # The game starts again only then, too: its first frames belong to the player.
        "Console Reset": ([*[Action.UP] * 3, *sure], ["let go", "reset"]),
        # A game that is closed has nothing to wait for.
        "Close Game": ([Action.UP, *sure], []),
    }
    for way, (presses, then) in ways.items():
        steps: list[Step] = [(1, [Action.MENU]), (1, presses)]
        _, game = loop_in_a_game(tmp_path / way, monkeypatch, steps, drive=(0, 2))
        assert game.did == ["pause", *then, "stop"], way


CLOSE: list[Step] = [(1, [Action.MENU]), (1, [Action.UP, Action.CONFIRM, Action.CONFIRM])]
RELAUNCH: list[Step] = [
    (1, [Action.MENU]),
    (1, [Action.UP, Action.UP, Action.CONFIRM, Action.CONFIRM]),
]


def play(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    steps: Sequence[Step],
    *problems: str,
    launch: Callable[[Session], None] = lambda _: None,
) -> tuple[Loop, list[str]]:
    """Start a game from the list and play the steps. Return the loop, and what the session did.

    `problems` are what went wrong in each game. `launch` runs at each start.
    """
    loop = browsing(root, monkeypatch, steps)
    session, did, wrong = loop.app.session, [], iter(problems)

    def start(_ready: object, *_: object) -> None:
        did.append("launch")
        session.playing = GAME
        session.overlay = Overlay(root / "overlay.bin")
        launch(session)
        session.game = Running(root / "states")  # type: ignore[assignment]

    def finish(_game: Game) -> str | None:
        did.append("finish")
        session.game = None
        return next(wrong, None)

    def abandon() -> None:
        did.append("abandon")
        session.game = None

    for name, work in (("launch", start), ("finish", finish), ("abandon", abandon)):
        monkeypatch.setattr(session, name, work)
    monkeypatch.setattr(session, "prepare", lambda game, _say: game)
    loop.app.play(GAME)
    while session.game is not None or loop.inputs.steps:
        loop.app.turn()
    return loop, did


def states(loop: Loop) -> list[object]:
    return [report["state"] for report in loop.reports]


def test_a_relaunched_game_starts_again_unless_it_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    once, start = ["launch", "finish"], ["starting game", "playing"]
    loop, did = play(tmp_path, monkeypatch, CLOSE)
    assert (did, states(loop)) == (once, [*start, "browsing"])
    assert len(LISTS.now().recents) == 1
    # The PC app hears of the game list only when the player is back in it.
    loop, did = play(tmp_path, monkeypatch, [*RELAUNCH, *RELAUNCH, *CLOSE])
    assert (did, states(loop)) == (once * 3, [*start * 3, "browsing"])
    assert loop.app.browser.pages.message is None
    # The reason stays on the TV, instead of a game that fails again and again.
    loop, did = play(tmp_path, monkeypatch, RELAUNCH, "It crashed.")
    assert (did, states(loop)) == (once, [*start, "browsing"])
    assert loop.app.browser.pages.message == "It crashed."


def test_one_game_that_fails_does_not_take_the_session_with_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise OSError(5, "Input/output error")

    # While it starts.
    loop, did = play(tmp_path, monkeypatch, [], launch=broken)
    assert did == ["launch", "abandon"]
    assert "Input/output error" in str(loop.app.browser.pages.message)
    # While it runs.
    loop, _ = play(
        tmp_path,
        monkeypatch,
        [(1, [])],
        launch=lambda session: monkeypatch.setattr(session, "lost_tv", broken),
    )
    assert "Input/output error" in str(loop.app.browser.pages.message)
    assert states(loop)[-1] == "browsing"
    # While GNOME takes the TV back after it.
    loop = browsing(tmp_path, monkeypatch, [(1, [])])
    loop.app.session.game, loop.app.session.playing = Running(tmp_path / "s"), GAME  # type: ignore[assignment]
    loop.app.session.game.returncode = 0  # type: ignore[union-attr]

    def finish(_game: Game) -> None:
        loop.app.session.game = None
        raise SessionError("GNOME refused")

    monkeypatch.setattr(loop.app.session, "finish", finish)
    monkeypatch.setattr(loop.app.session, "abandon", lambda: None)
    loop.app.turn()
    assert "GNOME refused" in str(loop.app.browser.pages.message)


def test_what_fails_in_the_game_list_ends_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> None:
        raise SessionError("The TV output was disconnected")

    loop = browsing(tmp_path, monkeypatch, [])
    monkeypatch.setattr(loop.app.session, "adjust", broken)
    with pytest.raises(SessionError, match="disconnected"):
        loop.app.turn()


def test_a_start_that_was_stopped_is_tidied_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = browsing(tmp_path, monkeypatch, [])
    did: list[str] = []
    session = loop.app.session
    monkeypatch.setattr(session, "prepare", lambda game, _say: game)
    monkeypatch.setattr(session, "launch", lambda *_: did.append("launch"))
    monkeypatch.setattr(session, "finish", lambda _game: did.append("finish"))
    loop.app.play(GAME)
    assert did == ["launch", "finish"]


def test_a_disc_chosen_in_the_menu_goes_in_when_the_game_runs_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def wanted(folder: Path) -> int:
        return int.from_bytes((folder / "overlay.bin").read_bytes()[60:64], "little")

    steps: list[Step] = [
        (1, [Action.MENU]),
        (1, [Action.DOWN, Action.DOWN, Action.DOWN, Action.CONFIRM]),  # The fourth entry.
        (1, [Action.DOWN, Action.CONFIRM]),
    ]
    _, game = loop_in_a_game(tmp_path / "a", monkeypatch, steps, drive=(0, 2))
    assert wanted(tmp_path / "a") == 2  # Counted from 1.
    assert game.did == ["pause", "let go", "resume", "stop"]
    # A game with one disc, or without a drive, has no such entry: the same
    # buttons open the core options, and the game stays paused.
    for number, drive in enumerate([(0, 1), None]):
        folder = tmp_path / str(number)
        _, game = loop_in_a_game(folder, monkeypatch, steps[:2], drive=drive)
        assert wanted(folder) == 0
        assert game.did == ["pause", "stop"]


class SlowStage(Stage):
    """Stands in for a recomp that takes a while to save, with an impatient player."""

    def __init__(self, meanwhile: Callable[[], None]) -> None:
        spec = SimpleNamespace(quick_save=recomps.TWINE.quick_save, reset="")
        self.launch: Any = SimpleNamespace(lease=None, spec=spec)
        self.process: Any = SimpleNamespace(poll=lambda: None)
        self.told: list[str] = []
        self.meanwhile = meanwhile

    def curtain(self) -> None:
        return None

    def lease_status(self) -> str:
        return "shown"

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
    monkeypatch.setattr(window, "PadClient", FakeClient)
    inputs = window.Inputs(FakeSdl())
    client: Any = inputs.client

    def press(code: int) -> None:
        client.events += [(PAD, Event(EV_KEY, code, value)) for value in (1, 0)]

    def down() -> None:
        client.events += [(PAD, Event(EV_ABS, 0x11, value)) for value in (1, 0)]

    a, b, home = (partial(press, code) for code in (0x131, 0x130, 0x13C))
    running = SlowStage(a)
    game = Game(RECOMPS, Path(recomps.TWINE.key), "A Game")
    session = MenuPlayer(tmp_path, game=game, running=running).session
    monkeypatch.setattr(session, "adjust", lambda: False)
    monkeypatch.setattr(session, "finish", lambda _game: setattr(session, "game", None))
    loop = Loop(monkeypatch, session)
    loop.app.inputs = inputs
    assert session.overlay is not None
    loop.app.menu = loop.app._make_menu(game, running, session.overlay)
    # Save State and its first slot. Back, Load State, and the slot that was saved last,
    # which asks once.
    for turn in (home, down, a, a, None, None, b, down, a, a, a, None):
        if turn is not None:
            turn()
        loop.app.turn()
    loop.app.stopping = True
    loop.app.turn()
    state = f"{recomps.TWINE.key}.state"
    # To load, the game has to run first: it reads the key itself.
    assert running.told == ["pause", f"save {state}", "resume", f"load {state}", "stop"]


def test_a_long_cheat_slides_in_the_in_game_menu_and_still_rests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    long = "Infinite Energy for Player One and Player Two in Every Stage"
    first = SLIDE_WAIT + 1.5 * SLIDE_STEP
    steps: list[Step] = [
        (0, [Action.MENU]),
        (0, [Action.DOWN, Action.DOWN, Action.DOWN, Action.CONFIRM]),  # Lands on the long cheat.
        (0.5, []),  # Still standing: no new frame.
        (first - 0.5, []),  # The first character leaves.
        (SLIDE_STEP, []),  # And the second.
        (300.0, []),  # Screen saver still activates even while a name slides.
        (1.0, [Action.CONFIRM]),  # First press only wakes the menu, restarting from the front.
        (0, [Action.DOWN]),  # Move to the short cheat: stops sliding.
        (2.0, []),  # Short cheat does not redraw.
        (0, [Action.MENU]),
    ]
    cheats = Cheat(long, "AA"), Cheat("Short", "BB")
    loop, _ = loop_in_a_game(tmp_path, monkeypatch, steps, *cheats)
    _menu, stands, one, two, dark, woken, moved = loop.overlaid
    assert woken == stands
    assert len({stands, one, two, dark, moved}) == 5

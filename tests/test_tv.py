"""The TV browser's input loop, with SDL and the controllers replaced."""

import ctypes
import itertools
import os
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_controllers import XPAD, XPAD_SDL
from tubeplay.base import sdl
from tubeplay.games.library import Game, Library
from tubeplay.games.records import Lists
from tubeplay.games.systems import BY_FOLDER
from tubeplay.input.controllers import from_sdl
from tubeplay.input.evdev import EV_ABS, EV_KEY, Event
from tubeplay.input.pads import Pad
from tubeplay.screens import icons, tv
from tubeplay.screens.browser import REMOVE_AGAIN, Action, Browser, Change, Row, Setting

PAD = Pad(1, XPAD, from_sdl(XPAD_SDL, XPAD), custom=False)


class FakeSdl:
    def __init__(self) -> None:
        self.kinds: list[int] = []
        self.forever = 0

    def SDL_PollEvent(self, pointer: Any) -> bool:  # noqa: N802 - SDL's name
        kind = self.kinds.pop(0) if self.kinds else self.forever
        ctypes.cast(pointer, ctypes.POINTER(sdl.Event)).contents.type = kind
        return bool(kind)


class FakeClient:
    def __init__(self) -> None:
        self.fd, self.writer = os.pipe()
        self.alive = True
        self.pads = [PAD]
        self.events: list[tuple[Pad, Event]] = []
        self.changed = False
        self.limits: list[int] = []  # For the rumble.

    def rumble(self, percent: int) -> None:
        self.limits.append(percent)

    def read(self) -> tuple[bool, list[tuple[Pad, Event]]]:
        events, self.events = self.events, []
        changed, self.changed = self.changed, False
        return changed, events

    def leave(self, pad: Pad) -> None:
        """Take a controller away, as when its battery is empty."""
        self.pads = [other for other in self.pads if other is not pad]
        self.changed = True


@pytest.fixture
def inputs(monkeypatch: pytest.MonkeyPatch) -> Iterator[tv.Inputs]:
    monkeypatch.setattr(tv, "PadClient", FakeClient)
    made = tv.Inputs(FakeSdl())
    yield made
    os.close(made.client.fd)
    os.close(made.client.writer)  # type: ignore[attr-defined]


def test_the_buttons_that_close_the_in_game_menu_are_waited_for(inputs: tv.Inputs) -> None:
    client: Any = inputs.client
    south, hat_y = 0x130, 17
    assert not inputs.holding()
    client.events = [(PAD, Event(EV_ABS, hat_y, 1))]  # Down closes nothing.
    inputs.wait(0.01)
    assert not inputs.holding()
    client.events = [(PAD, Event(EV_KEY, south, 1))]  # Back, which is the game's B.
    inputs.wait(0.01)
    assert inputs.holding()

    # The wait ends with the button, long before its time is over.
    reads: list[int] = []

    def read() -> tuple[bool, list[tuple[Pad, Event]]]:
        reads.append(1)
        return False, [(PAD, Event(EV_KEY, south, 0))] if len(reads) == 3 else []

    client.read = read
    start = time.monotonic()
    inputs.let_go(5.0)
    assert 3 <= len(reads) < 10  # One wait may look twice.
    assert time.monotonic() - start < 1
    assert not inputs.holding()

    # A button that stays down ends the wait when the time is over.
    del client.read
    client.events = [(PAD, Event(EV_KEY, south, 1))]
    inputs.wait(0.01)
    start = time.monotonic()
    inputs.let_go(0.05)
    assert 0.05 <= time.monotonic() - start < 1
    assert inputs.holding()

    # The controller goes away with the button down. Nobody holds it then, and
    # the next wait still tells that a controller in use is gone.
    client.leave(PAD)
    inputs.let_go(5.0)
    assert not inputs.holding()
    assert inputs.wait(0.01) == ([], False)
    assert inputs.lost_pad
    inputs.wait(0.01)
    assert not inputs.lost_pad


def test_a_lost_desktop_ends_the_wait(inputs: tv.Inputs) -> None:
    inputs.sdl.forever = sdl.QUIT
    assert inputs.wait(5) == ([], True)


def test_waiting_sleeps_even_after_the_window_changed(inputs: tv.Inputs) -> None:
    inputs.sdl.kinds = [sdl.WINDOW_EVENTS[0]]
    inputs.wait(0.1)
    assert inputs.window_changed
    start = time.monotonic()
    inputs.wait(0.1)
    assert time.monotonic() - start >= 0.09
    assert not inputs.window_changed


def test_holding_a_direction_repeats_until_it_is_let_go(inputs: tv.Inputs) -> None:
    client: Any = inputs.client
    client.events = [(PAD, Event(EV_ABS, 17, 1))]
    assert inputs.wait(0.1) == ([Action.DOWN], False)
    assert inputs.wait(0.1) == ([], False)
    assert inputs.wait(1.0) == ([Action.DOWN], False)
    client.events = [(PAD, Event(EV_ABS, 17, 0))]
    assert inputs.wait(0.2) == ([], False)


def test_a_held_direction_moves_faster_the_longer_it_is_held(inputs: tv.Inputs) -> None:
    pauses = [tv.repeat_pause(Action.DOWN, seconds / 10) for seconds in range(40)]
    assert pauses[0] == pytest.approx(1 / tv.SLOWEST)
    assert pauses[30] == pauses[39] == pytest.approx(1 / tv.FASTEST)
    assert all(later < earlier for earlier, later in itertools.pairwise(pauses[:31]))
    assert tv.repeat_pause(Action.UP, 1.0) == pauses[10]
    # A page or a letter is a long way already.
    for action in (Action.PAGE_DOWN, Action.LETTER_UP):
        assert tv.repeat_pause(action, 0) == tv.repeat_pause(action, 9) == tv.REPEAT_EVERY
    # On a setting, Left and Right change its value: a step of the volume is 5%.
    assert tv.repeat_pause(Action.PAGE_DOWN, 9, on_setting=True) == tv.VALUE_REPEAT
    assert tv.repeat_pause(Action.PAGE_UP, 0, on_setting=True) == tv.VALUE_REPEAT
    assert tv.repeat_pause(Action.DOWN, 0, on_setting=True) == pauses[0]

    client: Any = inputs.client
    began = time.monotonic()
    client.events = [(PAD, Event(EV_ABS, 17, 1))]
    moves = []
    while time.monotonic() - began < 1.0:
        moves += inputs.wait(0.05)[0]
    # The press, then seven repeats in the 0.6 seconds after the delay. At the
    # fastest pace from the start there would be 25.
    assert set(moves) == {Action.DOWN}
    assert 5 <= len(moves) <= 9


LONG = "The Game With A Name That Does Not Fit (Europe)"


class Pictures:
    """Stands in for the screen: keeps the title and the rows of each picture."""

    def __init__(self) -> None:
        self.pictures: list[list[str]] = []

    def begin(self, _session: object, _colour: object = None) -> None:
        self.pictures.append([])

    def box(self, *_place: object) -> None:
        pass

    def text(self, _x: float, y: float, text: str, *_look: object) -> None:
        if y < tv.STATUS_Y:
            self.pictures[-1].append(text)

    def end(self) -> None:
        pass


def names(picture: list[str]) -> list[str]:
    """Return the names in a picture of a list: not its title, or its place."""
    return [text for text in picture[1:] if "/" not in text]


def last_lines(browser: Browser) -> list[str]:
    """Return the two lines under the list, which have to fit."""
    lines = [browser.notice or tv.status_for(browser), tv.tips_for(browser)]
    assert all(icons.width(line, tv.NARROW) <= tv.TEXT_WIDTH for line in lines), lines
    return lines


def test_a_name_too_long_for_its_row_slides_through_it(tmp_path: Path) -> None:
    # 40 characters in a row of 35: five of them slide out, and then it starts over.
    assert [tv.slide(40, 35, at) for at in (0, 1.1, 1.3, 1.5, 2.1, 2.3, 3.3)] == [
        0,
        0,
        0,
        1,
        4,
        5,
        5,
    ]
    assert tv.slide(40, 35, 3.5) == 0
    assert tv.slide(35, 35, 99) == 0
    assert tv.cut("abcdefghij", 6) == "abcd.."
    assert tv.cut("abcdefghij", 6, 2) == "cdef.."
    assert tv.cut("abcdefghij", 6, 4) == "efghij"
    assert tv.cut("abcdef", 6, 4) == "abcdef"

    (tmp_path / "roms/nintendo_snes").mkdir(parents=True)
    for name in (LONG, "A Short One"):
        (tmp_path / f"roms/nintendo_snes/{name}.sfc").touch()
    browser = Browser(Library(tmp_path), Lists(), save=lambda _: None)
    for action in (Action.DOWN, Action.DOWN, Action.CONFIRM, Action.DOWN):
        browser.act(action)
    assert browser.selected is not None
    assert browser.selected.label == LONG
    assert len(LONG) == tv.TEXT_COLUMNS + 12
    screen: Any = Pictures()
    session: Any = None
    tv.draw_browser(screen, session, browser)
    tv.draw_browser(screen, session, browser, tv.SLIDE_WAIT + 2.5 * tv.SLIDE_STEP)
    tv.draw_browser(screen, session, browser, tv.SLIDE_WAIT + 12.5 * tv.SLIDE_STEP)
    browser.act(Action.UP)  # A name without the cursor stands still.
    tv.draw_browser(screen, session, browser, tv.SLIDE_WAIT + 2.5 * tv.SLIDE_STEP)
    assert [names(picture) for picture in screen.pictures] == [
        ["A Short One", LONG[:33] + ".."],
        ["A Short One", LONG[2:35] + ".."],
        # The region has narrow letters, so the end shows after ten characters.
        ["A Short One", LONG[10:38], " (Europe)"],
        ["A Short One", LONG[:33] + ".."],
    ]
    # The list has its system as the title. The line below it does not say it again.
    assert all(picture[0] == "Super Nintendo" for picture in screen.pictures)
    assert last_lines(browser)[0] == ""


@pytest.mark.parametrize(
    ("label", "name", "tags"),
    [
        ("Alien 3 (USA) (Rev 1)", "Alien 3", " (USA) (Rev 1)"),
        ("Game [T-En by Somebody][b]", "Game", " [T-En by Somebody][b]"),
        ("Mario (Hack) World", "Mario (Hack) World", ""),
        ("(Untitled)", "(Untitled)", ""),
        ("Unclosed (USA", "Unclosed (USA", ""),
        ("240pSuite", "240pSuite", ""),
    ],
)
def test_the_tags_of_a_name_are_what_stands_in_brackets_at_its_end(
    tmp_path: Path, label: str, name: str, tags: str
) -> None:
    browser = Browser(Library(tmp_path), Lists(), save=lambda _: None)
    game = Game(BY_FOLDER["nintendo_snes"], Path(f"{label}.sfc"), label)
    line = tv.line_of(browser, Row(label, game), chosen=False)
    assert (line.name, line.tags) == (name, tags)
    # Only a game has them: "Arcade (MAME)" is a system.
    line = tv.line_of(browser, Row(label, object()), chosen=False)
    assert (line.name, line.tags) == (label, "")


@pytest.mark.parametrize("favorite", [False, True])
@pytest.mark.parametrize("tags", ["", " (USA)", " (USA) (En,Fr,De,Es,It) (Rev 1) (Beta) (Proto)"])
@pytest.mark.parametrize("length", range(1, 60, 3))
def test_a_row_never_shows_more_than_it_has_room_for(
    length: int, tags: str, favorite: bool
) -> None:
    line = tv.Line("N" * length, tags, favorite=favorite)
    whole = length + len(tags)
    for slid in range(line.hidden + 1):
        name, rest = line.shown(slid)
        assert 8 * len(name) + tv.NARROW * len(rest) <= line.room
        shown = (name + rest).removesuffix("..")
        assert (line.name + line.tags)[slid:].startswith(shown)
        assert (len(shown) == whole - slid) is (slid == line.hidden)
    assert line.slid(tv.SLIDE_WAIT + (line.hidden + 0.5) * tv.SLIDE_STEP) == line.hidden


def test_the_last_line_names_the_buttons_that_are_not_found_by_trying(tmp_path: Path) -> None:
    (tmp_path / "roms/nintendo_snes/Hacks").mkdir(parents=True)
    (tmp_path / "roms/sega_smd").mkdir(parents=True)
    for name in ("Alpha", "Beta", "Hacks/Gamma"):
        (tmp_path / f"roms/nintendo_snes/{name}.sfc").touch()
    for number in range(20):
        (tmp_path / f"roms/sega_smd/Game {number:02}.md").touch()
    lists = Lists(["nintendo_snes/Alpha.sfc"], ["nintendo_snes/Beta.sfc"])
    browser = Browser(Library(tmp_path), lists, visible=tv.VISIBLE_ROWS, save=lambda _: None)
    screen: Any = Pictures()
    session: Any = None

    def tips(*actions: Action) -> str:
        for action in actions:
            browser.act(action)
        tv.draw_browser(screen, session, browser)
        return last_lines(browser)[1]

    def status() -> str:
        return last_lines(browser)[0]

    remove = f"{icons.SELECT} Remove   {icons.FAVORITE}"

    assert (tips(), status()) == ("", "")  # Confirm and Back are found by trying.
    assert tips(Action.CONFIRM) == f"{remove} By system"  # In Favorites.
    assert status() == "Super Nintendo"  # Favorites and Recents mix the systems.
    # The first press asks, in the line above. The tip stays.
    assert tips(Action.REMOVE) == f"{remove} By system"
    assert status() == REMOVE_AGAIN.format("Favorites")
    # Top toggles grouping by system; the tip switches and the counter still counts games.
    assert tips(Action.FAVORITE) == f"{remove} By name"
    assert status() == "Grouped by system"
    assert "1/1" in screen.pictures[-1]
    assert "Super Nintendo" in screen.pictures[-1]
    assert tips(Action.FAVORITE) == f"{remove} By system"
    assert status() == "Sorted by name"
    assert tips(Action.BACK, Action.DOWN, Action.CONFIRM) == f"{remove} Favorite"
    assert status() == "Super Nintendo"
    # A folder in the list of a system, which fits on the screen.
    assert (tips(Action.BACK, Action.DOWN, Action.CONFIRM), status()) == ("", "")
    assert tips(Action.DOWN) == f"{icons.SELECT} Unfavorite"  # Alpha, a favorite.
    assert (tips(Action.DOWN), status()) == (f"{icons.FAVORITE} Favorite", "")  # Beta is none.
    # A list that is longer than the screen: the buttons that go through it faster.
    assert tips(Action.BACK, Action.DOWN, Action.CONFIRM) == f"{icons.FAVORITE} Favorite"
    assert (browser.page.title, status()) == (
        "Mega Drive / Genesis",
        f"{icons.L} {icons.R} Next letter   {icons.SIDES} Page",
    )
    assert tips(Action.BACK, Action.DOWN) == ""  # Settings.
    assert tips(Action.CONFIRM) == ""  # Signal Position.
    browser.values = lambda: {Setting.VOLUME: "100%", Setting.SOUND: "On"}
    assert tips(Action.DOWN, Action.CONFIRM) == ""  # The volume.
    # The value stands at the end of its row, between arrows under the cursor.
    assert {"Volume", "< 100% >", "Sound", "On"} <= set(screen.pictures[-1])
    browser.message = "The game did not start."
    tv.draw_browser(screen, session, browser)
    assert last_lines(browser)[1] == f"{icons.CONFIRM} {icons.BACK} Close"


def test_a_list_with_two_emulators_has_the_lines_of_every_other_list(tmp_path: Path) -> None:
    long = "A Folder With A Name Of 33 Letters"
    (tmp_path / "roms/nintendo_n64" / long).mkdir(parents=True)
    (tmp_path / "roms/nintendo_n64" / long / "Game.z64").touch()
    for number in range(20):
        (tmp_path / f"roms/nintendo_n64/Game {number:02}.z64").touch()
    chosen: dict[str, str] = {}
    lists = Lists(["nintendo_n64/Game 00.z64"])
    browser = Browser(Library(tmp_path), lists, visible=tv.VISIBLE_ROWS, emulators=lambda: chosen)
    screen: Any = Pictures()
    session: Any = None

    def seen(*actions: Action) -> tuple[list[str], list[str]]:
        """Return the title bar, and the two lines under the list."""
        for action in actions:
            browser.act(action)
        tv.draw_browser(screen, session, browser)
        return screen.pictures[-1][:2], last_lines(browser)

    faster = f"{icons.L} {icons.R} Next letter   {icons.SIDES} Page"
    switch, favorite = f"{icons.EMULATOR} Emulator", f"{icons.FAVORITE} Favorite"
    assert seen(Action.DOWN, Action.DOWN, Action.CONFIRM) == (
        ["Nintendo 64", "Mupen64Plus  1/21"],
        [faster, switch],  # A folder cannot be a favorite.
    )
    chosen["nintendo_n64"] = "gopher64"
    title, lines = seen(Action.DOWN)
    assert title == ["Nintendo 64", "gopher64  2/21"]
    assert lines == [faster, f"{icons.SELECT} Unfavorite   {switch}"]
    assert seen(Action.DOWN)[1] == [faster, f"{favorite}   {switch}"]
    # A long name leaves no room for the emulator. The button is still there.
    title, lines = seen(Action.UP, Action.UP, Action.CONFIRM)
    assert title[0] == long
    assert not any("gopher64" in text for text in title)
    assert lines == ["", f"{favorite}   {switch}"]


def test_positions_not_letters(inputs: tv.Inputs) -> None:
    client: Any = inputs.client
    client.events = [(PAD, Event(EV_KEY, 0x131, 1)), (PAD, Event(EV_KEY, 0x130, 1))]
    assert inputs.wait(0.1)[0] == [Action.CONFIRM, Action.BACK]


def test_a_controller_in_use_that_goes_away_is_noticed(inputs: tv.Inputs) -> None:
    client: Any = inputs.client
    other = Pad(2, XPAD, from_sdl(XPAD_SDL, XPAD), custom=False)
    client.pads = [PAD, other]
    client.events = [(PAD, Event(EV_KEY, 0x131, 1)), (PAD, Event(EV_KEY, 0x131, 0))]
    assert inputs.wait(0.01) == ([Action.CONFIRM], False)
    client.leave(other)  # Nobody pressed it.
    assert inputs.wait(0.01) == ([], False)
    assert not inputs.lost_pad
    client.leave(PAD)
    assert inputs.wait(1.0) == ([], False)  # It does not wait the whole second.
    assert inputs.lost_pad
    assert inputs.wait(0.01) == ([], False)
    assert not inputs.lost_pad


def test_a_controller_from_before_the_last_game_does_not_count(inputs: tv.Inputs) -> None:
    client: Any = inputs.client
    client.events = [(PAD, Event(EV_KEY, 0x131, 1)), (PAD, Event(EV_KEY, 0x131, 0))]
    inputs.wait(0.01)
    inputs.forget()  # A game ended.
    client.leave(PAD)
    inputs.wait(0.01)
    assert not inputs.lost_pad


def test_a_last_press_and_the_leaving_can_arrive_together(inputs: tv.Inputs) -> None:
    client: Any = inputs.client
    client.events = [(PAD, Event(EV_KEY, 0x131, 1))]
    client.leave(PAD)
    assert inputs.wait(0.01) == ([Action.CONFIRM], False)
    assert inputs.lost_pad
    assert not inputs.used


class Canvas:
    """SDL, as far as a screen needs it to draw boxes."""

    def __init__(self) -> None:
        self.boxes: list[tuple[float, float, float, float]] = []

    def SDL_RenderFillRect(self, _renderer: object, pointer: Any) -> None:  # noqa: N802
        box = ctypes.cast(pointer, ctypes.POINTER(sdl.FRect)).contents
        self.boxes.append((box.x, box.y, box.w, box.h))

    def __getattr__(self, name: str) -> Any:
        return lambda *_: None


def test_the_preview_draws_where_another_signal_would_put_the_picture() -> None:
    """On a 2560x240 mode: 8 dots for each of the 320 columns, a row per line."""
    screen = tv.Screen.__new__(tv.Screen)
    canvas = Canvas()
    screen.sdl, screen.renderer = canvas, None
    screen.origin, screen.scale, screen.span = (0.0, 0.0), (8.0, 1.0), (2560.0, 1.0)
    screen.preview = None
    screen.box(0, 0, 320, 240, (0, 0, 0))
    screen.preview = (25, -3, 1.0)  # A fortieth to the right, three lines up.
    screen.box(0, 0, 320, 240, (0, 0, 0))
    screen.preview = (0, 0, 0.5)  # Half as wide, around the middle.
    screen.box(0, 0, 320, 240, (0, 0, 0))
    screen.box(160, 10, 80, 1, (0, 0, 0))
    assert canvas.boxes == [
        (0, 0, 2560, 240),
        (64, -3, 2560, 240),
        (640, 0, 1280, 240),
        (1280, 10, 320, 1),
    ]


def test_left_and_right_repeat_slowly_on_a_setting(inputs: tv.Inputs) -> None:
    client: Any = inputs.client
    inputs.on_setting = True
    client.events = [(PAD, Event(EV_ABS, 16, 1))]
    began = time.monotonic()
    assert inputs.wait(0.01) == ([Action.PAGE_DOWN], False)
    # Held, it repeats, but more slowly than the cursor: a step of the volume is 5%.
    assert inputs.wait(0.3) == ([], False)
    assert inputs.wait(1.0) == ([Action.PAGE_DOWN], False)
    assert inputs.wait(1.0) == ([Action.PAGE_DOWN], False)
    assert time.monotonic() - began >= tv.REPEAT_DELAY + tv.VALUE_REPEAT
    # The triggers and a press of the left stick have no meaning of their own.
    client.events = [
        (PAD, Event(EV_ABS, 16, 0)),
        *((PAD, Event(EV_ABS, axis, 255)) for axis in (2, 5)),
        (PAD, Event(EV_KEY, 317, 1)),
    ]
    assert inputs.wait(0.3) == ([], False)


class Sound:
    """A session, as far as the Audio list needs one."""

    def __init__(self) -> None:
        self.settings = SimpleNamespace(volume=100)
        self.audio = SimpleNamespace(sink="tv")
        self.muted = False
        self.kept: list[int] = []
        self.full = False

    def turn_volume(self, steps: int) -> str:
        self.settings.volume = min(150, self.settings.volume + 5 * steps)
        self.muted = False
        return f"Volume {self.settings.volume}%"

    def mute(self) -> str:
        self.muted = not self.muted
        return "Sound off"

    def keep(self) -> str | None:
        if self.full:
            return "The disk is full"
        self.kept.append(self.settings.volume)
        return None


def test_a_volume_chosen_on_the_tv_is_saved_once_it_stands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    told: list[dict[str, object]] = []
    monkeypatch.setattr(tv, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(tv, "report_settings", told.append)
    app = tv.TvApp.__new__(tv.TvApp)
    sound = Sound()
    app.session, app.volume_due = sound, None  # type: ignore[assignment]
    louder, quieter = Change(Setting.VOLUME, 1), Change(Setting.VOLUME, -1)
    assert app._values() == {Setting.VOLUME: "100%", Setting.SOUND: "On"}
    app._change(Change(Setting.VOLUME, 0))  # The button that confirms changes no volume.
    assert app.volume_due is None
    app._change(louder)
    now[0] += 0.5
    app._keep_volume()
    app._change(louder)
    assert app._values()[Setting.VOLUME] == "110%"
    now[0] += 0.9
    app._keep_volume()
    assert sound.kept == []  # The player is still at it.
    now[0] += 0.2
    app._keep_volume()
    app._keep_volume()
    assert sound.kept == [110]
    assert told == [{"volume": 110}]
    # Sound that is off is no setting, and a volume at its end has not changed.
    for step in (0, 1):
        app._change(Change(Setting.SOUND, step))
        assert app._values()[Setting.SOUND] == ("On" if step else "Off")
    sound.settings.volume = 150
    app._change(louder)
    assert app.volume_due is None
    # A game starts, or the session ends: saved at once.
    app._change(quieter)
    app._keep_volume(now=True)
    assert sound.kept == [110, 145]
    # A volume that cannot be saved is not reported, and not tried again.
    sound.full = True
    app._change(quieter)
    app._keep_volume(now=True)
    app._keep_volume(now=True)
    assert (sound.kept, len(told)) == ([110, 145], 2)
    # With the sound on the PC, the Audio list has nothing to show.
    sound.audio.sink = None
    assert app._values() == {}

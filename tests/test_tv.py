"""The TV browser's window: what the player presses, and what is drawn."""

import ctypes
import itertools
import os
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.player import GAME, LONG, BrowserPlayer, Loop, Player, words
from tests.test_browser import EXIT, REMOVE, touch
from tests.test_controllers import XPAD, XPAD_SDL
from tubeplay.base import paths, sdl, settings
from tubeplay.crt.picture import Area
from tubeplay.games.records import LISTS, Lists
from tubeplay.input.controllers import from_sdl
from tubeplay.input.evdev import EV_ABS, EV_KEY, Event
from tubeplay.input.pads import Pad
from tubeplay.play.session import Session
from tubeplay.screens import draw, icons, tv, window
from tubeplay.screens.draw import LIST_TOP, NARROW, SLIDE_STEP, SLIDE_WAIT, TEXT_WIDTH, Scene
from tubeplay.screens.pages import Page, Pages, Row
from tubeplay.screens.palettes import PALETTES
from tubeplay.screens.window import Action, Inputs, Window, repeat_pause

LOOK = next(iter(PALETTES.values()))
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
def inputs(monkeypatch: pytest.MonkeyPatch) -> Iterator[Inputs]:
    monkeypatch.setattr(window, "PadClient", FakeClient)
    made = Inputs(FakeSdl())
    yield made
    os.close(made.client.fd)
    os.close(made.client.writer)  # type: ignore[attr-defined]


def test_the_buttons_that_close_the_in_game_menu_are_waited_for(
    inputs: Inputs, monkeypatch: pytest.MonkeyPatch
) -> None:
    client: Any = inputs.client
    south, hat_y = 0x130, 17

    def waits() -> float:
        start = time.monotonic()
        inputs.let_go()
        return time.monotonic() - start

    monkeypatch.setattr(window, "LET_GO_SECONDS", 5.0)
    client.events = [(PAD, Event(EV_ABS, hat_y, 1))]  # Down closes nothing.
    inputs.wait(0.01)
    assert waits() < 0.01
    client.events = [(PAD, Event(EV_KEY, south, 1))]  # Back, which is the game's B.
    inputs.wait(0.01)

    # The wait ends with the button, long before its time is over.
    reads: list[int] = []

    def read() -> tuple[bool, list[tuple[Pad, Event]]]:
        reads.append(1)
        return False, [(PAD, Event(EV_KEY, south, 0))] if len(reads) == 3 else []

    client.read = read
    assert waits() < 1
    assert 3 <= len(reads) < 10  # One wait may look twice.

    # A button that stays down ends the wait when the time is over.
    del client.read
    client.events = [(PAD, Event(EV_KEY, south, 1))]
    inputs.wait(0.01)
    monkeypatch.setattr(window, "LET_GO_SECONDS", 0.05)
    assert 0.05 <= waits() < 1

    # The controller goes away with the button down. Nobody holds it then, and
    # the next wait still tells that a controller in use is gone.
    monkeypatch.setattr(window, "LET_GO_SECONDS", 5.0)
    client.leave(PAD)
    assert waits() < 1
    assert inputs.wait(0.01) == ([], False)
    assert inputs.lost_pad
    inputs.wait(0.01)
    assert not inputs.lost_pad


def test_a_lost_desktop_ends_the_wait(inputs: Inputs) -> None:
    inputs.sdl.forever = sdl.QUIT
    assert inputs.wait(5) == ([], True)


def test_waiting_sleeps_even_after_the_window_changed(inputs: Inputs) -> None:
    inputs.sdl.kinds = [sdl.WINDOW_EVENTS[0]]
    start = time.monotonic()
    inputs.wait(5)
    assert time.monotonic() - start < 1  # It is drawn again at once.
    start = time.monotonic()
    inputs.wait(0.1)
    assert time.monotonic() - start >= 0.09
    assert inputs.window_changed  # Until somebody has drawn it.


def test_holding_a_direction_repeats_until_it_is_let_go(inputs: Inputs) -> None:
    client: Any = inputs.client
    client.events = [(PAD, Event(EV_ABS, 17, 1))]
    assert inputs.wait(0.1) == ([Action.DOWN], False)
    assert inputs.wait(0.1) == ([], False)
    assert inputs.wait(1.0) == ([Action.DOWN], False)
    client.events = [(PAD, Event(EV_ABS, 17, 0))]
    assert inputs.wait(0.2) == ([], False)


def test_a_held_direction_moves_faster_the_longer_it_is_held(inputs: Inputs) -> None:
    pauses = [repeat_pause(Action.DOWN, seconds / 10) for seconds in range(40)]
    assert pauses[0] == pytest.approx(1 / window.SLOWEST)
    assert pauses[30] == pauses[39] == pytest.approx(1 / window.FASTEST)
    assert all(later < earlier for earlier, later in itertools.pairwise(pauses[:31]))
    assert repeat_pause(Action.UP, 1.0) == pauses[10]
    # A page or a letter is a long way already.
    for action in (Action.PAGE_DOWN, Action.LETTER_UP):
        assert repeat_pause(action, 0) == repeat_pause(action, 9) == window.REPEAT_EVERY
    # On a setting, Left and Right change its value: a step of the volume is 5%.
    assert repeat_pause(Action.PAGE_DOWN, 9, on_setting=True) == window.VALUE_REPEAT
    assert repeat_pause(Action.PAGE_UP, 0, on_setting=True) == window.VALUE_REPEAT
    assert repeat_pause(Action.DOWN, 0, on_setting=True) == pauses[0]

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


def picture(player: BrowserPlayer, stood: float = 0.0) -> Scene:
    return draw.browser(player.pages, LOOK, stood, player.browser.words())


def rows(scene: Scene) -> list[str]:
    """Return the texts in the rows of a list, a line for each row."""
    lines: dict[float, str] = {}
    for _, y, text in words(scene):
        if LIST_TOP <= y < draw.STATUS_Y:
            lines[y] = lines.get(y, "") + text
    return list(lines.values())


def last_lines(player: BrowserPlayer) -> list[str]:
    """Return the two lines under the list, which have to fit."""
    about, tips = player.browser.words()
    lines = [player.pages.notice or about, tips]
    assert all(icons.width(line, NARROW) <= TEXT_WIDTH for line in lines), lines
    return lines


def test_a_name_too_long_for_its_row_slides_through_it(tmp_path: Path) -> None:
    # 40 characters in a row of 35: five of them slide out, and then it starts over.
    assert [draw.slide(40, 35, at) for at in (0, 1.1, 1.3, 1.5, 2.1, 2.3, 3.3)] == [
        0,
        0,
        0,
        1,
        4,
        5,
        5,
    ]
    assert draw.slide(40, 35, 3.5) == 0
    assert draw.slide(35, 35, 99) == 0
    assert draw.cut("abcdefghij", 6) == "abcd.."
    assert draw.cut("abcdefghij", 6, 2) == "cdef.."
    assert draw.cut("abcdefghij", 6, 4) == "efghij"
    assert draw.cut("abcdef", 6, 4) == "abcdef"

    player = BrowserPlayer(
        touch(tmp_path, f"nintendo_snes/{LONG}.sfc", "nintendo_snes/A Short One.sfc")
    )
    player.go("Super Nintendo")
    player.to(LONG)
    assert len(LONG) == draw.COLUMNS + 12

    def seen(steps: float) -> str:
        scene = picture(player, SLIDE_WAIT + steps * SLIDE_STEP)
        # The list has its system as the title. The line below it does not say it again.
        assert words(scene)[0][2] == "Super Nintendo"
        short, long = rows(scene)
        assert short == "A Short One"
        return long

    assert seen(-5) == LONG[:33] + ".."
    assert seen(2.5) == LONG[2:35] + ".."
    # The region has narrow letters, so the end shows after ten characters.
    assert seen(12.5) == LONG[10:]
    player.press(Action.UP)  # A name without the cursor stands still.
    assert seen(2.5) == LONG[:33] + ".."
    assert last_lines(player)[0] == ""


def row_of(row: Row, stood: float) -> list[tuple[float, float, str, int]]:
    """Return the texts of a list's only row: their place, and how wide a letter is."""
    pages = Pages(lambda _: Page("Title", [row], room=16), "home")
    scene = draw.browser(pages, LOOK, stood, ("", ""))
    texts = [part for part in scene.parts if part[0] == "text" and part[2] == LIST_TOP]
    return [(x, y, text, letter) for _, x, y, text, _, letter in texts]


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
    label: str, name: str, tags: str
) -> None:
    shown = [(text, letter) for *_, text, letter in row_of(Row(label, game=GAME), 0)]
    assert shown == [(name, 8), *([(tags, NARROW)] if tags else [])]
    # Only a game has them: "Arcade (MAME)" is a system.
    assert [text for *_, text, _ in row_of(Row(label), 0)] == [label]


@pytest.mark.parametrize("favorite", [False, True])
@pytest.mark.parametrize("tags", ["", " (USA)", " (USA) (En,Fr,De,Es,It) (Rev 1) (Beta) (Proto)"])
@pytest.mark.parametrize("length", range(1, 60, 3))
def test_a_row_never_shows_more_than_it_has_room_for(
    length: int, tags: str, favorite: bool
) -> None:
    whole, seen = "N" * length + tags, [""]
    end = draw.WIDTH - draw.MARGIN - (icons.HEART_WIDTH + 5) * favorite

    def shown(steps: float) -> str:
        texts = row_of(Row(whole, game=GAME, heart=favorite), SLIDE_WAIT + steps * SLIDE_STEP)
        assert all(x + letter * len(text) <= end for x, _, text, letter in texts)
        return "".join(text for *_, text, _ in texts)

    # It loses a character at a time, until its end shows. There it stands for a while.
    while seen[-1] in ("", *[text for text in seen if text.endswith("..")]):
        seen.append(shown(len(seen) - 0.5))
        assert whole[len(seen) - 2 :].startswith(seen[-1].removesuffix(".."))
    assert whole.endswith(seen[-1])
    assert shown(len(seen)) == seen[-1]


def test_the_last_line_names_the_buttons_that_are_not_found_by_trying(tmp_path: Path) -> None:
    touch(tmp_path, *(f"nintendo_snes/{name}.sfc" for name in ("Alpha", "Beta", "Hacks/Gamma")))
    touch(tmp_path, *(f"sega_smd/Game {number:02}.md" for number in range(20)))
    LISTS.change(lambda _: Lists(("nintendo_snes/Alpha.sfc",), ("nintendo_snes/Beta.sfc",)))
    player = BrowserPlayer(tmp_path)
    remove = f"{icons.SELECT} Remove   {icons.FAVORITE}"

    def seen(*actions: Action) -> list[str]:
        player.press(*actions)
        return last_lines(player)

    assert seen() == ["", ""]  # Confirm and Back are found by trying.
    # In Favorites. They and Recents mix the systems, so the line above names it.
    assert seen(Action.CONFIRM) == ["Super Nintendo", f"{remove} By system"]
    # The first press asks, in the line above. The tip stays.
    assert seen(Action.REMOVE) == [REMOVE, f"{remove} By system"]
    # Top toggles grouping by system; the tip switches and the counter still counts games.
    assert seen(Action.FAVORITE) == ["Grouped by system", f"{remove} By name"]
    assert "1/1" in [text for *_, text in words(picture(player))]
    assert rows(picture(player))[0] == "Super Nintendo1"
    assert seen(Action.FAVORITE) == ["Sorted by name", f"{remove} By system"]
    player.press(Action.BACK)
    player.go("Recents")
    assert seen() == ["Super Nintendo", f"{remove} Favorite"]
    # A folder in the list of a system, which fits on the screen.
    player.press(Action.BACK)
    player.go("Super Nintendo")
    assert seen() == ["", ""]
    assert seen(Action.DOWN) == ["", f"{icons.SELECT} Unfavorite"]  # Alpha, a favorite.
    assert seen(Action.DOWN) == ["", f"{icons.FAVORITE} Favorite"]  # Beta is none.
    # A list that is longer than the screen: the buttons that go through it faster.
    player.press(Action.BACK)
    player.go("Mega Drive / Genesis")
    faster = f"{icons.L} {icons.R} Next letter   {icons.SIDES} Page"
    assert seen() == [faster, f"{icons.FAVORITE} Favorite"]
    player.press(Action.BACK)
    player.app.volume = "100%"
    player.go("Settings")
    assert seen() == ["", ""]  # Signal Position.
    player.go("Audio")
    assert seen() == ["", ""]  # The volume.
    # The value stands at the end of its row, between arrows under the cursor.
    assert rows(picture(player)) == ["Volume< 100% >", "SoundOn"]
    player.pages.message = "The game did not start."
    assert words(picture(player))[-2][2] == " Close"


def test_a_question_has_the_buttons_picture_and_another_color(tmp_path: Path) -> None:
    player = BrowserPlayer(tmp_path)
    player.press(Action.UP, Action.CONFIRM)
    assert last_lines(player)[0] == EXIT
    (asked,) = (part for part in picture(player).parts if part[0] == "text" and "again" in part[3])
    assert asked[4] == LOOK.accent


def test_a_list_with_two_emulators_has_the_lines_of_every_other_list(tmp_path: Path) -> None:
    long = "A Folder With A Name Of 33 Letters"
    touch(tmp_path, *(f"nintendo_n64/Game {number:02}.z64" for number in range(20)))
    touch(tmp_path, f"nintendo_n64/{long}/Game.z64")
    LISTS.change(lambda _: Lists(("nintendo_n64/Game 00.z64",)))
    player = BrowserPlayer(tmp_path)

    def title() -> list[str]:
        return [text for _, y, text in words(picture(player)) if y == draw.TITLE_Y]

    faster = f"{icons.L} {icons.R} Next letter   {icons.SIDES} Page"
    switch, favorite = f"{icons.EMULATOR} Emulator", f"{icons.FAVORITE} Favorite"
    player.go("Nintendo 64")
    assert title() == ["Nintendo 64", "Mupen64Plus  1/21"]
    assert last_lines(player) == [faster, switch]  # A folder cannot be a favorite.
    player.press(Action.EMULATOR, Action.DOWN)
    assert title() == ["Nintendo 64", "gopher64  2/21"]
    assert last_lines(player) == [faster, f"{icons.SELECT} Unfavorite   {switch}"]
    player.press(Action.DOWN)
    assert last_lines(player) == [faster, f"{favorite}   {switch}"]
    # A long name leaves no room for the emulator. The button is still there.
    player.press(Action.UP, Action.UP, Action.CONFIRM)
    assert title()[0] == long
    assert not any("gopher64" in text for text in title())
    assert last_lines(player) == ["", f"{favorite}   {switch}"]


def test_positions_not_letters(inputs: Inputs) -> None:
    client: Any = inputs.client
    client.events = [(PAD, Event(EV_KEY, 0x131, 1)), (PAD, Event(EV_KEY, 0x130, 1))]
    assert inputs.wait(0.1)[0] == [Action.CONFIRM, Action.BACK]


def test_a_controller_in_use_that_goes_away_is_noticed(inputs: Inputs) -> None:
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


def test_a_controller_from_before_the_last_game_does_not_count(inputs: Inputs) -> None:
    client: Any = inputs.client
    client.events = [(PAD, Event(EV_KEY, 0x131, 1)), (PAD, Event(EV_KEY, 0x131, 0))]
    inputs.wait(0.01)
    inputs.forget()  # A game ended.
    client.leave(PAD)
    inputs.wait(0.01)
    assert not inputs.lost_pad


def test_a_last_press_and_the_leaving_can_arrive_together(inputs: Inputs) -> None:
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
    shown, canvas = Window.__new__(Window), Canvas()
    shown.sdl, shown.renderer = canvas, None
    shown.size = lambda: (2560, 240)  # type: ignore[method-assign]
    scene = Scene()
    scene.preview = (25, -3, 1.0)  # A fortieth to the right, three lines up.
    scene.box(0, 0, 320, 240, (0, 0, 0))
    scene.preview = (0, 0, 0.5)  # Half as wide, around the middle.
    scene.box(0, 0, 320, 240, (0, 0, 0))
    scene.box(160, 10, 80, 1, (0, 0, 0))
    shown.show(scene, Area(0, 0, 2560, 240), 1.0)
    assert canvas.boxes == [
        (0, 0, 2560, 240),  # The scene's own color, which stays in its place.
        (64, -3, 2560, 240),
        (640, 0, 1280, 240),
        (1280, 10, 320, 1),
    ]


def test_left_and_right_repeat_slowly_on_a_setting(inputs: Inputs) -> None:
    client: Any = inputs.client
    inputs.on_setting = True
    client.events = [(PAD, Event(EV_ABS, 16, 1))]
    began = time.monotonic()
    assert inputs.wait(0.01) == ([Action.PAGE_DOWN], False)
    # Held, it repeats, but more slowly than the cursor: a step of the volume is 5%.
    assert inputs.wait(0.3) == ([], False)
    assert inputs.wait(1.0) == ([Action.PAGE_DOWN], False)
    assert inputs.wait(1.0) == ([Action.PAGE_DOWN], False)
    assert time.monotonic() - began >= window.REPEAT_DELAY + window.VALUE_REPEAT
    # The triggers and a press of the left stick have no meaning of their own.
    client.events = [
        (PAD, Event(EV_ABS, 16, 0)),
        *((PAD, Event(EV_ABS, axis, 255)) for axis in (2, 5)),
        (PAD, Event(EV_KEY, 317, 1)),
    ]
    assert inputs.wait(0.3) == ([], False)


def test_a_volume_chosen_on_the_tv_is_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[int] = []
    heard: list[int] = []
    monkeypatch.setattr(tv, "report_settings", lambda: told.append(settings.load().volume))
    settings.change(library=str(tmp_path))
    session = Session(tv.WindowOutput())
    session.audio = SimpleNamespace(sink="tv", set_volume=heard.append)  # type: ignore[assignment]
    player = Player(Loop(monkeypatch, session).app.browser.pages)
    player.go("Settings", "Audio")
    assert player.values == {"Volume": "100%", "Sound": "On"}
    player.press(Action.CONFIRM)  # The button that confirms changes no volume.
    assert told == []
    player.press(Action.PAGE_DOWN, Action.PAGE_DOWN)
    assert player.values["Volume"] == "110%"
    assert told == [105, 110]
    # Sound that is off is no setting.
    for now, volume in (("Off", 0), ("On", 110)):
        player.go("Sound")
        assert (player.values["Sound"], heard[-1]) == (now, volume)
    # Turning the volume brings the sound back, also at its end, where the volume stays.
    settings.change(volume=150)
    player.go("Sound")
    player.to("Volume")
    player.press(Action.PAGE_DOWN)
    assert player.values == {"Volume": "150%", "Sound": "On"}
    assert (told, heard[-1]) == ([105, 110], 150)

    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(paths, "write_atomic", full)
    player.press(Action.PAGE_UP)
    assert "No space left" in str(player.pages.message)
    assert (player.values["Volume"], told) == ("150%", [105, 110])
    # With the sound on the PC, the Audio list has nothing to show, and closes.
    session.audio.sink = None
    assert player.title == "Settings"

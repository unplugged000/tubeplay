"""The in-game menu, the overlay that shows it, and the game that it talks to."""

import os
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.player import GAME, MenuPlayer, capture, words
from tests.test_controllers import XPAD, XPAD_SDL
from tests.test_tv import LOOK, PAD, FakeClient, FakeSdl
from tubeplay.base import paths, settings
from tubeplay.base.settings import Handheld, Scaler
from tubeplay.base.timing import GameTiming, make_mode
from tubeplay.crt.picture import Area, Picture
from tubeplay.games import core_options, recomps, states
from tubeplay.games.cheats import Cheat
from tubeplay.games.library import Game
from tubeplay.games.systems import BY_FOLDER, RECOMPS
from tubeplay.input import controllers
from tubeplay.input.evdev import EV_KEY, Event
from tubeplay.play import retroarch
from tubeplay.play.overlay import (
    CAPTURE_BYTES,
    CAPTURE_H,
    CAPTURE_W,
    HEADER_SIZE,
    MAGIC,
    MENU_BYTES,
    Overlay,
    capture_area,
)
from tubeplay.play.stage import Stage
from tubeplay.screens import draw, icons, window
from tubeplay.screens.draw import COLUMNS, FOOTER, MARGIN, SLIDE_STEP, SLIDE_WAIT, WIDTH, Scene
from tubeplay.screens.window import Action

AGAIN, DELETE = f"{icons.CONFIRM} again: ", f"{icons.SELECT} again: delete Slot "
TWO = (Cheat("Infinite Lives", "AA"), Cheat("Infinite Energy", "BB+CC"))
# A system whose games have a menu entry of every kind, with 2 discs and a cheat.
EVERY = {"game": GAME, "drive": (0, 2)}


@pytest.fixture(autouse=True)
def own_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "CORE_OPTIONS", tmp_path / "core-options")


def scene(player: MenuPlayer, stood: float = 0.0) -> Scene:
    return draw.menu(player.pages, LOOK, stood)


def row_texts(player: MenuPlayer, row: int, steps: float = -1) -> list[str]:
    """Return the texts of a row, after the cursor stood while a name slid some steps."""
    y = draw.MENU_TOP + row * draw.MENU_ROW + 5
    shown = scene(player, max(0.0, SLIDE_WAIT + steps * SLIDE_STEP) if steps >= 0 else 0.0)
    return [text for _, at, text in words(shown) if at == y]


def test_the_first_list_names_the_buttons_that_run_the_game_faster(tmp_path: Path) -> None:
    player = MenuPlayer(tmp_path)
    assert player.page.notes == ((f"{icons.SELECT}+{icons.R2} Faster", "dim"),)
    # The wrapper core does it, and a system without options has none.
    bare = Game(BY_FOLDER["nintendo_gbc"], Path("Game.gbc"), "Game")
    assert bool(MenuPlayer(tmp_path, game=bare).page.notes) is bool(bare.system.offered)


def test_the_first_list_and_its_questions(tmp_path: Path) -> None:
    player = MenuPlayer(tmp_path)
    assert player.labels == [
        *("Resume", "Save State", "Load State", "Core Options"),
        *("Settings", "Console Reset", "Relaunch", "Close Game"),
    ]
    player.press(Action.CONFIRM, Action.BACK)
    assert player.did == ["resume", "resume"]
    player.go("Core Options")
    assert player.title == "Core Options"
    player.press(Action.BACK)
    assert player.row.label == "Core Options"
    player.did.clear()
    for label, does, did in (
        ("Console Reset", "reset the console", "reset"),
        ("Relaunch", "relaunch the game", "relaunch"),
        ("Close Game", "close the game", "close"),
    ):
        # The first press asks, because the game's progress would be lost.
        player.go(label)
        assert (player.pages.notice, player.pages.danger, player.did) == (AGAIN + does, True, [])
        # Anything else is an answer too: no.
        player.press(Action.DOWN)
        assert (player.pages.notice, player.pages.danger) == ("", False)
        player.press(Action.UP, Action.CONFIRM)
        # Other news took the place of the question.
        player.pages.say("Controller disconnected")
        player.press(Action.CONFIRM)
        assert (player.pages.notice, player.did) == (AGAIN + does, [])
        player.press(Action.CONFIRM)
        assert player.did.pop() == did


def test_every_text_has_room_and_keeps_away_from_the_edges(tmp_path: Path) -> None:
    """A TV hides them. The rows' text begins and ends where that of the TV browser does."""
    long = [Cheat(f"Infinite Lives in Every Stage {n}", f"{n}") for n in range(20)]
    player = MenuPlayer(tmp_path, *long, drive=(0, 2))
    player.app.volume = "100%"
    for place in ("main", "save", "load", "discs", "cheats", "options", "settings"):
        player.pages.restart()
        if place != "main":
            player.pages.open(place)
        assert icons.width(player.page.tips) <= draw.TEXT_WIDTH, place
        for _ in player.page.rows:
            for x, _, text in words(scene(player)):
                assert x >= MARGIN, (place, text)
                assert x + 8 * len(text) <= WIDTH - MARGIN, (place, text)
            for button in (Action.CONFIRM, Action.REMOVE):
                if player.row.sure or (player.row.sure_remove and button is Action.REMOVE):
                    player.press(button)
                    assert icons.width(player.pages.notice) <= draw.TEXT_WIDTH, place
            player.press(Action.DOWN)


def test_all_entries_stand_above_the_last_line(tmp_path: Path) -> None:
    player = MenuPlayer(tmp_path, *TWO, drive=(0, 2))
    assert len(player.labels) == 10
    player.press(Action.UP)  # Around to the last.
    (bar,) = (part for part in scene(player).parts if part[0] == "box" and part[5] == LOOK.bar)
    assert (bar[1], bar[4]) == (draw.LEFT, 16)
    assert bar[2] + bar[4] <= FOOTER


def test_a_game_with_several_discs_can_change_them(tmp_path: Path) -> None:
    assert "Change Disc" not in MenuPlayer(tmp_path, drive=(0, 1)).labels
    player = MenuPlayer(tmp_path, drive=(1, 3))
    assert player.values["Change Disc"] == "2/3"
    player.go("Change Disc")
    assert player.labels == ["Disc 1", "Disc 2", "Disc 3"]
    assert player.row.label == "Disc 2"  # On the disc that is in the drive.
    assert player.values == {"Disc 1": "", "Disc 2": "In the drive", "Disc 3": ""}
    player.press(Action.CONFIRM)
    assert player.pages.notice == "Disc 2 is in the drive"
    assert player.did == []
    player.press(Action.DOWN)
    assert player.pages.notice == ""

    def wanted() -> tuple[int, ...]:
        return struct.unpack_from("<I", (tmp_path / "overlay.bin").read_bytes(), 60)

    player.press(Action.CONFIRM)
    # The tray opens while the game runs. The number counts from 1: 0 is no wish.
    assert (wanted(), player.did) == ((3,), ["resume"])
    player.press(Action.DOWN, Action.CONFIRM)  # Around to the first.
    assert wanted() == (1,)
    player.press(Action.BACK)
    assert player.row.label == "Change Disc"


def test_the_disc_list_shows_the_end_of_a_long_name(tmp_path: Path) -> None:
    long = "Metal Gear Solid - Integral (Japan) (En,Ja) (Disc 2) (Rev 1)"
    names = ["Short (Disc 1)", long, *[f"Disc {n}" for n in range(3, 13)]]
    player = MenuPlayer(tmp_path, drive=(0, 12))
    player.session.library.discs = lambda game: names  # type: ignore[method-assign]  # noqa: ARG005
    player.go("Change Disc")
    player.press(Action.DOWN)
    under = [text for _, y, text in words(scene(player)) if draw.UNDER_LIST <= y < FOOTER]
    assert " ".join(under).endswith("(Disc 2) (Rev 1)")
    # Twelve discs do not fit: the list follows the cursor.
    player.press(Action.UP, Action.UP)
    assert (player.level.cursor, player.level.top) == (11, 4)
    # The drive says something else than the playlist, and the list goes by it.
    player.running.drive = (0, 2)
    assert player.labels == ["Disc 1", "Disc 2"]
    assert player.level.cursor == 1


def test_cheats_are_switched_one_by_one_and_off_all_at_once(tmp_path: Path) -> None:
    assert "Cheats" not in MenuPlayer(tmp_path).labels
    player = MenuPlayer(tmp_path, *TWO, Cheat("Level Select", "DD"))
    assert player.values["Cheats"] == ""
    player.go("Cheats")
    player.press(Action.REMOVE)
    assert player.pages.notice == "No cheat is on"
    assert player.running.did == []
    player.press(Action.CONFIRM)
    assert player.values["Infinite Lives"] == "On"
    assert "No cheat" not in player.pages.notice
    player.press(Action.UP, Action.CONFIRM)  # Around to the last.
    player.press(Action.CONFIRM)  # Off again.
    assert player.running.did == ["cheats AA", "cheats AA DD", "cheats AA"]
    player.press(Action.CONFIRM, Action.BACK)
    assert player.values["Cheats"] == "2 on"
    # The cursor is where it was, and Select switches every cheat off.
    player.press(Action.CONFIRM)
    assert player.row.label == "Level Select"
    player.press(Action.REMOVE)
    assert player.pages.notice == "All cheats are off"
    assert set(player.values.values()) == {"Off"}
    # The wrapper core reads the codes when it hears of a change.
    (heard,) = struct.unpack_from("<I", (tmp_path / "overlay.bin").read_bytes(), 56)
    assert heard == len(player.running.did) == 5


def test_a_cheat_that_cannot_be_switched_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    player = MenuPlayer(tmp_path, *TWO)
    monkeypatch.setattr(player.session, "switch_cheats", lambda *_: "Too many cheats are on")
    player.go("Cheats", "Infinite Energy")
    assert (player.pages.notice, player.pages.danger) == ("Too many cheats are on", True)
    assert player.values["Infinite Energy"] == "Off"


def test_a_long_list_of_cheats_is_paged_through(tmp_path: Path) -> None:
    player = MenuPlayer(tmp_path, *[Cheat(f"Cheat {n}", str(n)) for n in range(1, 31)])
    player.go("Cheats")

    def moves(*steps: tuple[Action, tuple[int, int]]) -> None:
        for action, place in steps:
            player.press(action)
            assert (player.level.cursor, player.level.top) == place, action

    moves((Action.PAGE_DOWN, (8, 1)), (Action.LETTER_DOWN, (16, 9)))
    moves((Action.LETTER_DOWN, (24, 17)))
    moves((Action.LETTER_DOWN, (29, 22)), (Action.LETTER_DOWN, (29, 22)))  # Not past the last.
    moves((Action.DOWN, (0, 0)), (Action.PAGE_UP, (0, 0)))
    moves((Action.UP, (29, 22)), (Action.PAGE_UP, (21, 21)))
    # The game's cheats are gone while their list is open: back to the first one.
    player.session.cheats = []
    assert player.title == "Game"


def test_save_and_load_lists(tmp_path: Path) -> None:
    player = MenuPlayer(tmp_path)
    folder = player.menu.states
    for slot, when in ((1, 1_700_000_000), (5, 1_700_001_000)):
        states.state_path(folder, GAME.name, slot).write_bytes(b"a state")
        os.utime(states.state_path(folder, GAME.name, slot), (when, when))
    # Load State: the cursor lands on the newest slot.
    player.go("Load State")
    assert player.level.cursor == 5
    # The first press asks: the game goes back to where it was then.
    player.press(Action.CONFIRM)
    assert (player.pages.notice, player.pages.danger) == (f"{AGAIN}load Slot 5", True)
    player.press(Action.UP, Action.DOWN, Action.CONFIRM)
    # Select asks about something else, and that is no answer to the first question.
    player.press(Action.REMOVE)
    assert player.pages.notice == f"{DELETE}5"
    assert ("Deletes slot", "danger") in player.page.notes
    player.press(Action.CONFIRM)
    assert player.pages.notice == f"{AGAIN}load Slot 5"
    assert ("Deletes slot", "danger") not in player.page.notes
    assert player.running.did == []
    player.press(Action.CONFIRM)
    assert (player.running.did, player.did) == (["load 5"], ["resume"])
    assert player.pages.notice == ""

    player.press(Action.DOWN, Action.CONFIRM)
    assert player.pages.notice == "Slot 6 is empty"
    assert player.running.did == ["load 5"]

    # Save State remembers the last slot, and an empty one needs no question.
    player.press(Action.BACK, Action.UP, Action.CONFIRM)
    assert (player.title, player.level.cursor) == ("Save State", 5)
    assert ("Overwrites slot", "accent") in player.page.notes
    player.press(Action.DOWN, Action.DOWN)
    assert player.page.notes == ()
    player.did.clear()
    player.press(Action.CONFIRM)
    assert player.running.did == ["load 5", "save 7"]
    assert player.did == ["draw"]  # It says that it is saving while it is.
    assert player.pages.notice == "Saved to Slot 7"
    assert player.page.rows[7].used


def test_a_save_state_keeps_the_picture_of_its_own_moment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    player = MenuPlayer(tmp_path)
    red, blue = (200, 0, 0), (0, 0, 200)

    def shown() -> tuple[int, ...]:
        preview = player.page.preview
        assert preview is not None
        return tuple(preview[2][:3])

    for colour in (red, blue):
        player.menu.open()
        assert player.page.preview is None
        assert player.page.placeholder == "Paused"
        capture(player.overlay, colour)
        assert shown() == colour
        player.go("Save State")
        player.press(Action.CONFIRM)
        assert player.pages.notice == "Saved to Slot 0"
        assert shown() == colour

    # Without a picture, or with a full disk, the state counts.
    monkeypatch.setattr("tubeplay.screens.menu.CAPTURE_SECONDS", 0.0)
    player.menu.open()
    player.go("Save State")
    player.press(Action.DOWN, Action.CONFIRM)
    assert player.pages.notice == "Saved to Slot 1"
    assert (player.page.preview, player.page.placeholder) == (None, "No screenshot")

    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(states, "write_png", full)
    capture(player.overlay, red)
    player.press(Action.CONFIRM)
    assert player.pages.notice == "Saved Slot 1 (no screenshot)"
    # And a game that does not write its state is not said to have saved.
    monkeypatch.setattr("tubeplay.screens.menu.SAVE_SECONDS", 0.05)
    player.running.saves = False
    player.press(Action.CONFIRM)
    assert (player.pages.notice, player.pages.danger) == ("Could not save Slot 1", True)


def test_delete_requires_two_presses_and_cancels_on_move(tmp_path: Path) -> None:
    player = MenuPlayer(tmp_path)
    state = states.state_path(player.menu.states, GAME.name, 2)
    shot = states.screenshot_path(player.menu.states, GAME.name, 2)
    state.write_bytes(b"data")
    shot.write_bytes(b"data")
    player.go("Save State")
    player.press(Action.DOWN, Action.DOWN, Action.REMOVE)
    assert (player.pages.notice, player.pages.danger) == (f"{DELETE}2", True)
    # Moving cancels it, and an empty slot has nothing to delete.
    player.press(Action.DOWN, Action.REMOVE)
    assert player.pages.notice == "Slot 3 is already empty"
    player.press(Action.UP, Action.REMOVE)
    player.pages.say("Controller disconnected")
    player.press(Action.REMOVE)  # It asks again instead of deleting.
    assert state.exists()
    player.press(Action.REMOVE)
    assert (player.pages.notice, player.pages.danger) == ("Deleted Slot 2", False)
    assert not state.exists() and not shot.exists()
    assert not player.page.rows[2].used


def test_a_slot_that_cannot_be_deleted_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object) -> None:
        raise OSError(30, "Read-only file system")

    player = MenuPlayer(tmp_path)
    states.state_path(player.menu.states, GAME.name, 0).write_bytes(b"data")
    monkeypatch.setattr(states, "delete_slot", refuse)
    player.go("Save State")
    player.press(Action.REMOVE, Action.REMOVE)
    assert (player.pages.notice, player.pages.danger) == ("Could not delete Slot 0", True)


@pytest.mark.parametrize("place", ["main", "discs", "options", "settings"])
def test_a_short_list_has_no_pages_to_turn(tmp_path: Path, place: str) -> None:
    """Left, Right and the shoulder buttons change a value there, if anything."""
    player = MenuPlayer(tmp_path, *TWO, drive=(0, 3))
    if place != "main":
        player.pages.open(place)
    for start in (0, 1):
        for button in (
            *(Action.PAGE_DOWN, Action.PAGE_UP),
            *(Action.LETTER_DOWN, Action.LETTER_UP),
        ):
            player.press(button)
            assert player.level.cursor == start, button
        player.press(Action.DOWN)


def test_only_the_cheats_keep_their_cursor(tmp_path: Path) -> None:
    player = MenuPlayer(tmp_path, *TWO)
    for name, cursor in (("Core Options", 0), ("Cheats", 1)):
        player.go(name)
        player.press(Action.DOWN, Action.BACK, Action.CONFIRM)
        assert (player.title, player.level.cursor) == (name, cursor)
        player.press(Action.BACK)


def test_the_menu_is_a_full_picture(tmp_path: Path) -> None:
    player = MenuPlayer(tmp_path, *TWO, drive=(0, 2))
    capture(player.overlay, (64, 128, 192))
    frames = {draw.pixels(scene(player))}
    for place in ("save", "load", "discs", "cheats", "options", "settings"):
        player.pages.restart()
        player.pages.open(place)
        frames.add(draw.pixels(scene(player)))
    assert len(frames) == 7
    assert {len(frame) for frame in frames} == {MENU_BYTES}


def option(key: str, label: str, *values: str) -> str:
    """Return an option as native/libretro/coreoptions.c writes it. It starts with its default."""
    lines = [f"option\t{key}\t{values[0].lower()}\t0\t{label}\tAbout it."]
    return "\n".join([*lines, *(f"value\t{one.lower()}\t{one}" for one in values)]) + "\n"


def test_core_options_change_in_the_game_and_are_kept(tmp_path: Path) -> None:
    player = MenuPlayer(tmp_path)
    player.running.live_options.write_text(
        option("sound", "Audio", "Gaussian", "Sinc", "None") + option("one", "Only", "Value")
    )
    player.go("Core Options")
    ends = ["Change for This Game", "Reset to Defaults"]
    assert (player.labels, player.page.right) == (["Audio", "Only", *ends], "Super Nintendo")

    def kept() -> tuple[dict[str, str], bool]:
        return core_options.saved_map(GAME, "A Core")

    def live() -> str:
        return str(player.running.live_choices.read_text())

    # Right and the button that confirms go on, Left goes back, and around.
    for action, name in (
        (Action.PAGE_DOWN, "Sinc"),
        (Action.CONFIRM, "None"),
        (Action.PAGE_DOWN, "Gaussian"),
        (Action.PAGE_UP, "None"),
    ):
        player.press(action)
        assert player.values["Audio"] == name
        assert live() == f"sound\t{name.lower()}\none\tvalue\n"
    assert kept() == ({"sound": "none"}, False)
    player.press(Action.DOWN, Action.PAGE_DOWN)  # There is nothing else to choose.
    assert player.values["Only"] == "Value"

    # From now on for this game only, and then as the others again.
    player.go("Change for This Game")
    assert player.pages.notice == "Changes now apply to this game only"
    assert (player.page.right, player.row.label) == ("This game", "Use System Options")
    player.press(Action.UP, Action.UP, Action.PAGE_UP)
    assert (player.values["Audio"], kept()) == ("Sinc", ({"sound": "sinc", "one": "value"}, True))
    player.go("Use System Options")
    assert player.pages.notice == "Using system options"
    assert (player.values["Audio"], kept()) == ("None", ({"sound": "none"}, False))
    assert live().startswith("sound\tnone")
    player.go("Reset to Defaults")
    assert player.pages.notice == "Reset to defaults"
    assert (player.values["Audio"], kept()) == ("Gaussian", ({}, False))
    assert live().startswith("sound\tgaussian")
    (heard,) = struct.unpack_from("<I", (tmp_path / "overlay.bin").read_bytes(), 56)
    assert heard == 7  # Each change, and not the step to a list of its own.
    player.press(Action.BACK)
    assert player.row.label == "Core Options"


def test_core_options_that_cannot_be_kept_say_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    player = MenuPlayer(tmp_path)
    player.running.live_options.write_text(option("sound", "Audio", "Gaussian", "Sinc"))
    monkeypatch.setattr(paths, "write_atomic", full)
    player.go("Core Options")
    player.press(Action.PAGE_DOWN)
    assert player.pages.danger
    assert "could not be saved" in player.pages.notice
    assert icons.width(player.pages.notice) <= draw.TEXT_WIDTH
    assert player.values["Audio"] == "Gaussian"


def test_tubeplays_settings_change_in_the_menu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def player_of(system: str, name: str) -> MenuPlayer:
        player = MenuPlayer(tmp_path, game=Game(BY_FOLDER[system], Path(name), "Game"))
        player.app.volume = "100%"
        player.go("Settings")
        return player

    def fixed(player: MenuPlayer, label: str) -> str:
        """Return why a setting cannot change here, or nothing."""
        (row,) = (row for row in player.page.rows if row.label == label)
        assert (row.step is None) is (row.value == "-")
        return "" if row.step else row.info

    settings.change(gba_picture=Handheld.FULL)
    player = player_of("nintendo_snes", "Game.sfc")
    assert player.values == {"Filter": "Off", "Volume": "100%", "Sound": "On", "Rumble": "50%"}
    # Right and the button that confirms go on, Left goes back, and around.
    for action, name in (
        (Action.PAGE_DOWN, "SNES Composite"),
        (Action.CONFIRM, "Genesis Composite"),
        (Action.PAGE_UP, "SNES Composite"),
    ):
        player.press(action)
        assert player.values["Filter"] == name
    assert settings.load().filters == {"nintendo_snes": "snes-composite"}
    player.press(Action.PAGE_UP, Action.PAGE_UP)
    assert player.values["Filter"] == "NTSC Notch + Low"
    player.to("Volume")
    player.press(Action.PAGE_DOWN)
    player.go("Sound")
    assert player.app.did == [("volume", 1), ("mute", 0)]
    # The rumble ends at none and at all of it.
    player.to("Rumble")
    player.press(Action.PAGE_UP)
    assert (player.values["Rumble"], settings.load().rumble) == ("40%", 40)
    player.press(*[Action.PAGE_UP] * 9)
    assert player.values["Rumble"] == "Off"
    player.press(*[Action.PAGE_DOWN] * 12)
    assert player.values["Rumble"] == "100%"
    # Where a filter does nothing, the row says so, and why. It cannot change there.
    monkeypatch.setattr(player.session, "cable_filter_on", lambda: True)
    assert fixed(player, "Filter") == settings.CORE_FILTER_ON
    player.to("Filter")
    player.press(Action.CONFIRM, Action.PAGE_UP, Action.PAGE_DOWN)
    assert settings.load().filters == {"nintendo_snes": "ntsc-notch-low"}
    assert "higher resolutions" in fixed(player_of("nintendo_n64", "Game.z64"), "Filter")

    # Handhelds have a Scaling row; FSR leaves nothing for an analog filter.
    player = player_of("nintendo_gba", "Game.gba")
    assert (player.values["Filter"], player.values["Scaling"]) == ("Off", "Box (even)")
    player.to("Scaling")
    for name, key in (
        ("Sharp (Lanczos)", "sharp"),
        ("Edge-adaptive (FSR)", "fsr"),
        ("Box (even)", "box"),
    ):
        player.press(Action.PAGE_DOWN)
        assert player.values["Scaling"] == name
        assert settings.load().handheld_scaler == Scaler(key)
        assert ("FSR" in fixed(player, "Filter")) is (key == "fsr")
    settings.change(gba_picture=Handheld.ORIGINAL)
    assert fixed(player, "Scaling") == "Applies when shown full screen."
    # The sound comes from the PC: there is nothing to set on the TV.
    player.app.volume = ""
    assert player.labels == ["Filter", "Scaling", "Rumble"]


@pytest.mark.parametrize("has_states", [False, True])
def test_the_menu_of_a_recomp(tmp_path: Path, has_states: bool) -> None:
    """Not the game's own settings: a controller does not get through them safely."""
    quick = recomps.TWINE.quick_save if has_states else None
    running: Any = Stage.__new__(Stage)
    running.launch = SimpleNamespace(spec=SimpleNamespace(quick_save=quick, reset=""))
    player = MenuPlayer(
        tmp_path, game=Game(RECOMPS, Path(recomps.TWINE.key), "A Game"), running=running
    )
    assert player.labels == [
        "Resume",
        *(("Save State", "Load State") if has_states else ()),
        *("Settings", "Relaunch", "Close Game"),
    ]


def test_names_and_values_slide_under_the_cursor(tmp_path: Path) -> None:
    player = MenuPlayer(tmp_path)
    player.running.live_options.write_text(
        option("a", "Reduce Slowdown (Hack, Unsafe)", "Compatible", "Off")
        + option("b", "Color Palette", "FBX's NES Classic (fixed)", "Default")
        + option("c", "Very Long Option Name (Relaunch)", "Very Long Option Value Name", "B")
        + option("d", "Hi-Res Blending", "Merge", "Off")
    )
    player.go("Core Options")

    # A long name slides while the cursor is there. Its short value stays put.
    assert scene(player).slides
    assert row_texts(player, 0) == ["Reduce Slowdown (H..", "< Compatible >"]
    assert row_texts(player, 0, 2.5) == ["duce Slowdown (Hac..", "< Compatible >"]
    assert row_texts(player, 1, 2.5) == ["Color Palette", "FBX's NES Classic (.."]
    assert row_texts(player, 0, 10.5) == ["wdown (Hack, Unsafe)", "< Compatible >"]
    # A long value slides between its arrows.
    player.press(Action.DOWN)
    assert row_texts(player, 1) == ["Color Palette", "< FBX's NES Class.. >"]
    assert row_texts(player, 1, 8.5) == ["Color Palette", "< S Classic (fixed) >"]
    player.press(Action.PAGE_DOWN)
    assert row_texts(player, 1) == ["Color Palette", "< Default >"]
    assert not scene(player).slides
    # Both slide, and leave a column between them.
    player.press(Action.DOWN)
    name, value = row_texts(player, 2, 5.5)
    assert value.startswith("< ") and value.endswith(" >")
    assert len(name) + len(value) < COLUMNS
    for _ in range(3):
        player.press(Action.DOWN)
        assert not scene(player).slides


def test_a_long_cheat_slides_and_ends_where_the_others_do(tmp_path: Path) -> None:
    long = "Infinite Energy for Player One and Player Two in Every Stage"
    player = MenuPlayer(tmp_path, Cheat(long, "AA"), Cheat("Short Cheat", "BB"))
    player.go("Cheats")
    room = COLUMNS - 1 - len("Off")
    assert row_texts(player, 0) == [long[: room - 2] + "..", "Off"]
    assert row_texts(player, 0, 3.5) == [long[3 : 3 + room - 2] + "..", "Off"]
    assert row_texts(player, 0, len(long) - room + 0.5) == [long[-room:], "Off"]
    player.press(Action.CONFIRM, Action.DOWN)
    assert row_texts(player, 0, 5.5) == [long[: room - 2] + "..", "On"]
    assert not scene(player).slides


def test_an_entry_that_goes_away_leaves_the_cursor_on_a_row(tmp_path: Path) -> None:
    player = MenuPlayer(tmp_path, *TWO, drive=(2, 3))
    player.press(Action.UP)
    assert player.row.label == "Close Game"
    player.running.drive, player.session.cheats = None, []
    assert player.row.label == "Close Game"
    assert player.level.cursor == len(player.labels) - 1
    # A list that has become empty makes way for the one before.
    player.running.drive = (2, 3)
    player.pages.open("discs")
    assert player.title == "Change Disc"
    player.running.drive = None
    assert player.title == "Game"


def test_overlay_shared_memory_protocol(tmp_path: Path) -> None:
    path = tmp_path / "overlay.bin"
    overlay = Overlay(path)
    try:
        overlay.set_rects(Area(10, 20, 2500, 220), Area(100, 30, 1800, 160))
        frame = bytes((12, 34, 56, 255)) * (320 * 240)
        overlay.show(frame)

        raw = path.read_bytes()
        header = struct.unpack_from("<16I", raw, 0)
        assert header[0] == MAGIC
        assert header[1] == 1  # visible
        assert header[2] == 1  # generation
        assert header[3:7] == (10, 20, 2500, 220)
        assert header[9:13] == (100, 30, 1800, 160)
        assert raw[HEADER_SIZE : HEADER_SIZE + 4] == bytes((12, 34, 56, 255))

        token = overlay.request_capture()
        assert not overlay.capture_ready(token)
        # Simulate tvoverlay.c writing capture pixels and bumping capture_gen.
        cap = bytes((9, 8, 7, 255)) * (CAPTURE_W * CAPTURE_H)
        overlay._mem[HEADER_SIZE + MENU_BYTES : HEADER_SIZE + MENU_BYTES + CAPTURE_BYTES] = cap
        struct.pack_into("<I", overlay._mem, 32, token)
        struct.pack_into("<I", overlay._mem, 52, 42)
        assert overlay.capture_ready(token)
        assert overlay.read_capture() == cap
        assert overlay.core_frames() == 42

        overlay.hide()
        assert struct.unpack_from("<I", path.read_bytes(), 4)[0] == 0
    finally:
        overlay.close()


def test_the_wish_for_a_disc_is_one_number_in_the_shared_memory(tmp_path: Path) -> None:
    overlay = Overlay(tmp_path / "overlay.bin")
    try:
        raw = (tmp_path / "overlay.bin").read_bytes
        assert struct.unpack_from("<I", raw(), 60) == (0,)
        overlay.want_disc(0)
        assert struct.unpack_from("<I", raw(), 60) == (1,)  # Zero means no wish.
        overlay.want_disc(4)
        assert struct.unpack_from("<I", raw(), 60) == (5,)
    finally:
        overlay.close()
    overlay.want_disc(1)  # Closed: nothing happens.


def test_retroarch_says_which_disc_is_in(tmp_path: Path) -> None:
    game = retroarch.RetroArch.__new__(retroarch.RetroArch)
    game.disc_file = tmp_path / "disc.txt"
    assert game.disc() is None
    for text, drive in (
        ("1 3\n", (1, 3)),
        ("0 1\n", (0, 1)),
        ("3 3\n", None),
        ("0 0\n", None),
        ("", None),
        ("one two", None),
        ("1", None),
    ):
        game.disc_file.write_text(text)
        assert game.disc() == drive, text


def test_tubeplay_remembers_the_disc_in_the_drive(tmp_path: Path) -> None:
    folder = tmp_path / "states"
    assert states.read_disc(folder, "Game") == 0
    states.write_disc(folder, "Game", 0)
    assert not folder.exists()  # The first disc needs no file.
    states.write_disc(folder, "Game", 2)
    assert states.disc_path(folder, "Game").read_text() == "2\n"
    assert states.read_disc(folder, "Game") == 2
    assert states.read_disc(folder, "Other") == 0
    states.write_disc(folder, "Game", 0)
    assert not states.disc_path(folder, "Game").exists()
    for text in ("", "two", "-3"):
        states.disc_path(folder, "Game").write_text(text)
        assert states.read_disc(folder, "Game") == 0


def test_capture_area_crops_handheld_picture() -> None:
    area = Area(0, 0, 2560, 240)
    assert capture_area(area, Picture()) == area
    gb = capture_area(area, Picture(width_share=0.5, lines=144))
    assert gb == Area(640, 48, 1280, 144)


def test_retroarch_config_and_profiles_for_overlay(tmp_path: Path) -> None:
    launch = retroarch.Launch(
        core=tmp_path / "core.so",
        content=None,
        mode=make_mode(GameTiming(60, 240)),
        area=Area(0, 0, 2560, 240),
        picture=Picture(),
        monitor=1,
        saves=tmp_path / "saves",
        states=tmp_path / "states",
        bios=tmp_path / "bios",
        overlay=tmp_path / "overlay.bin",
    )
    cfg = retroarch.settings_for(launch, tmp_path)
    assert cfg["input_menu_toggle"] == "nul"
    assert cfg["input_menu_toggle_gamepad_combo"] == "0"
    assert cfg["quick_menu_show_save_load_state"] == "false"
    assert cfg["quick_menu_show_restart_content"] == "false"
    assert cfg["quick_menu_show_close_content"] == "false"
    assert cfg["state_slot"] == "0"
    assert cfg["savestate_auto_index"] == "false"
    # Otherwise frames come late: half of the buffer must hold the longest burst of sound
    # of a Nintendo 64 game, and PipeWire must empty it in steps far below a frame.
    samples, rate = map(int, retroarch._ENVIRONMENT["PIPEWIRE_LATENCY"].split("/"))
    assert int(cfg["audio_latency"]) / 2 > 33.5 and samples / rate < 1 / 120

    controllers.write_profiles(
        tmp_path, [(XPAD, controllers.from_sdl(XPAD_SDL, XPAD))], menu_toggle=False
    )
    profile_text = (tmp_path / "udev/tubeplay-0.cfg").read_text()
    assert "input_menu_toggle" not in profile_text
    assert 'input_a_btn = "1"' in profile_text


def test_menu_button_from_home_and_select_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(window, "PadClient", FakeClient)
    inputs = window.Inputs(FakeSdl())
    try:
        client = inputs.client
        assert isinstance(client, FakeClient)
        # Home button opens menu.
        client.events = [(PAD, Event(EV_KEY, 0x13C, 1)), (PAD, Event(EV_KEY, 0x13C, 0))]
        assert inputs.wait(0.05)[0] == [Action.MENU]
        # Start held then Select pressed opens menu without emitting REMOVE.
        client.events = [
            (PAD, Event(EV_KEY, 0x13B, 1)),
            (PAD, Event(EV_KEY, 0x13A, 1)),
            (PAD, Event(EV_KEY, 0x13A, 0)),
            (PAD, Event(EV_KEY, 0x13B, 0)),
        ]
        assert inputs.wait(0.05)[0] == [Action.MENU]
    finally:
        os.close(inputs.client.fd)
        os.close(inputs.client.writer)  # type: ignore[attr-defined]

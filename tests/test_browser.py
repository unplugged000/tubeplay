"""The TV browser's lists, and what every list on the TV has in common."""

import os
from pathlib import Path

import pytest

from tests.player import BrowserPlayer
from tests.test_recomps import cartridge
from tubeplay.base import paths, settings
from tubeplay.base.settings import Filter
from tubeplay.games import recomps
from tubeplay.games.library import Library
from tubeplay.games.originals import Found
from tubeplay.games.records import LISTS, Lists
from tubeplay.screens import browser as module
from tubeplay.screens import icons
from tubeplay.screens.browser import NO_AUDIO
from tubeplay.screens.draw import NARROW, TEXT_WIDTH, plain
from tubeplay.screens.pages import Page
from tubeplay.screens.window import Action

EXIT = f"{icons.CONFIRM} again: exit tubeplay"
REMOVE = f"{icons.SELECT} again: remove from Favorites"


def touch(root: Path, *games: str) -> Path:
    for game in games:
        path = root / "roms" / game
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    return root


@pytest.fixture
def short(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the lists on the TV five rows long."""
    monkeypatch.setattr(module, "VISIBLE", 5)


@pytest.fixture
def player(tmp_path: Path, short: None) -> BrowserPlayer:  # noqa: ARG001 - it has to run
    names = [f"Alpha {n:02}" for n in range(12)] + ["Beta", "Bravo", "3D Game", "Zulu"]
    games = [f"nintendo_snes/{name}.sfc" for name in (*names, "Hacks/Mario")]
    return BrowserPlayer(touch(tmp_path, *games))


def test_home_lists_only_systems_with_games(player: BrowserPlayer) -> None:
    assert player.labels == ["Favorites", "Recents", "Super Nintendo", "Settings", "Exit"]


def test_exit_asks_once(player: BrowserPlayer) -> None:
    """It is one press away from the first row, and it switches the TV off."""
    player.press(Action.UP, Action.CONFIRM)
    assert (player.pages.notice, player.pages.danger, player.app.did) == (EXIT, True, [])
    # Anything else is an answer too: no.
    player.press(Action.DOWN, Action.UP, Action.CONFIRM)
    assert player.app.did == []
    # Other news took the place of the question.
    player.pages.say("Controller disconnected")
    player.press(Action.CONFIRM)
    assert (player.pages.notice, player.app.did) == (EXIT, [])
    player.press(Action.CONFIRM)
    assert player.app.did == ["exit"]


def test_settings_and_exit_stay_on_the_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "VISIBLE", 8)
    files = ("nes/A.nes", "snes/A.sfc", "n64/A.z64", "gb/A.gb", "gbc/A.gbc", "gba/A.gba")
    player = BrowserPlayer(touch(tmp_path, *[f"nintendo_{name}" for name in files]))
    page, count = player.page, len(player.page.rows)
    # Favorites, Recents and the systems have five rows, and share them.
    assert (page.room, page.scrolled) == (5, count - 2)
    assert count > 8
    assert player.browser.words()[0] == f"{page.scrolled - 5} more systems below"
    for _ in range(count):
        level = player.level
        if level.cursor < page.scrolled:
            assert level.top <= level.cursor < level.top + 5
        assert 0 <= level.top <= page.scrolled - 5
        player.press(Action.DOWN)
    assert (player.level.cursor, player.level.top) == (0, 0)
    # From the first row to Exit: the systems stay where they are.
    player.press(Action.UP)
    assert (player.row.label, player.level.top) == ("Exit", 0)
    player.press(Action.UP, Action.UP)
    assert (player.level.cursor, player.level.top) == (page.scrolled - 1, page.scrolled - 5)
    assert player.browser.words()[0] == ""
    # A page ends at the last system, and only the next one goes on to Exit.
    player.press(Action.PAGE_UP, Action.DOWN, Action.DOWN, Action.PAGE_DOWN)
    assert player.level.cursor == page.scrolled - 1
    player.press(Action.PAGE_DOWN)
    assert player.row.label == "Exit"
    player.press(Action.PAGE_UP)
    assert player.level.cursor == page.scrolled - 1


def test_a_favorite_is_marked_where_others_are_not(tmp_path: Path) -> None:
    keys = ["nintendo_snes/One.sfc", "nintendo_snes/Two.sfc"]
    touch(tmp_path, *keys, "nintendo_snes/Hacks/Three.sfc")
    LISTS.change(lambda _: Lists((keys[0],), tuple(keys)))
    player = BrowserPlayer(tmp_path)

    def marked() -> list[str]:
        return [row.label for row in player.page.rows if row.heart]

    assert marked() == []
    player.go("Recents")
    assert (player.title, marked()) == ("Recents", ["One"])
    player.press(Action.BACK)
    player.go("Super Nintendo")
    assert (player.title, marked()) == ("Super Nintendo", ["One"])
    player.to("Two")
    player.press(Action.FAVORITE)
    assert marked() == ["One", "Two"]
    player.press(Action.REMOVE, Action.REMOVE)
    assert marked() == ["One"]
    # In Favorites every game is one.
    player.press(Action.BACK)
    player.go("Favorites")
    assert (player.title, marked()) == ("Favorites", [])


def test_settings_hold_the_signal_position_and_the_audio(player: BrowserPlayer) -> None:
    player.go("Settings")
    assert player.labels == ["Signal Position", "Audio", "Colors", "Analog Filters"]
    player.go("Signal Position")
    assert player.app.did.pop() == "tuner"
    assert player.title == "Settings"  # The signal screen comes back to it.
    # The sound comes from the PC: there is nothing to set on the TV.
    player.go("Audio")
    assert (player.title, player.pages.message) == ("Settings", NO_AUDIO)
    player.press(Action.CONFIRM)
    assert player.pages.message is None

    player.app.volume = "100%"
    player.press(Action.CONFIRM)
    assert (player.title, player.values) == ("Audio", {"Volume": "100%", "Sound": "On"})
    # Left and Right change a setting. They turn no page here.
    player.press(Action.PAGE_DOWN, Action.PAGE_UP, Action.CONFIRM)
    assert player.app.did == [("volume", 1), ("volume", -1), ("volume", 0)]
    player.press(Action.DOWN, Action.CONFIRM, Action.PAGE_UP)
    assert player.app.did[3:] == [("mute", 0), ("mute", -1)]
    assert player.row.label == "Sound"
    player.press(Action.DOWN)
    assert player.row.label == "Volume"
    player.press(Action.BACK)
    assert (player.title, player.row.label) == ("Settings", "Audio")
    player.press(Action.BACK)
    assert (player.title, player.row.label) == ("tubeplay", "Settings")


def test_a_system_gets_an_analog_filter(tmp_path: Path, player: BrowserPlayer) -> None:
    player.go("Settings", "Analog Filters")
    assert (player.title, player.values) == ("Analog Filters", {"Super Nintendo": "Off"})
    player.press(Action.CONFIRM)
    assert (player.title, player.row.label) == ("Super Nintendo", "Off")
    player.press(Action.DOWN, Action.CONFIRM)
    assert settings.load().filters == {"nintendo_snes": Filter.SNES_COMPOSITE}
    assert list(player.values.values()) == ["", "Chosen", "", "", ""]
    player.press(Action.BACK)
    assert player.values == {"Super Nintendo": "SNES Composite"}
    player.press(Action.CONFIRM)
    assert player.row.label == "SNES Composite"  # The cursor stands on the one in use.

    # Nothing to filter in the picture of this one, and nothing else is there.
    alone = BrowserPlayer(touch(tmp_path / "other", "nintendo_n64/Game.z64"))
    alone.go("Settings")
    assert alone.labels == ["Signal Position", "Audio", "Colors"]


def test_folders_come_first_and_open(player: BrowserPlayer) -> None:
    player.go("Super Nintendo")
    assert player.labels[:3] == ["Hacks", "3D Game", "Alpha 00"]
    player.press(Action.CONFIRM)
    assert player.title == "Hacks"
    player.press(Action.CONFIRM)
    assert player.app.did == ["Mario"]
    player.press(Action.BACK, Action.BACK, Action.BACK)
    assert player.title == "tubeplay"


def test_paging_keeps_the_cursor_visible(player: BrowserPlayer) -> None:
    player.go("Super Nintendo")
    for action in (Action.PAGE_DOWN, Action.PAGE_DOWN, Action.DOWN, Action.PAGE_UP, Action.UP):
        player.press(action)
        assert player.level.top <= player.level.cursor < player.level.top + 5
    player.press(*[Action.PAGE_DOWN] * 6)
    assert player.row.label == "Zulu"
    assert player.level.top == len(player.page.rows) - 5
    player.press(Action.DOWN)
    assert (player.level.cursor, player.level.top) == (0, 0)


def test_letter_jump(player: BrowserPlayer) -> None:
    player.go("Super Nintendo")
    player.press(Action.DOWN)
    seen = [player.row.label]
    for _ in range(3):
        player.press(Action.LETTER_DOWN)
        seen.append(player.row.label)
    assert seen == ["3D Game", "Alpha 00", "Beta", "Zulu"]
    player.press(Action.LETTER_UP)
    assert player.row.label == "Beta"
    player.press(Action.DOWN, Action.LETTER_UP)
    assert player.row.label == "Alpha 00"


def test_favorites(player: BrowserPlayer) -> None:
    player.press(Action.CONFIRM)
    assert "empty" in str(player.pages.message)
    player.press(Action.DOWN)  # Only confirm and back close a message.
    assert player.pages.message is not None
    player.press(Action.BACK)
    assert player.pages.message is None
    player.go("Super Nintendo")
    player.press(Action.DOWN, Action.FAVORITE)
    assert player.pages.notice == "Added to Favorites"
    player.press(Action.FAVORITE)
    assert player.pages.notice == "Already in Favorites"
    player.press(Action.BACK)
    player.go("Favorites")
    assert player.title == "Favorites"
    player.press(Action.REMOVE, Action.REMOVE)
    assert player.pages.notice == "Removed from Favorites"
    assert player.title == "tubeplay"
    assert not LISTS.now().favorites


def test_one_press_of_select_removes_nothing(tmp_path: Path) -> None:
    keys = tuple(f"nintendo_snes/{name}.sfc" for name in ("One", "Three", "Two"))
    touch(tmp_path, *keys)
    LISTS.change(lambda _: Lists(keys, keys))
    player = BrowserPlayer(tmp_path)
    player.go("Favorites")
    assert icons.width(REMOVE, NARROW) <= TEXT_WIDTH  # The line on the TV.

    def asked() -> bool:
        return player.pages.notice == REMOVE and player.pages.danger

    player.press(Action.REMOVE)
    assert asked()
    # Anything else is an answer too: no.
    player.press(Action.DOWN)
    assert player.pages.notice == ""
    player.press(Action.REMOVE)
    assert asked()  # About Three now.
    player.press(Action.UP, Action.DOWN, Action.REMOVE)
    assert asked()
    # Other news takes the question away, and the answer that the player would give to it.
    player.pages.say("Controller disconnected")
    player.press(Action.REMOVE)
    assert asked()
    assert LISTS.now().favorites == keys
    player.press(Action.REMOVE)
    assert player.pages.notice == "Removed from Favorites"
    assert LISTS.now().favorites == (keys[0], keys[2])
    # The cursor is on the next game now, which was not asked about.
    assert player.row.label == "Two"
    player.press(Action.REMOVE)
    assert asked()
    assert LISTS.now().favorites == (keys[0], keys[2])

    # Recents, and a favorite in the list of its system.
    player.press(Action.BACK)
    player.go("Recents")
    player.press(Action.REMOVE)
    assert player.pages.notice == REMOVE.replace("Favorites", "Recents")
    assert LISTS.now().recents == keys
    player.press(Action.REMOVE)
    assert player.pages.notice == "Removed from Recents"
    assert LISTS.now().recents == keys[1:]
    player.press(Action.BACK)
    player.go("Super Nintendo")
    assert player.row.label == "One"
    player.press(Action.REMOVE)
    assert asked()
    assert LISTS.now().favorites == (keys[0], keys[2])
    player.press(Action.REMOVE)
    assert LISTS.now().favorites == (keys[2],)
    # A game that is no favorite has nothing to remove here.
    player.press(Action.REMOVE)
    assert player.pages.notice == ""
    assert LISTS.now().favorites == (keys[2],)


def test_a_choice_that_cannot_be_saved_says_so(
    player: BrowserPlayer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(paths, "write_atomic", full)
    player.go("Super Nintendo")
    player.press(Action.DOWN, Action.FAVORITE)
    assert "No space left" in str(player.pages.message)
    assert player.pages.notice == ""
    assert not LISTS.now().favorites


def test_a_missing_game_leaves_the_lists_working(tmp_path: Path) -> None:
    gone = ("nintendo_nes/gone.nes",)
    LISTS.change(lambda _: Lists(gone, gone))
    player = BrowserPlayer(tmp_path)
    player.press(Action.CONFIRM)
    assert player.pages.message is not None


def test_plain_text_fits_the_font() -> None:
    assert plain("Pok\u00e9mon \u2013 L\u2019\u00e9t\u00e9 \u30dd") == "Pokemon - L'ete ?"


def test_recomps_are_grouped_by_their_original_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    touch(tmp_path, "nintendo_n64/Banjo.z64", "nintendo_wii/Zelda.iso")
    n64, wii, m2 = (
        tmp_path / "roms" / name for name in ("nintendo_n64", "nintendo_wii", "sega_model2")
    )
    (n64 / "Banjo.z64").write_bytes(cartridge("NBKE", 0))
    (wii / "Zelda.iso").write_bytes(b"RZDE01\x00\x00" + bytes(56))
    found = {
        "banjo-kazooie": Found(n64 / "Banjo.z64"),
        "twilight-princess": Found(wii / "Zelda.iso"),
        "model2-daytona": Found(m2 / "daytona.zip"),
        "model2-vf2": Found(m2 / "vf2.zip"),
    }
    monkeypatch.setattr(recomps, "originals", lambda _: found)
    LISTS.change(lambda _: Lists(recents=("recomps/model2-daytona",)))
    player = BrowserPlayer(tmp_path)

    assert [(row.label, row.count) for row in player.page.rows] == [
        ("Favorites", None),
        ("Recents", None),
        ("Nintendo 64", 1),
        ("Recomps", 4),
        ("Settings", None),
        ("Exit", None),
    ]
    # Existing keys stay flat so Favorites and Recents keep working.
    daytona = player.library.find("recomps/model2-daytona")
    assert daytona is not None
    assert (daytona.key, daytona.name) == ("recomps/model2-daytona", "model2-daytona")

    # Recents names both Recomps and the original system on the status line.
    player.go("Recents")
    assert player.browser.words()[0] == "Recomps - Sega Model 2"
    player.press(Action.BACK)

    # Opening Recomps groups them by original system, with counts.
    player.go("Recomps")
    assert player.title == "Recomps"
    assert [(row.label, row.folder, row.count) for row in player.page.rows] == [
        ("Nintendo 64", True, 1),
        ("Sega Model 2", True, 2),
        ("Wii", True, 1),
    ]
    player.go("Sega Model 2")
    assert (player.title, player.labels) == ("Sega Model 2", ["Daytona USA", "Virtua Fighter 2"])
    player.press(Action.CONFIRM)
    assert player.app.did == ["Daytona USA"]


def test_browser_follows_added_and_removed_games_in_place(tmp_path: Path) -> None:
    ports = tmp_path / "roms/ports"
    ports.mkdir(parents=True)
    player = BrowserPlayer(tmp_path)
    library: Library = player.library
    assert "Ports" not in player.labels

    # Cursor starts on Favorites; adding a port adds Ports and keeps cursor on Favorites.
    first, second = ports / "Alpha.sh", ports / "Beta.sh"
    first.write_text("#!/bin/bash\n")
    stamp = library.stamp()
    library.reload()
    assert player.row.label == "Favorites"
    assert ("Ports", 1) in [(row.label, row.count) for row in player.page.rows]

    # Open Ports and add another port: the cursor stays on Alpha, and Beta is there.
    player.go("Ports")
    assert player.labels == ["Alpha"]
    second.write_text("#!/bin/bash\n")
    library.reload()
    assert player.labels == ["Alpha", "Beta"]
    assert player.row.label == "Alpha"

    # Without ports, the empty list makes way for the first one.
    first.unlink()
    second.unlink()
    bump = max(stamp.values()) + 1_000_000_000
    os.utime(ports, ns=(bump, bump))
    assert library.stamp() != stamp
    library.reload()
    assert player.title == "tubeplay"
    assert "Ports" not in player.labels


def test_a_long_list_is_made_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The TV browser looks at it ten times a second. It can have thousands of games."""
    player = BrowserPlayer(touch(tmp_path, "nintendo_snes/A.sfc", "nintendo_snes/B.sfc"))
    made: list[object] = []
    make = player.browser._of_games

    def counted(place: object) -> Page:
        made.append(place)
        return make(place)

    monkeypatch.setattr(player.browser, "_of_games", counted)
    player.go("Super Nintendo")
    player.press(Action.DOWN, Action.UP)
    assert len(made) == 1
    # What it was made of has changed: a favorite, a setting, the games.
    player.press(Action.FAVORITE)
    assert player.row.heart
    settings.change(volume=50)
    assert player.labels == ["A", "B"]
    touch(tmp_path, "nintendo_snes/C.sfc")
    player.library.reload()
    assert player.labels == ["A", "B", "C"]
    assert len(made) == 4


@pytest.mark.usefixtures("short")
def test_favorites_group_by_system_and_keep_the_cursor_on_the_same_game(tmp_path: Path) -> None:
    keys = (
        "sega_smd/Streets of Rage 2.md",
        "nintendo_nes/Zelda.nes",
        "nintendo_snes/ActRaiser.sfc",
        "sega_smd/Aladdin.md",
        "nintendo_nes/Contra.nes",
        "nintendo_snes/Super Metroid.sfc",
    )
    LISTS.change(lambda _: Lists(keys))
    player = BrowserPlayer(touch(tmp_path, *keys))

    def place() -> str:
        """Return the cursor's place as the title bar has it: it counts games only."""
        rows, cursor = player.page.rows, player.level.cursor
        return f"{sum(not row.header for row in rows[: cursor + 1])}/6"

    # Ungrouped by default, sorted alphabetically across systems.
    player.go("Favorites")
    names = ["ActRaiser", "Aladdin", "Contra", "Streets of Rage 2", "Super Metroid", "Zelda"]
    assert player.labels == names
    # Toggle grouping on: the cursor stays on the game, and the choice is saved.
    player.press(Action.DOWN, Action.FAVORITE)
    assert LISTS.now().group_favorites
    assert player.pages.notice == "Grouped by system"
    assert player.row.label == "Aladdin"
    assert [(row.label, row.header, row.count) for row in player.page.rows] == [
        ("Nintendo", True, 2),
        ("Contra", False, None),
        ("Zelda", False, None),
        ("Super Nintendo", True, 2),
        ("ActRaiser", False, None),
        ("Super Metroid", False, None),
        ("Mega Drive / Genesis", True, 2),
        ("Aladdin", False, None),
        ("Streets of Rage 2", False, None),
    ]
    assert place() == "5/6"
    # The system header right above Aladdin is visible too.
    assert player.level.top <= player.level.cursor - 1

    # A new session has the grouping as well.
    player = BrowserPlayer(tmp_path)
    player.go("Favorites")
    assert (player.row.label, player.level.cursor, player.level.top) == ("Contra", 1, 0)
    assert place() == "1/6"

    def moves(*steps: tuple[Action, str]) -> None:
        for action, label in steps:
            player.press(action)
            assert player.row.label == label, action
            assert not player.row.header

    # Up and Down skip headers and wrap cleanly; scrolling back up reveals the top header.
    moves((Action.DOWN, "Zelda"), (Action.DOWN, "ActRaiser"), (Action.UP, "Zelda"))
    moves((Action.UP, "Contra"))
    assert player.level.top == 0
    moves((Action.UP, "Streets of Rage 2"), (Action.DOWN, "Contra"))
    assert player.level.top == 0
    # L and R jump between system groups.
    moves((Action.LETTER_DOWN, "ActRaiser"), (Action.DOWN, "Super Metroid"))
    moves((Action.LETTER_DOWN, "Aladdin"), (Action.LETTER_DOWN, "Streets of Rage 2"))
    moves((Action.LETTER_UP, "ActRaiser"), (Action.LETTER_UP, "Contra"))
    # Page Up and Page Down never land on a header.
    moves((Action.PAGE_DOWN, "Aladdin"), (Action.PAGE_UP, "Zelda"), (Action.PAGE_UP, "Contra"))
    assert player.level.top == 0
    # Removing the last game in a group moves onto the next game, never onto a header.
    moves((Action.DOWN, "Zelda"), (Action.REMOVE, "Zelda"), (Action.REMOVE, "ActRaiser"))
    # Toggling grouping off while hovering a game keeps hovering that same game.
    moves((Action.DOWN, "Super Metroid"), (Action.FAVORITE, "Super Metroid"))
    assert not LISTS.now().group_favorites
    assert player.pages.notice == "Sorted by name"
    assert not any(row.header for row in player.page.rows)


@pytest.mark.usefixtures("short")
def test_only_some_systems_have_a_second_emulator(tmp_path: Path) -> None:
    touch(tmp_path, "nintendo_n64/Homebrew/petrel.z64", "nintendo_snes/Alpha.sfc")
    player = BrowserPlayer(tmp_path)
    player.press(Action.EMULATOR)  # Not on the first screen.
    assert settings.load().emulators == {}
    player.go("Nintendo 64")
    assert player.page.right == "Mupen64Plus"
    player.press(Action.EMULATOR)
    assert player.page.right == "gopher64"
    assert player.pages.notice == "Emulator: gopher64"
    assert settings.load().emulators == {"nintendo_n64": "gopher64"}
    # Also in a folder, for all of the system.
    player.press(Action.CONFIRM, Action.EMULATOR)
    assert (player.title, player.page.right) == ("Homebrew", "Mupen64Plus")
    player.press(Action.BACK, Action.BACK)
    player.go("Super Nintendo")
    player.press(Action.EMULATOR)
    assert (player.title, player.page.right, player.pages.notice) == ("Super Nintendo", "", "")

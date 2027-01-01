import os
from pathlib import Path

import pytest

from tests.test_recomps import cartridge
from tubeplay.base import paths
from tubeplay.base.settings import Filter, Scheme
from tubeplay.games import recomps
from tubeplay.games.library import Game, Library
from tubeplay.games.originals import Found
from tubeplay.games.records import LISTS, Lists
from tubeplay.games.systems import BY_FOLDER
from tubeplay.screens import icons, tv
from tubeplay.screens.browser import (
    EXIT_AGAIN,
    NO_AUDIO,
    REMOVE_AGAIN,
    Action,
    Browser,
    Change,
    Exit,
    FilterChoice,
    Setting,
    SwitchEmulator,
    Tool,
    plain,
)


@pytest.fixture
def browser(tmp_path: Path) -> Browser:
    folder = tmp_path / "roms/nintendo_snes"
    (folder / "Hacks").mkdir(parents=True)
    names = [f"Alpha {n:02}" for n in range(12)] + ["Beta", "Bravo", "3D Game", "Zulu"]
    for name in names:
        (folder / f"{name}.sfc").touch()
    (folder / "Hacks/Mario.sfc").touch()
    return Browser(Library(tmp_path), visible=5)


def press(
    browser: Browser, *actions: Action
) -> Game | Exit | Tool | Change | FilterChoice | Scheme | SwitchEmulator | None:
    result = None
    for action in actions:
        result = browser.act(action)
    return result


def label(browser: Browser) -> str:
    assert browser.selected is not None
    return browser.selected.label


def open_snes(browser: Browser) -> None:
    press(browser, Action.DOWN, Action.DOWN, Action.CONFIRM)


def test_home_lists_only_systems_with_games(browser: Browser) -> None:
    assert [row.label for row in browser.page.rows] == [
        "Favorites",
        "Recents",
        "Super Nintendo",
        "Settings",
        "Exit",
    ]


def test_exit_asks_once(browser: Browser) -> None:
    """It is one press away from the first row, and it switches the TV off."""
    assert press(browser, Action.UP, Action.CONFIRM) is None
    assert browser.notice == EXIT_AGAIN
    # Anything else is an answer too: no.
    assert press(browser, Action.DOWN, Action.UP, Action.CONFIRM) is None
    # The volume's news took the place of the question.
    browser.notice = "Volume 105%"
    assert press(browser, Action.CONFIRM) is None
    assert browser.notice == EXIT_AGAIN
    assert press(browser, Action.CONFIRM) is Exit.EXIT


def test_settings_and_exit_stay_on_the_screen(tmp_path: Path) -> None:
    for name in ("nes/A.nes", "snes/A.sfc", "n64/A.z64", "gb/A.gb", "gbc/A.gbc", "gba/A.gba"):
        game = tmp_path / f"roms/nintendo_{name}"
        game.parent.mkdir(parents=True)
        game.touch()
    browser = Browser(Library(tmp_path), visible=8)
    page = browser.page
    # Favorites, Recents and the systems have five rows, and share them.
    count = len(page.rows)
    assert (browser.room(page), page.scrolled, count) == (5, count - 2, count)
    assert count > 8
    assert browser.below() == page.scrolled - 5
    for _ in range(count):
        if page.cursor < page.scrolled:
            assert page.top <= page.cursor < page.top + 5
        assert 0 <= page.top <= page.scrolled - 5
        press(browser, Action.DOWN)
    assert (page.cursor, page.top) == (0, 0)
    # From the first row to Exit: the systems stay where they are.
    press(browser, Action.UP)
    assert (label(browser), page.top) == ("Exit", 0)
    press(browser, Action.UP, Action.UP)
    assert (page.cursor, page.top) == (page.scrolled - 1, page.scrolled - 5)
    assert browser.below() == 0
    # A page ends at the last system, and only the next one goes on to Exit.
    press(browser, Action.PAGE_UP, Action.DOWN, Action.DOWN, Action.PAGE_DOWN)
    assert page.cursor == page.scrolled - 1
    press(browser, Action.PAGE_DOWN)
    assert label(browser) == "Exit"
    press(browser, Action.PAGE_UP)
    assert page.cursor == page.scrolled - 1


def test_a_favorite_is_marked_where_others_are_not(tmp_path: Path) -> None:
    folder = tmp_path / "roms/nintendo_snes"
    (folder / "Hacks").mkdir(parents=True)
    for name in ("One", "Two", "Hacks/Three"):
        (folder / f"{name}.sfc").touch()
    keys = ["nintendo_snes/One.sfc", "nintendo_snes/Two.sfc"]
    LISTS.change(lambda _: Lists((keys[0],), tuple(keys)))
    browser = Browser(Library(tmp_path))

    def marked() -> list[str]:
        return [row.label for row in browser.page.rows if browser.marked(row)]

    assert marked() == []
    press(browser, Action.DOWN, Action.CONFIRM)
    assert (browser.page.title, marked()) == ("Recents", ["One"])
    press(browser, Action.BACK, Action.DOWN, Action.CONFIRM)
    assert (browser.page.title, marked()) == ("Super Nintendo", ["One"])
    press(browser, Action.DOWN, Action.DOWN, Action.FAVORITE)
    assert marked() == ["One", "Two"]
    press(browser, Action.REMOVE, Action.REMOVE)
    assert marked() == ["One"]
    # In Favorites every game is one.
    press(browser, Action.BACK, Action.UP, Action.UP, Action.CONFIRM)
    assert (browser.page.title, marked()) == ("Favorites", [])


def test_settings_hold_the_signal_position_and_the_audio(browser: Browser) -> None:
    assert press(browser, Action.UP, Action.UP, Action.CONFIRM) is None
    assert browser.page.title == "Settings"
    labels = [row.label for row in browser.page.rows]
    assert labels == ["Signal Position", "Audio", "Colors", "Analog Filters"]
    assert press(browser, Action.CONFIRM) is Tool.SIGNAL
    assert browser.page.title == "Settings"  # The signal screen comes back to it.
    # The sound comes from the PC: there is nothing to set on the TV.
    assert press(browser, Action.DOWN, Action.CONFIRM) is None
    assert (browser.page.title, browser.message) == ("Settings", NO_AUDIO)
    press(browser, Action.CONFIRM)
    assert browser.message is None

    sound = {Setting.VOLUME: "100%", Setting.SOUND: "On"}
    browser.values = lambda: sound
    press(browser, Action.CONFIRM)
    assert browser.page.title == "Audio"
    assert [(row.label, browser.value(row)) for row in browser.page.rows] == [
        ("Volume", "100%"),
        ("Sound", "On"),
    ]
    # Left and Right change a setting. They turn no page here.
    assert press(browser, Action.PAGE_DOWN) == Change(Setting.VOLUME, 1)
    assert press(browser, Action.PAGE_UP) == Change(Setting.VOLUME, -1)
    assert press(browser, Action.CONFIRM) == Change(Setting.VOLUME, 0)
    assert press(browser, Action.DOWN, Action.CONFIRM) == Change(Setting.SOUND, 0)
    assert press(browser, Action.PAGE_UP) == Change(Setting.SOUND, -1)
    assert label(browser) == "Sound"
    assert press(browser, Action.DOWN) is None
    assert label(browser) == "Volume"
    press(browser, Action.BACK)
    assert (browser.page.title, label(browser)) == ("Settings", "Audio")
    assert browser.value(browser.page.rows[0]) == ""  # No setting, no value.
    press(browser, Action.BACK)
    assert (browser.page.title, label(browser)) == ("tubeplay", "Settings")


def test_a_system_gets_an_analog_filter(tmp_path: Path, browser: Browser) -> None:
    snes = BY_FOLDER["nintendo_snes"]
    chosen: dict[str, Filter] = {}
    browser.filters = lambda: chosen
    press(browser, Action.UP, Action.UP, Action.CONFIRM, Action.UP, Action.CONFIRM)
    assert browser.page.title == "Analog Filters"
    assert [(row.label, browser.value(row)) for row in browser.page.rows] == [
        ("Super Nintendo", "Off")
    ]
    press(browser, Action.CONFIRM)
    assert (browser.page.title, label(browser)) == ("Super Nintendo", "Off")
    assert press(browser, Action.DOWN) is None
    assert press(browser, Action.CONFIRM) == FilterChoice(snes, Filter.SNES_COMPOSITE)
    chosen[snes.folder] = Filter.SNES_COMPOSITE
    values = [browser.value(row) for row in browser.page.rows]
    assert values == ["", "Chosen", "", "", ""]
    press(browser, Action.BACK)
    assert browser.value(browser.page.rows[0]) == "SNES Composite"
    press(browser, Action.CONFIRM)
    assert label(browser) == "SNES Composite"  # The cursor stands on the one in use.

    # Nothing to filter in the picture of this one, and nothing else is there.
    (tmp_path / "other/roms/nintendo_n64").mkdir(parents=True)
    (tmp_path / "other/roms/nintendo_n64/Game.z64").touch()
    alone = Browser(Library(tmp_path / "other"))
    press(alone, Action.UP, Action.UP, Action.CONFIRM)
    assert [row.label for row in alone.page.rows] == ["Signal Position", "Audio", "Colors"]


def test_folders_come_first_and_open(browser: Browser) -> None:
    open_snes(browser)
    assert [row.label for row in browser.page.rows][:3] == ["Hacks", "3D Game", "Alpha 00"]
    press(browser, Action.CONFIRM)
    assert browser.page.title == "Hacks"
    game = press(browser, Action.CONFIRM)
    assert isinstance(game, Game)
    assert game.title == "Mario"
    press(browser, Action.BACK, Action.BACK, Action.BACK)
    assert browser.page.title == "tubeplay"


def test_paging_keeps_the_cursor_visible(browser: Browser) -> None:
    open_snes(browser)
    page = browser.page
    for action in (Action.PAGE_DOWN, Action.PAGE_DOWN, Action.DOWN, Action.PAGE_UP, Action.UP):
        press(browser, action)
        assert page.top <= page.cursor < page.top + 5
    press(browser, *[Action.PAGE_DOWN] * 6)
    assert label(browser) == "Zulu"
    assert page.top == len(page.rows) - 5
    press(browser, Action.DOWN)
    assert (page.cursor, page.top) == (0, 0)


def test_letter_jump(browser: Browser) -> None:
    open_snes(browser)
    press(browser, Action.DOWN)
    seen = [label(browser)]
    for _ in range(3):
        press(browser, Action.LETTER_DOWN)
        seen.append(label(browser))
    assert seen == ["3D Game", "Alpha 00", "Beta", "Zulu"]
    press(browser, Action.LETTER_UP)
    assert label(browser) == "Beta"
    press(browser, Action.DOWN, Action.LETTER_UP)
    assert label(browser) == "Alpha 00"


def test_favorites(browser: Browser) -> None:
    press(browser, Action.CONFIRM)
    assert browser.message is not None
    assert "empty" in browser.message
    press(browser, Action.DOWN)  # Only confirm and back close a message.
    assert browser.message is not None
    press(browser, Action.BACK)
    assert browser.message is None
    open_snes(browser)
    press(browser, Action.DOWN, Action.FAVORITE)
    assert browser.notice == "Added to Favorites"
    press(browser, Action.FAVORITE)
    assert browser.notice == "Already in Favorites"
    press(browser, Action.BACK, Action.UP, Action.UP, Action.CONFIRM)
    assert browser.page.title == "Favorites"
    press(browser, Action.REMOVE, Action.REMOVE)
    assert browser.notice == "Removed from Favorites"
    assert browser.page.title == "tubeplay"
    assert not browser.lists.favorites


def test_one_press_of_select_removes_nothing(tmp_path: Path) -> None:
    folder = tmp_path / "roms/nintendo_snes"
    folder.mkdir(parents=True)
    for name in ("One", "Three", "Two"):
        (folder / f"{name}.sfc").touch()
    keys = tuple(f"nintendo_snes/{name}.sfc" for name in ("One", "Three", "Two"))
    LISTS.change(lambda _: Lists(keys, keys))
    browser = Browser(Library(tmp_path))
    press(browser, Action.CONFIRM)  # Favorites.
    question = REMOVE_AGAIN.format("Favorites")
    assert icons.width(question, tv.NARROW) <= tv.TEXT_WIDTH  # The line on the TV.
    press(browser, Action.REMOVE)
    assert browser.notice == question
    assert browser.lists.favorites == keys
    # Anything else is an answer too: no.
    press(browser, Action.DOWN)
    assert browser.notice is None
    press(browser, Action.REMOVE)
    assert browser.notice == question  # About Three now.
    assert browser.lists.favorites == keys
    press(browser, Action.UP, Action.DOWN, Action.REMOVE)
    assert browser.notice == question
    assert browser.lists.favorites == keys
    # The TV browser writes the volume into the same line. The question is gone
    # then, and so is the answer that the player would give to it.
    browser.notice = "Volume 105%"
    press(browser, Action.REMOVE)
    assert browser.notice == question
    assert browser.lists.favorites == keys
    press(browser, Action.REMOVE)
    assert browser.notice == "Removed from Favorites"
    assert browser.lists.favorites == (
        keys[0],
        keys[2],
    )
    # The cursor is on the next game now, which was not asked about.
    assert label(browser) == "Two"
    press(browser, Action.REMOVE)
    assert browser.notice == question
    assert browser.lists.favorites == (
        keys[0],
        keys[2],
    )

    # Recents, and a favorite in the list of its system.
    press(browser, Action.BACK, Action.DOWN, Action.CONFIRM)
    assert browser.page.title == "Recents"
    press(browser, Action.REMOVE)
    assert browser.notice == REMOVE_AGAIN.format("Recents")
    assert browser.lists.recents == keys
    press(browser, Action.REMOVE)
    assert browser.notice == "Removed from Recents"
    assert browser.lists.recents == keys[1:]
    press(browser, Action.BACK, Action.DOWN, Action.CONFIRM)
    assert (browser.page.title, label(browser)) == ("Super Nintendo", "One")
    press(browser, Action.REMOVE)
    assert browser.notice == question
    assert browser.lists.favorites == (
        keys[0],
        keys[2],
    )
    press(browser, Action.REMOVE)
    assert browser.lists.favorites == (keys[2],)
    # A game that is no favorite has nothing to remove here.
    press(browser, Action.REMOVE)
    assert browser.notice is None
    assert browser.lists.favorites == (keys[2],)


def test_a_list_that_cannot_be_saved_says_so(
    browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(paths, "write_atomic", full)
    open_snes(browser)
    press(browser, Action.DOWN, Action.FAVORITE)
    assert "No space left" in str(browser.message)
    assert browser.notice is None
    assert not browser.lists.favorites


def test_recents_follow_what_was_played(browser: Browser) -> None:
    open_snes(browser)
    game = press(browser, Action.DOWN, Action.CONFIRM)
    assert isinstance(game, Game)
    browser.played(game)
    press(browser, Action.BACK, Action.UP, Action.CONFIRM)
    assert [row.label for row in browser.page.rows] == ["3D Game"]


def test_a_missing_game_leaves_the_lists_working(tmp_path: Path) -> None:
    (tmp_path / "roms").mkdir()
    gone = ("nintendo_nes/gone.nes",)
    LISTS.change(lambda _: Lists(gone, gone))
    browser = Browser(Library(tmp_path))
    press(browser, Action.CONFIRM)
    assert browser.message is not None


def test_plain_text_fits_the_font() -> None:
    assert plain("Pok\u00e9mon \u2013 L\u2019\u00e9t\u00e9 \u30dd") == "Pokemon - L'ete ?"


def test_recomps_are_grouped_by_their_original_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    n64 = tmp_path / "roms/nintendo_n64"
    n64.mkdir(parents=True)
    (n64 / "Banjo.z64").write_bytes(cartridge("NBKE", 0))
    wii = tmp_path / "roms/nintendo_wii"
    wii.mkdir(parents=True)
    (wii / "Zelda.iso").write_bytes(b"RZDE01\x00\x00" + bytes(56))
    m2 = tmp_path / "roms/sega_model2"
    m2.mkdir(parents=True)
    found = {
        "banjo-kazooie": Found(n64 / "Banjo.z64"),
        "twilight-princess": Found(wii / "Zelda.iso"),
        "model2-daytona": Found(m2 / "daytona.zip"),
        "model2-vf2": Found(m2 / "vf2.zip"),
    }
    monkeypatch.setattr(recomps, "originals", lambda _: found)
    library = Library(tmp_path)
    LISTS.change(lambda _: Lists(recents=("recomps/model2-daytona",)))
    browser = Browser(library, visible=10)

    assert [(row.label, row.count) for row in browser.page.rows] == [
        ("Favorites", None),
        ("Recents", None),
        ("Nintendo 64", 1),
        ("Recomps", 4),
        ("Settings", None),
        ("Exit", None),
    ]
    # Existing keys stay flat so Favorites and Recents keep working.
    daytona = library.find("recomps/model2-daytona")
    assert daytona is not None
    assert daytona.key == "recomps/model2-daytona"
    assert daytona.name == "model2-daytona"

    # Recents names both Recomps and the original system on the status line.
    press(browser, Action.DOWN, Action.CONFIRM)
    assert tv.status_for(browser) == "Recomps - Sega Model 2"
    press(browser, Action.BACK)

    # Opening Recomps groups them by original system, with counts.
    press(browser, Action.DOWN, Action.DOWN, Action.CONFIRM)
    assert browser.page.title == "Recomps"
    assert [(row.label, row.folder, row.count) for row in browser.page.rows] == [
        ("Nintendo 64", True, 1),
        ("Sega Model 2", True, 2),
        ("Wii", True, 1),
    ]
    press(browser, Action.DOWN, Action.CONFIRM)
    assert browser.page.title == "Sega Model 2"
    assert [row.label for row in browser.page.rows] == ["Daytona USA", "Virtua Fighter 2"]
    chosen = press(browser, Action.CONFIRM)
    assert chosen == daytona


def test_browser_refreshes_added_and_removed_games_in_place(tmp_path: Path) -> None:
    ports = tmp_path / "roms/ports"
    ports.mkdir(parents=True)
    library = Library(tmp_path)
    browser = Browser(library, visible=10)
    assert "Ports" not in [row.label for row in browser.page.rows]

    # Cursor starts on Favorites; adding a port adds Ports and keeps cursor on Favorites.
    first = ports / "Alpha.sh"
    first.write_text("#!/bin/bash\n")
    stamp1 = library.stamp()
    library.reload()
    browser.refresh()
    assert label(browser) == "Favorites"
    assert ("Ports", 1) in [(row.label, row.count) for row in browser.page.rows]

    # Open Ports, add another port, refresh keeps cursor on Alpha and adds Beta.
    while label(browser) != "Ports":
        press(browser, Action.DOWN)
    press(browser, Action.CONFIRM)
    assert [row.label for row in browser.page.rows] == ["Alpha"]
    second = ports / "Beta.sh"
    second.write_text("#!/bin/bash\n")
    library.reload()
    browser.refresh()
    assert [row.label for row in browser.page.rows] == ["Alpha", "Beta"]
    assert label(browser) == "Alpha"

    # Removing all ports pops the empty Ports page back to Home.
    first.unlink()
    second.unlink()
    bump = max(stamp1.values()) + 1_000_000_000
    os.utime(ports, ns=(bump, bump))
    assert library.stamp() != stamp1
    library.reload()
    browser.refresh()
    assert browser.page.title == "tubeplay"
    assert "Ports" not in [row.label for row in browser.page.rows]


def test_favorites_group_by_system_and_keep_the_cursor_on_the_same_game(tmp_path: Path) -> None:
    for folder, names in (
        ("nintendo_nes", ("Contra.nes", "Zelda.nes")),
        ("nintendo_snes", ("ActRaiser.sfc", "Super Metroid.sfc")),
        ("sega_smd", ("Aladdin.md", "Streets of Rage 2.md")),
    ):
        (tmp_path / "roms" / folder).mkdir(parents=True)
        for name in names:
            (tmp_path / "roms" / folder / name).touch()
    keys = [
        "sega_smd/Streets of Rage 2.md",
        "nintendo_nes/Zelda.nes",
        "nintendo_snes/ActRaiser.sfc",
        "sega_smd/Aladdin.md",
        "nintendo_nes/Contra.nes",
        "nintendo_snes/Super Metroid.sfc",
    ]
    LISTS.change(lambda _: Lists(tuple(keys)))
    library = Library(tmp_path)
    browser = Browser(library, visible=5)

    # Ungrouped by default, sorted alphabetically across systems.
    press(browser, Action.CONFIRM)
    assert not browser.lists.group_favorites
    assert [row.label for row in browser.page.rows] == [
        "ActRaiser",
        "Aladdin",
        "Contra",
        "Streets of Rage 2",
        "Super Metroid",
        "Zelda",
    ]
    # Hover Aladdin, toggle grouping on: cursor stays on Aladdin, choice is saved.
    press(browser, Action.DOWN)
    assert label(browser) == "Aladdin"
    press(browser, Action.FAVORITE)
    assert browser.lists.group_favorites
    assert browser.notice == "Grouped by system"
    assert label(browser) == "Aladdin"
    assert [(row.label, row.header, row.count) for row in browser.page.rows] == [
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
    # Position counts games only, not system headers.
    assert browser.page.position == (5, 6)
    # The system header right above Aladdin is visible too.
    assert browser.page.top <= browser.page.cursor - 1

    # Stopping and starting again reloads the saved grouping choice.
    restarted = Browser(library, visible=5)
    press(restarted, Action.CONFIRM)
    assert label(restarted) == "Contra"
    assert (restarted.page.cursor, restarted.page.top) == (1, 0)
    assert restarted.page.position == (1, 6)

    # Up and Down skip headers and wrap cleanly; scrolling back up reveals the top header.
    press(restarted, Action.DOWN, Action.DOWN)
    assert label(restarted) == "ActRaiser"
    press(restarted, Action.UP)
    assert label(restarted) == "Zelda"
    press(restarted, Action.UP)
    assert label(restarted) == "Contra"
    assert restarted.page.top == 0
    press(restarted, Action.UP)
    assert label(restarted) == "Streets of Rage 2"
    press(restarted, Action.DOWN)
    assert label(restarted) == "Contra"
    assert restarted.page.top == 0

    # L and R jump between system groups.
    press(restarted, Action.LETTER_DOWN)
    assert label(restarted) == "ActRaiser"
    press(restarted, Action.DOWN, Action.LETTER_DOWN)
    assert label(restarted) == "Aladdin"
    press(restarted, Action.LETTER_DOWN)
    assert label(restarted) == "Streets of Rage 2"
    press(restarted, Action.LETTER_UP)
    assert label(restarted) == "ActRaiser"
    press(restarted, Action.LETTER_UP)
    assert label(restarted) == "Contra"

    # Page Up and Page Down never land on a header.
    press(restarted, Action.PAGE_DOWN)
    assert label(restarted) == "Aladdin"
    press(restarted, Action.PAGE_UP)
    assert label(restarted) == "Zelda"
    press(restarted, Action.PAGE_UP)
    assert label(restarted) == "Contra"
    assert restarted.page.top == 0

    # Removing the last game in a group moves onto the next game, never onto a header.
    press(restarted, Action.DOWN)
    assert label(restarted) == "Zelda"
    press(restarted, Action.REMOVE, Action.REMOVE)
    assert label(restarted) == "ActRaiser"
    assert restarted.selected is not None and not restarted.selected.header

    # Toggling grouping off while hovering a game keeps hovering that same game.
    press(restarted, Action.DOWN)
    assert label(restarted) == "Super Metroid"
    press(restarted, Action.FAVORITE)
    assert not restarted.lists.group_favorites
    assert restarted.notice == "Sorted by name"
    assert label(restarted) == "Super Metroid"
    assert not any(row.header for row in restarted.page.rows)


def test_only_some_systems_have_a_second_emulator(tmp_path: Path) -> None:
    for name in ("nintendo_n64/Homebrew/petrel.z64", "nintendo_snes/Alpha.sfc"):
        path = tmp_path / "roms" / name
        path.parent.mkdir(parents=True)
        path.touch()
    chosen: dict[str, str] = {}
    browser = Browser(Library(tmp_path), visible=5, emulators=lambda: chosen)
    assert press(browser, Action.EMULATOR) is None  # Not on the first screen.
    rows = [row.label for row in browser.page.rows]
    down = [Action.DOWN] * rows.index("Nintendo 64")
    n64 = BY_FOLDER["nintendo_n64"]
    assert press(browser, *down, Action.CONFIRM, Action.EMULATOR) == SwitchEmulator(n64)
    assert browser.emulator() == "Mupen64Plus"
    chosen["nintendo_n64"] = "gopher64"
    assert browser.emulator() == "gopher64"
    # Also in a folder, for all of the system.
    assert press(browser, Action.CONFIRM, Action.EMULATOR) == SwitchEmulator(n64)
    snes = [Action.DOWN] * ((rows.index("Super Nintendo") - len(down)) % len(rows))
    press(browser, Action.BACK, Action.BACK, *snes, Action.CONFIRM)
    assert browser.page.title == "Super Nintendo"
    assert (browser.emulator(), press(browser, Action.EMULATOR)) == (None, None)

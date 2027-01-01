"""The color schemes: legible, tried as the cursor moves, and kept only when confirmed."""

from pathlib import Path

import pytest

from tests.player import BrowserPlayer, Loop, MenuPlayer, Player
from tests.test_browser import touch
from tubeplay.base import paths, settings
from tubeplay.base.settings import Scheme, Settings
from tubeplay.play.session import Session
from tubeplay.screens import browser, draw, icons, tv, window
from tubeplay.screens.draw import HEIGHT, WIDTH, Scene
from tubeplay.screens.pages import Page, Row
from tubeplay.screens.palettes import PALETTES, Colour
from tubeplay.screens.window import Action


def _light(colour: Colour) -> float:
    """Return the relative luminance of WCAG 2."""
    parts = [part / 255 for part in colour]
    red, green, blue = (p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(one: Colour, other: Colour) -> float:
    low, high = sorted((_light(one), _light(other)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("scheme", Scheme)
def test_every_text_can_be_read_on_what_it_stands_on(scheme: Scheme) -> None:
    look = PALETTES[scheme]
    for text, behind, least in (
        (look.text, look.background, 4.5),
        (look.text, look.stripe, 4.5),
        (look.text, look.panel, 3),  # The signal screen.
        (look.bright, look.bar, 4.5),
        (look.bright, look.panel, 4.5),
        (look.accent, look.panel, 4.5),
        (look.accent, look.background, 4.5),
        (look.accent, look.bar, 3.5),
        (look.dim, look.background, 4),
        (look.dim, look.stripe, 4),
        (look.dim, look.panel, 3),
        (look.danger, look.panel, 4),
        (look.danger, look.background, 4.5),
        (look.used, look.background, 3),
        (look.used, look.bar, 3),
        (look.bar, look.background, 2),  # The cursor.
    ):
        assert contrast(text, behind) >= least, (look.name, text, behind)
    # A bright picture wears the tube.
    assert _light(look.background) < 0.02


def test_every_scheme_has_colors_and_a_name_of_its_own() -> None:
    assert list(PALETTES) == list(Scheme)
    assert len({look.name for look in PALETTES.values()}) == len(Scheme)
    assert {len(look.trim) for look in PALETTES.values()} == {1, 4}
    # A name leaves room for the small picture of its scheme.
    assert all(draw.MARGIN + 8 * len(one.name) < draw.SWATCH_X for one in PALETTES.values())


def test_the_setting_survives_and_an_unknown_scheme_is_the_default() -> None:
    settings.change(lambda _: Settings(scheme=Scheme.MEGA_DRIVE))
    assert settings.load().scheme is Scheme.MEGA_DRIVE
    for stored in ('{"scheme": "no-such-console"}', '{"scheme": 3}', "{}"):
        paths.SETTINGS.write_text(stored)
        assert settings.load().scheme is Scheme.TUBEPLAY


def test_a_scheme_shows_at_once_and_is_kept_only_when_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[Scheme] = []
    monkeypatch.setattr(tv, "report_settings", lambda: told.append(settings.load().scheme))
    settings.change(library=str(tmp_path), scheme=Scheme.GENESIS)
    loop = Loop(monkeypatch, Session(tv.WindowOutput()))
    player, browsing = Player(loop.app.browser.pages), loop.app.browser

    def look() -> str:
        """Return the scheme of the picture on the TV."""
        loop.app.show()
        (fill, *_) = loop.window.pictures[-1].parts
        (name,) = (one.name for one in PALETTES.values() if fill[1] == one.background)
        return name

    player.go("Settings")
    assert look() == "Genesis"
    player.go("Colors")
    # The cursor stands on the one in use, so opening the list changes nothing.
    assert look() == "Genesis"
    assert browsing.words() == ("", "")
    player.press(Action.DOWN)
    assert look() == "Mega Drive"
    assert browsing.words()[1].startswith(f"{icons.CONFIRM} Keep")
    player.press(Action.BACK)
    assert look() == "Genesis"
    assert told == []

    player.press(Action.CONFIRM, Action.DOWN)
    for _ in range(2):  # The second time changes nothing.
        player.press(Action.CONFIRM)
        assert told == [Scheme.MEGA_DRIVE]
    assert [name for name, value in player.values.items() if value == "Chosen"] == ["Mega Drive"]
    player.press(Action.BACK)
    assert look() == "Mega Drive"


@pytest.mark.parametrize("scheme", Scheme)
def test_the_in_game_menu_has_the_colors_of_the_scheme(tmp_path: Path, scheme: Scheme) -> None:
    look = PALETTES[scheme]
    picture = draw.pixels(draw.menu(MenuPlayer(tmp_path).pages, look, 0))

    def at(x: int, y: int) -> tuple[int, ...]:
        return tuple(picture[(y * WIDTH + x) * 4 :][:3])

    assert (at(0, 0), at(5, 100), at(15, 40)) == (look.panel, look.background, look.bar)
    assert (at(0, 27), at(0, 28), at(0, 29)) == (look.panel, look.trim[0], look.trim[0])
    assert at(319, 29) == look.trim[-1]


def scroll(top: int, room: int, total: int) -> tuple[tuple[float, float], bool, bool]:
    """Return the scroll bar's part from top to bottom, and which arrows there are."""
    scene = Scene()
    page = Page("Title", [Row("Row")] * total, room=room)
    wide = scene.scroll(PALETTES[Scheme.TUBEPLAY], 40, 100, top, page)
    places = [(part[2], part[4]) for part in scene.parts if part[0] == "box"]
    assert wide == (draw.WIDE - draw.SCROLL_ROOM if places else draw.WIDE)
    if not places:
        return (0, 0), False, False
    (_, (start, length), *arrows) = places
    up = any(35 <= y < 40 for y, _ in arrows)
    down = any(140 <= y < 145 for y, _ in arrows)
    assert all(35 <= y < 40 or 140 <= y < 145 for y, _ in arrows)
    return (start, start + length), up, down


def test_a_list_that_goes_on_says_so() -> None:
    assert scroll(0, 16, 16) == ((0, 0), False, False)
    assert scroll(0, 16, 32) == ((40, 90), False, True)
    assert scroll(8, 16, 32) == ((65, 115), True, True)
    assert scroll(16, 16, 32) == ((90, 140), True, False)
    # The bar of a very long list can still be seen, and reaches both ends.
    assert scroll(0, 16, 5000)[0] == (40, 48)
    assert scroll(4984, 16, 5000)[0] == (132, 140)


def test_the_first_list_says_how_many_rows_are_out_of_sight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    player = BrowserPlayer(touch(tmp_path, "nintendo_snes/Game.sfc"))
    assert player.browser.words()[0] == ""  # All of it fits.
    # Two rows are for Settings and Exit, and a line between.
    for rows, about in ((5, "1 more system below"), (4, "2 more systems below")):
        monkeypatch.setattr(browser, "VISIBLE", rows)
        assert player.browser.words()[0] == about
    player.press(*[Action.UP] * 3)  # Around to the last system.
    assert player.browser.words()[0] == ""


def test_the_pictures_show_the_buttons_that_do_it() -> None:
    faces = {icons.SOUTH: "a", icons.EAST: "b", icons.WEST: "x", icons.NORTH: "y"}
    for icon, action in (
        (icons.CONFIRM, Action.CONFIRM),
        (icons.BACK, Action.BACK),
        (icons.EMULATOR, Action.EMULATOR),
        (icons.FAVORITE, Action.FAVORITE),
    ):
        assert window._ROLES[faces[icon]] is action
    look = PALETTES[Scheme.TUBEPLAY]
    # The lit button of each diamond: below, right, left, above.
    lit = {}
    for icon in faces:
        scene = Scene()
        scene.line(0, 1, icon, look.text, look)
        picture, bright = draw.pixels(scene), bytes((*look.bright, 255))
        spots = [at for at in range(WIDTH * HEIGHT) if picture[at * 4 :][:4] == bright]
        lit[icon] = (min(at % WIDTH for at in spots), min(at // WIDTH for at in spots), len(spots))
    assert lit == {
        icons.SOUTH: (3, 6, 9),
        icons.EAST: (6, 3, 9),
        icons.WEST: (0, 3, 9),
        icons.NORTH: (3, 0, 9),
    }
    # A line that is too long loses its end, and a picture counts with its width.
    assert icons.width(f"{icons.CONFIRM} Keep") == 9 + 5 * 8
    assert icons.clip(f"{icons.CONFIRM} Keep", 9 + 3 * 8) == f"{icons.CONFIRM} Ke"

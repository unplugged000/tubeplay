"""The color schemes: legible, tried as the cursor moves, and kept only when confirmed."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tubeplay.base import settings
from tubeplay.base.settings import Scheme, Settings
from tubeplay.games.library import Library
from tubeplay.games.records import Lists
from tubeplay.screens import icons, tv
from tubeplay.screens.browser import Action, Browser
from tubeplay.screens.ingame import Canvas, InGameMenu, draw_scroll
from tubeplay.screens.palettes import PALETTES, Colour, Palette

OPEN = (Action.UP, Action.UP, Action.CONFIRM, Action.DOWN, Action.DOWN, Action.CONFIRM)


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
    assert all(tv.MARGIN_X + 8 * len(look.name) < tv.SWATCH_X for look in PALETTES.values())


def test_the_setting_survives_and_an_unknown_scheme_is_the_default(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    settings.save(Settings(scheme=Scheme.MEGA_DRIVE), path)
    assert settings.load(path).scheme is Scheme.MEGA_DRIVE
    for stored in ('{"scheme": "no-such-console"}', '{"scheme": 3}', "{}"):
        path.write_text(stored)
        assert settings.load(path).scheme is Scheme.TUBEPLAY


@pytest.fixture
def browser(tmp_path: Path) -> Browser:
    (tmp_path / "roms/nintendo_snes").mkdir(parents=True)
    (tmp_path / "roms/nintendo_snes/Game.sfc").touch()
    return Browser(Library(tmp_path), Lists(), tv.VISIBLE_ROWS, save=lambda _: None)


def test_a_scheme_shows_at_once_and_goes_again_unless_confirmed(browser: Browser) -> None:
    chosen = [Scheme.GENESIS]
    browser.scheme = lambda: chosen[0]
    for action in OPEN:
        assert browser.shown_scheme() is Scheme.GENESIS
        browser.act(action)
    assert browser.page.title == "Colors"
    # The cursor stands on the one in use, so opening the list changes nothing.
    assert browser.shown_scheme() is Scheme.GENESIS
    assert tv.tips_for(browser) == ""
    browser.act(Action.DOWN)
    assert browser.shown_scheme() is Scheme.MEGA_DRIVE
    assert tv.tips_for(browser).startswith(f"{icons.CONFIRM} Keep")
    browser.act(Action.BACK)
    assert browser.shown_scheme() is Scheme.GENESIS

    browser.act(Action.CONFIRM)
    browser.act(Action.DOWN)
    assert browser.act(Action.CONFIRM) is Scheme.MEGA_DRIVE
    chosen[0] = Scheme.MEGA_DRIVE
    marked = [row.label for row in browser.page.rows if browser.value(row) == "Chosen"]
    assert marked == ["Mega Drive"]
    browser.refresh()  # The PC app changed something: the cursor stays.
    assert browser.shown_scheme() is Scheme.MEGA_DRIVE
    browser.act(Action.BACK)
    assert browser.shown_scheme() is Scheme.MEGA_DRIVE


def test_a_confirmed_scheme_is_saved_and_told_to_the_setup_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    told: list[dict[str, object]] = []
    monkeypatch.setattr(tv, "report_settings", told.append)
    kept: list[Scheme] = []
    problem: list[str | None] = [None]

    def keep() -> str | None:
        if problem[0] is None:
            kept.append(session.settings.scheme)
        return problem[0]

    session: Any = SimpleNamespace(settings=Settings(), keep=keep)
    session.choose = lambda scheme: setattr(session, "settings", Settings(scheme=scheme))
    app = tv.TvApp.__new__(tv.TvApp)
    app.session, app.volume_due = session, None
    assert app._choose_scheme(Scheme.N64) is None
    assert (kept, told) == ([Scheme.N64], [{"scheme": "n64"}])
    assert app._look() is PALETTES[Scheme.N64]
    problem[0] = "The disk is full"
    assert app._choose_scheme(Scheme.NES) == "The disk is full"
    assert len(told) == 1


@pytest.mark.parametrize("scheme", Scheme)
def test_the_in_game_menu_has_the_colors_of_the_scheme(tmp_path: Path, scheme: Scheme) -> None:
    look = PALETTES[scheme]
    menu = InGameMenu("Game", "System", tmp_path, "Game", has_options=False, palette=look)
    picture = menu.render()

    def at(x: int, y: int) -> tuple[int, ...]:
        return tuple(picture[(y * 320 + x) * 4 :][:3])

    assert (at(0, 0), at(5, 100), at(15, 40)) == (look.panel, look.background, look.bar)
    assert (at(0, 27), at(0, 28), at(0, 29)) == (look.panel, look.trim[0], look.trim[0])
    assert at(319, 29) == look.trim[-1]


class Boxes:
    """Keeps every box that was drawn."""

    def __init__(self) -> None:
        self.drawn: list[tuple[int, int, int, int]] = []

    def box(self, x: int, y: int, width: int, height: int, _colour: Colour) -> None:
        self.drawn.append((x, y, width, height))


def scroll(top: int, visible: int, total: int) -> tuple[tuple[int, int], bool, bool]:
    """Return the scroll bar's part from top to bottom, and which arrows there are."""
    on = Boxes()
    draw_scroll(on, PALETTES[Scheme.TUBEPLAY], (300, 40, 100), top, visible, total)
    if not on.drawn:
        return (0, 0), False, False
    (_, start, _, length), arrows = on.drawn[1], on.drawn[2:]
    up = any(35 <= y < 40 for _, y, _, _ in arrows)
    down = any(140 <= y < 145 for _, y, _, _ in arrows)
    assert all(35 <= y < 40 or 140 <= y < 145 for _, y, _, _ in arrows)
    return (start, start + length), up, down


def test_a_list_that_goes_on_says_so() -> None:
    assert scroll(0, 16, 16) == ((0, 0), False, False)
    assert scroll(0, 16, 32) == ((40, 90), False, True)
    assert scroll(8, 16, 32) == ((65, 115), True, True)
    assert scroll(16, 16, 32) == ((90, 140), True, False)
    # The bar of a very long list can still be seen, and reaches both ends.
    assert scroll(0, 16, 5000)[0] == (40, 48)
    assert scroll(4984, 16, 5000)[0] == (132, 140)


def test_the_first_list_says_how_many_rows_are_out_of_sight(browser: Browser) -> None:
    assert tv.status_for(browser) == ""  # All of it fits.
    browser.visible = 5  # Two rows for Settings and Exit, and a line between.
    browser.refresh()
    assert tv.status_for(browser) == "1 more system below"
    browser.visible = 4
    browser.refresh()
    assert tv.status_for(browser) == "2 more systems below"
    for _ in range(3):  # Around to the last system.
        browser.act(Action.UP)
    assert tv.status_for(browser) == ""


def test_a_canvas_takes_the_same_boxes_as_the_tv() -> None:
    look: Palette = PALETTES[Scheme.GAME_BOY]
    canvas = Canvas()
    draw_scroll(canvas, look, (300, 40, 100), 0, 8, 16)
    at = (40 * canvas.width + 300) * 4
    assert tuple(canvas.pixels[at : at + 3]) == look.accent


def test_the_pictures_show_the_buttons_that_do_it() -> None:
    faces = {icons.SOUTH: "a", icons.EAST: "b", icons.WEST: "x", icons.NORTH: "y"}
    for icon, action in (
        (icons.CONFIRM, Action.CONFIRM),
        (icons.BACK, Action.BACK),
        (icons.EMULATOR, Action.EMULATOR),
        (icons.FAVORITE, Action.FAVORITE),
    ):
        assert tv._ROLES[faces[icon]] is action
    look = PALETTES[Scheme.TUBEPLAY]
    # The lit button of each diamond: below, right, left, above.
    lit = {}
    for icon in faces:
        canvas = Canvas(20, 12)
        icons.draw(canvas, 0, 1, icon, look.text, look)
        bright = bytes((*look.bright, 255))
        spots = [
            at // 4 for at in range(0, len(canvas.pixels), 4) if canvas.pixels[at:][:4] == bright
        ]
        lit[icon] = (min(at % 20 for at in spots), min(at // 20 for at in spots), len(spots))
    assert lit == {
        icons.SOUTH: (3, 6, 9),
        icons.EAST: (6, 3, 9),
        icons.WEST: (0, 3, 9),
        icons.NORTH: (3, 0, 9),
    }
    # A line that is too long loses its end, and a picture counts with its width.
    assert icons.width(f"{icons.CONFIRM} Keep") == 9 + 5 * 8
    assert icons.clip(f"{icons.CONFIRM} Keep", 9 + 3 * 8) == f"{icons.CONFIRM} Ke"

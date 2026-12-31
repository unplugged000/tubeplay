"""Draw the TV browser with SDL and run a session from it.

The PC app starts this as `python3 -m tubeplay session`. It sends one
command per line on standard input: `reload`, `pattern on`, `pattern on 50`,
`pattern off` and `stop`. Closed input means that the PC app is gone,
and also stops the session. Status goes to standard output as one JSON object
per line. One with `settings` carries what the player changed on the TV and
the session has saved, for the PC app to take over.
"""

import contextlib
import ctypes
import json
import math
import os
import re
import select
import signal
import sys
import textwrap
import threading
import time
import traceback
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from tubeplay.base import paths, sdl
from tubeplay.base.settings import (
    CORE_FILTER_ON,
    FILTER_CHOICES,
    RUMBLE,
    SCALER_CHOICES,
    Filter,
    Scaler,
    Scheme,
)
from tubeplay.crt.picture import place_area
from tubeplay.games import core_options, states
from tubeplay.games.library import Game
from tubeplay.games.records import Lists
from tubeplay.games.systems import RECOMPS, System
from tubeplay.input.pads import Pad, PadClient, Tracker
from tubeplay.play.overlay import CAPTURE_H, CAPTURE_W, Overlay
from tubeplay.play.retroarch import RetroArch
from tubeplay.play.session import Output, Prepared, Session, SessionError
from tubeplay.play.stage import Stage
from tubeplay.screens import icons, live, saver
from tubeplay.screens.browser import (
    Action,
    Browser,
    Change,
    Exit,
    FilterChoice,
    Filters,
    Folder,
    GameList,
    Row,
    Setting,
    SwitchEmulator,
    Tool,
    plain,
)
from tubeplay.screens.ingame import (
    SCROLL_ROOM,
    SCROLL_WIDTH,
    CommandKind,
    InGameMenu,
    MenuCommand,
    MenuSetting,
    ScreenKind,
    draw_scroll,
    draw_trim,
    render_curtain,
    render_saver,
)
from tubeplay.screens.ingame import (
    SLIDE_STEP as SLIDE_STEP,
)
from tubeplay.screens.ingame import (
    SLIDE_WAIT as SLIDE_WAIT,
)
from tubeplay.screens.ingame import (
    cut as cut,
)
from tubeplay.screens.ingame import (
    slide as slide,
)
from tubeplay.screens.palettes import PALETTES, Colour, Palette
from tubeplay.screens.saver import Saver
from tubeplay.screens.tuner import Request, Tuner

COLUMNS, WIDTH, HEIGHT = 40, 320, 240
MARGIN_X, LIST_TOP, ROW = 20, 37, 10
VISIBLE_ROWS = 16
# A TV hides the edges of its picture. The text keeps 18 lines away from the top
# and from the bottom, which is 7.5% of the height: the title stands on the
# first of these lines, and the last line of text ends on the last.
HEADER, TITLE_Y = 30, 18
STATUS_Y, TIPS_Y = 203, 214
TEXT_COLUMNS = (WIDTH - 2 * MARGIN_X) // 8
# The two lines under the list have narrower letters, so that there is room for all the
# buttons. A TV line has 2560 dots, so they are as sharp as the others.
NARROW = 6
TEXT_WIDTH = WIDTH - 2 * MARGIN_X
REPEAT_DELAY, REPEAT_EVERY = 0.4, 0.05
# A held Up or Down moves faster the longer it is held: the first rows can be
# counted, and a long list still comes to its end. These are the rows in a
# second at first and at last, and the seconds from the one to the other.
SLOWEST, FASTEST, FASTEST_AFTER = 10.0, 40.0, 3.0

BLACK = (0, 0, 0)
# Where the small picture of a color scheme stands in its row.
SWATCH_X, SWATCH_WIDTH = 176, 60
SLOW_MESSAGE = (
    "Not running the best way\n\n"
    "This game has extra input lag. It could not be drawn directly on the TV.\n\n"
    "See the tubeplay window on the PC."
)
SLOW_SECONDS = 3.0
LOST_PAD = "Controller disconnected"
# How often to look whether the TV is still there, and again after it was not.
LOOK_SECONDS, LOOK_AGAIN_SECONDS = 1.0, 0.3

_ROLES = {
    "a": Action.BACK,
    "b": Action.CONFIRM,
    "x": Action.EMULATOR,
    "y": Action.FAVORITE,
    "back": Action.REMOVE,
    "leftshoulder": Action.LETTER_UP,
    "rightshoulder": Action.LETTER_DOWN,
    "dpup": Action.UP,
    "dpdown": Action.DOWN,
    "dpleft": Action.PAGE_UP,
    "dpright": Action.PAGE_DOWN,
    "lefty-": Action.UP,
    "lefty+": Action.DOWN,
    "leftx-": Action.PAGE_UP,
    "leftx+": Action.PAGE_DOWN,
}
_KEYS = {
    0x0D: Action.CONFIRM,
    0x08: Action.BACK,
    0x1B: Action.MENU,
    0x40000052: Action.UP,
    0x40000051: Action.DOWN,
    0x40000050: Action.PAGE_UP,
    0x4000004F: Action.PAGE_DOWN,
    0x4000004B: Action.LETTER_UP,  # Page Up.
    0x4000004E: Action.LETTER_DOWN,  # Page Down.
    0x4000003B: Action.EMULATOR,  # F2.
    0x40000049: Action.FAVORITE,  # Insert.
    0x7F: Action.REMOVE,  # Delete.
}
_REPEATING = {Action.UP, Action.DOWN, Action.PAGE_UP, Action.PAGE_DOWN}
_REPEATING |= {Action.LETTER_UP, Action.LETTER_DOWN}
# Left and Right repeat slowly on a setting: a step of the volume is 5%.
_SIDES = {Action.PAGE_UP, Action.PAGE_DOWN}
VALUE_REPEAT = 0.15
# The buttons that close the in-game menu. The game has them too, so it runs
# again only when they are let go. A button that is held longer than this is
# held for the game.
_CLOSING = {"a", "b", "back", "start"}
LET_GO_SECONDS = 1.0


def repeat_pause(action: Action, repeating: float, *, on_setting: bool = False) -> float:
    """Return the seconds until a held action repeats again.

    `repeating` is how long it has been repeating, in seconds. Only Up and
    Down speed up: a page or a letter is a long way already. `on_setting`
    says that the cursor stands on a setting, which Left and Right change.
    """
    if on_setting and action in _SIDES:
        return VALUE_REPEAT
    if action not in (Action.UP, Action.DOWN):
        return REPEAT_EVERY
    part = min(1.0, max(0.0, repeating) / FASTEST_AFTER)
    return 1 / (SLOWEST + (FASTEST - SLOWEST) * part * math.sqrt(part))


# A volume that the player chose is saved once it has stood this long.
VOLUME_SETTLES = 1.0
# One step of the rumble in the in-game menu, in percent.
RUMBLE_STEP = 10


def report(state: str, **details: object) -> None:
    print(json.dumps({"state": state, **details}), flush=True)


def report_settings(changed: dict[str, object]) -> None:
    """Tell the PC app what the player changed on the TV, and tubeplay saved.

    Without a state: the session goes on with what it does.
    """
    print(json.dumps({"settings": changed}), flush=True)


class Screen:
    """A window on the TV with a 320x240 picture inside the picture area."""

    def __init__(self, *, windowed: bool) -> None:
        self.sdl: Any = sdl.load()
        sdl.check(self.sdl, self.sdl.SDL_Init(sdl.INIT_VIDEO))
        properties = self.sdl.SDL_CreateProperties()
        set_number = self.sdl.SDL_SetNumberProperty
        self.sdl.SDL_SetStringProperty(properties, b"SDL.window.create.title", b"tubeplay")
        if windowed:
            set_number(properties, b"SDL.window.create.width", 960)
            set_number(properties, b"SDL.window.create.height", 720)
        else:
            # The preloaded library puts the window on the TV before it appears.
            # The coordinates tell SDL what to expect.
            place = sdl.shortest_display(self.sdl)
            set_number(properties, b"SDL.window.create.x", place.x)
            set_number(properties, b"SDL.window.create.y", place.y)
            self.sdl.SDL_SetBooleanProperty(properties, b"SDL.window.create.fullscreen", True)
        self.window = self.sdl.SDL_CreateWindowWithProperties(properties)
        sdl.check(self.sdl, self.window)
        self.renderer = self.sdl.SDL_CreateRenderer(self.window, None)
        sdl.check(self.sdl, self.renderer)
        # Drawing happens only when something changes, so it need not wait.
        self.sdl.SDL_SetRenderVSync(self.renderer, 0)
        self.sdl.SDL_DisableScreenSaver()
        if not windowed:
            self.sdl.SDL_HideCursor()
        self.origin = (0.0, 0.0)
        self.scale = (1.0, 1.0)
        # The window's width in dots, and its rows per TV line.
        self.span = (1.0, 1.0)
        # Where boxes are drawn instead: thousandths of the window's width to
        # the right, TV lines down, and narrower around the middle by this
        # share. It shows what another signal would do. See draw_tuner.
        self.preview: tuple[float, float, float] | None = None

    def close(self) -> None:
        self.sdl.SDL_DestroyRenderer(self.renderer)
        self.sdl.SDL_DestroyWindow(self.window)
        self.sdl.SDL_Quit()

    def size(self) -> tuple[int, int]:
        width, height = ctypes.c_int(), ctypes.c_int()
        self.sdl.SDL_GetWindowSizeInPixels(self.window, ctypes.byref(width), ctypes.byref(height))
        return max(1, width.value), max(1, height.value)

    def begin(self, session: Session, colour: Colour) -> None:
        width, height = self.size()
        lines = height if height < 400 else HEIGHT  # A window on the PC has square pixels.
        area = place_area(session.settings.area, width, lines)
        down = height / lines
        self.origin = (float(area.x), area.y * down)
        self.scale = (area.width / WIDTH, area.height / HEIGHT * down)
        self.span = (float(width), down)
        self.sdl.SDL_SetRenderScale(self.renderer, 1.0, 1.0)
        self._colour(BLACK)
        self.sdl.SDL_RenderClear(self.renderer)
        self.box(0, 0, WIDTH, HEIGHT, colour)

    def _colour(self, colour: Colour) -> None:
        self.sdl.SDL_SetRenderDrawColor(self.renderer, *colour, 255)

    def box(self, x: float, y: float, width: float, height: float, colour: Colour) -> None:
        self._colour(colour)
        (left, top), (across, down) = self.origin, self.scale
        # Whole lines, so that no edge falls between two of them.
        upper, lower = round(top + y * down), round(top + (y + height) * down)
        start, wide = left + x * across, width * across
        if self.preview is not None:
            (right, lines, share), (dots, rows) = self.preview, self.span
            start = dots / 2 + (start - dots / 2) * share + right / 1000 * dots
            wide *= share
            upper, lower = upper + round(lines * rows), lower + round(lines * rows)
        rect = sdl.FRect(start, upper, wide, max(1, lower - upper))
        self.sdl.SDL_RenderFillRect(self.renderer, ctypes.byref(rect))

    def text(self, x: float, y: float, text: str, colour: Colour, letter: int = 8) -> None:
        """Write text whose letters are `letter` wide. The font has 8 columns for each."""
        self._colour(colour)
        (left, top), across = self.origin, self.scale[0] * letter / 8
        x = x * 8 / letter
        # The font keeps one font line per TV line, even in a shorter area.
        whole = max(1, round(self.scale[1]))
        self.sdl.SDL_SetRenderScale(self.renderer, across, float(whole))
        at = round(top + y * self.scale[1]) / whole
        self.sdl.SDL_RenderDebugText(self.renderer, left / across + x, at, plain(text).encode())
        self.sdl.SDL_SetRenderScale(self.renderer, 1.0, 1.0)

    def end(self) -> None:
        self.sdl.SDL_RenderPresent(self.renderer)


# What stands in brackets at the end of a game's name: its region, its revision.
_TAGS = re.compile(r"(?<=\S)(?:\s*(?:\([^()]*\)|\[[^\[\]]*\]))+$")


@dataclass(frozen=True)
class Line:
    """What a row of a list shows."""

    name: str
    # The end of a game's name, which matters less. It has narrow letters.
    tags: str = ""
    # At the right end: the value of a setting, or the number of games.
    right: str = ""
    favorite: bool = False

    def _wide(self, at: int) -> int:
        return 8 if at < len(self.name) else NARROW

    def _width(self, start: int) -> int:
        """Return the width of the text without its first characters."""
        name, tags = len(self.name), len(self.tags)
        return 8 * max(0, name - start) + NARROW * min(tags, max(0, name + tags - start))

    @property
    def room(self) -> int:
        """Return the width that the row has for the text."""
        mark = icons.HEART_WIDTH + 5 if self.favorite else 0
        return TEXT_WIDTH - mark - (8 * len(self.right) + 8 if self.right else 0)

    @property
    def hidden(self) -> int:
        """Return how many characters have to slide out before the end shows."""
        length = len(self.name) + len(self.tags)
        return next(at for at in range(length + 1) if self._width(at) <= self.room)

    def slid(self, stood: float) -> int:
        """Return how far the text has slid when the cursor came `stood` seconds ago."""
        length = len(self.name) + len(self.tags)
        return slide(length, length - self.hidden, stood)

    def shown(self, slid: int = 0) -> tuple[str, str]:
        """Return what the row shows of the name and of the tags. Two dots stand for more."""
        name = len(self.name)
        if self._width(slid) <= self.room:
            return self.name[slid:], self.tags[max(0, slid - name) :]
        end, used = slid, 0
        while used + 3 * self._wide(end) <= self.room:
            used += self._wide(end)
            end += 1
        if end < name:
            return self.name[slid:end] + "..", ""
        return self.name[slid:], self.tags[max(0, slid - name) : end - name] + ".."


def line_of(browser: Browser, row: Row, *, chosen: bool) -> Line:
    """Return what a row shows. `chosen` is the one under the cursor."""
    value = _value(browser, row, chosen=chosen)
    right = plain(value or ("" if row.count is None else str(row.count)))
    name, tags = plain(f"{row.label}/" if row.folder else row.label), ""
    if isinstance(row.open, Game) and (found := _TAGS.search(name)):
        name, tags = name[: found.start()], found.group()
    return Line(name, tags, right, browser.marked(row))


def _value(browser: Browser, row: Row, *, chosen: bool) -> str:
    """Return a row's value. The arrows say that Left and Right change it."""
    value = browser.value(row)
    return f"< {value} >" if value and chosen and isinstance(row.open, Setting) else value


def slid(browser: Browser, stood: float) -> int:
    """Return how far the name under the cursor has slid. See `slide`."""
    row = browser.selected
    return 0 if row is None else line_of(browser, row, chosen=True).slid(stood)


def draw_browser(screen: Screen, session: Session, browser: Browser, stood: float = 0.0) -> None:
    """Draw the list. The cursor came to its row `stood` seconds ago."""
    look = PALETTES[browser.shown_scheme()]
    screen.begin(session, look.background)
    page = browser.page
    screen.box(0, 0, WIDTH, HEADER, look.panel)
    draw_trim(screen, look, HEADER)
    screen.text(MARGIN_X, TITLE_Y, page.title[:TEXT_COLUMNS], look.accent)
    here, total = page.position
    place = f"{here}/{total}"
    emulator = browser.emulator()
    if emulator and len(page.title) + len(emulator) + 2 + len(place) < TEXT_COLUMNS:
        place = f"{emulator}  {place}"
    if len(page.title) + len(place) < TEXT_COLUMNS:
        screen.text(WIDTH - MARGIN_X - 8 * len(place), TITLE_Y, place, look.dim)
    left, wide, room = MARGIN_X - 6, WIDTH - 2 * MARGIN_X + 12, browser.room(page)
    area = (left + wide - SCROLL_WIDTH, LIST_TOP - 1, room * ROW)
    draw_scroll(screen, look, area, page.top, room, page.scrolled)
    end = min(page.scrolled, page.top + room)
    scrolled = wide - (SCROLL_ROOM if page.scrolled > room else 0)
    for line, at in enumerate(range(page.top, end)):
        _draw_row(screen, look, browser, at, (left, LIST_TOP + line * ROW, scrolled), stood)
    if page.pinned:
        screen.box(left, LIST_TOP + room * ROW + 6, wide, 1, look.panel)
    for line, at in enumerate(range(page.scrolled, len(page.rows)), room + 1):
        _draw_row(screen, look, browser, at, (left, LIST_TOP + line * ROW, wide), stood)
    status = browser.notice or status_for(browser)
    colour = look.accent if browser.notice else look.dim
    for y, text, shade in ((STATUS_Y, status, colour), (TIPS_Y, tips_for(browser), look.dim)):
        shown = icons.clip(text, TEXT_WIDTH, NARROW)
        icons.draw(screen, MARGIN_X, y, shown, shade, look, NARROW)
    if browser.message:
        draw_message(screen, look, browser.message)
    screen.end()


def _draw_row(
    screen: Screen,
    look: Palette,
    browser: Browser,
    at: int,
    place: tuple[int, int, int],
    stood: float,
) -> None:
    """Draw one row of the list. `place` is its left edge, the top of its text, and its width."""
    left, y, wide = place
    row, chosen = browser.page.rows[at], at == browser.page.cursor
    if chosen or row.header:
        screen.box(left, y - 1, wide, ROW, look.bar if chosen else look.panel)
    line = line_of(browser, row, chosen=chosen)
    name, tags = line.shown(line.slid(stood) if chosen else 0)
    colour = look.accent if row.folder or row.header else look.text
    if name:
        screen.text(MARGIN_X, y, name, look.bright if chosen else colour)
    if tags:
        after = MARGIN_X + 8 * len(name)
        screen.text(after, y, tags, look.bright if chosen else look.dim, NARROW)
    if line.favorite:
        icons.draw_heart(screen, WIDTH - MARGIN_X - icons.HEART_WIDTH, y, look.accent)
    if isinstance(row.open, Scheme):
        _draw_swatch(screen, y, PALETTES[row.open])
    if line.right:
        # A value that can change stands out. A number does not.
        shade = look.accent if browser.value(row) else look.bright
        at_right = WIDTH - MARGIN_X - 8 * len(line.right)
        screen.text(at_right, y, line.right, shade if chosen else look.dim)


def _draw_swatch(screen: Screen, y: int, palette: Palette) -> None:
    """Draw a small picture of a color scheme: title bar, cursor and trim, on its background."""
    screen.box(SWATCH_X, y, SWATCH_WIDTH, 8, palette.background)
    half = (SWATCH_WIDTH - 4) // 2
    screen.box(SWATCH_X + 2, y + 1, half / 2, 6, palette.panel)
    screen.box(SWATCH_X + 2 + half / 2, y + 1, half / 2, 6, palette.bar)
    part = half / len(palette.trim)
    for number, colour in enumerate(palette.trim):
        screen.box(SWATCH_X + 2 + half + number * part, y + 1, part, 6, colour)


def about_filter(browser: Browser) -> list[str]:
    """Return the two lines about the filter under the cursor."""
    row = browser.selected
    if row is None or not isinstance(row.open, Filters | FilterChoice):
        return ["", ""]
    text = FILTER_CHOICES[row.open.filter][1] if isinstance(row.open, FilterChoice) else ""
    if core_options.saved_cable_filter_on(row.open.system):
        text = CORE_FILTER_ON
    return [*textwrap.wrap(text, TEXT_WIDTH // NARROW), "", ""][:2]


def status_for(browser: Browser) -> str:
    """Return what the line under the list says while there is nothing to tell.

    Favorites and Recents mix the systems, so the line names that of the game
    under the cursor. The list of one system has its name as the title. If it
    is longer than the screen, the line names the buttons that go through it
    faster. The first list says how many systems are out of sight.
    """
    row, place = browser.selected, browser.page.place
    if row is None or browser.message is not None:
        return ""
    if isinstance(place, GameList):
        if not isinstance(row.open, Game):
            return ""
        if row.open.system is RECOMPS and row.open.folder:
            return f"{row.open.system.name} - {row.open.folder[0]}"
        return row.open.system.name
    if isinstance(place, Folder) and len(browser.page.rows) > browser.visible:
        return f"{icons.L} {icons.R} Next letter   {icons.SIDES} Page"
    if place is None and (below := browser.below()):
        return f"{below} more system{'s' if below > 1 else ''} below"
    return about_filter(browser)[0]


def tips_for(browser: Browser) -> str:
    """Return the buttons that are worth knowing where the cursor stands.

    Confirm and Back are found by trying. These are not: the button that adds
    a favorite, the one that removes a game from a list, the one that groups
    Favorites by system, and the one that switches the emulator. The arrows
    around a setting's value say how to change it.
    """
    if browser.message is not None:
        return f"{icons.CONFIRM} {icons.BACK} Close"
    row, place = browser.selected, browser.page.place
    if row is not None and isinstance(row.open, Scheme):
        keep = f"{icons.CONFIRM} Keep   {icons.BACK} Leave it as it was"
        return "" if browser.value(row) else keep
    switch = f"{icons.EMULATOR} Emulator" if browser.emulator() is not None else ""
    if row is None or not isinstance(row.open, Game):
        return switch or about_filter(browser)[1]
    if isinstance(place, GameList):
        if place.name == "recents":
            other = "Favorite"
        elif browser.lists.group_favorites:
            other = "By name"
        else:
            other = "By system"
        return f"{icons.SELECT} Remove   {icons.FAVORITE} {other}"
    favorite = f"{icons.FAVORITE} Favorite"
    if browser.removable() is not None:
        favorite = f"{icons.SELECT} Unfavorite"
    return f"{favorite}   {switch}".rstrip()


def draw_message(screen: Screen, palette: Palette, message: str) -> None:
    lines: list[str] = []
    for paragraph in message.split("\n"):
        lines += textwrap.wrap(paragraph, TEXT_COLUMNS - 4) or [""]
    lines = lines[:16]
    height = len(lines) * ROW + 16
    top = (HEIGHT - height) // 2
    screen.box(MARGIN_X - 4, top - 2, WIDTH - 2 * MARGIN_X + 8, height + 4, palette.bright)
    screen.box(MARGIN_X - 2, top, WIDTH - 2 * MARGIN_X + 4, height, palette.panel)
    for number, line in enumerate(lines):
        at = top + 9 + number * ROW
        icons.draw(screen, MARGIN_X + 10, at, line, palette.bright, palette)


def draw_notice(screen: Screen, session: Session, palette: Palette, message: str) -> None:
    screen.begin(session, BLACK)
    lines = [part for text in message.split("\n") for part in textwrap.wrap(text, TEXT_COLUMNS)]
    for number, line in enumerate(lines):
        screen.text((WIDTH - 8 * len(line)) / 2, 112 + number * ROW, line, palette.text)
    screen.end()


def draw_saver(screen: Screen, session: Session, place: tuple[int, int]) -> None:
    """Draw the screen saver: black, with its word where it stands now."""
    screen.begin(session, BLACK)
    screen.text(*place, saver.WORD, saver.COLOUR)
    screen.end()


def draw_pattern(screen: Screen, session: Session, palette: Palette) -> None:
    """Draw the test pattern, and say what it is for."""
    screen.begin(session, BLACK)
    _draw_marks(screen)
    screen.text(76, 100, "White box: picture area", palette.bright)
    screen.text(76, 112, "It should touch the", palette.text)
    screen.text(76, 122, "edges of the screen.", palette.text)
    screen.end()


def draw_tuner(
    screen: Screen, session: Session, palette: Palette, tuner: Tuner, now: float
) -> None:
    """Draw the test pattern where the chosen signal would put it, and the choice."""
    screen.begin(session, BLACK)
    screen.preview = tuner.preview()
    _draw_marks(screen)
    screen.preview = None
    lines = tuner_lines(tuner, now, both=session.slow_mode is not None)
    # The pattern can lie under the words now.
    screen.box(36, 92, 248, 12 * len(lines) + 8, palette.panel)
    for number, line in enumerate(lines):
        colour = palette.text if number else palette.accent
        icons.draw(screen, 44, 98 + 12 * number, line, colour, palette)
    screen.end()


def tuner_lines(tuner: Tuner, now: float, *, both: bool) -> list[str]:
    """Return what the signal screen says. A line has room for 232 pixels."""
    if tuner.deciding:
        left = tuner.seconds_left(now)
        wait = "The TV is changing..." if left is None else f"Going back in {left} s"
        return ["Keep this picture?", f"{icons.CONFIRM} Keep   {icons.BACK} Undo", wait]
    place = tuner.chosen
    lines = [
        f"Signal for {50 if tuner.slow else 60} Hz games",
        f"Left/right {place.x:+d}   Up/down {place.y:+d}",
        f"Width {place.width}%   {icons.L} {icons.R}",
        # The pattern moves at once. The TV's signal does not: see tuner.py.
        f"Preview only. {icons.CONFIRM} Try it",
        f"{icons.BACK} Leave",
    ]
    if both:
        lines.append(f"{icons.NORTH} {60 if tuner.slow else 50} Hz games")
    return lines


def _draw_marks(screen: Screen) -> None:
    """Draw the edges of the picture area, a grid, and a circle's box."""
    for x in range(0, WIDTH, 20):
        screen.box(x, 0, 0.5, HEIGHT, (72, 72, 72))
    for y in range(0, HEIGHT, 20):
        screen.box(0, y, WIDTH, 1, (72, 72, 72))
    for inset, colour in ((0, (255, 255, 255)), (8, (255, 64, 64)), (16, (64, 255, 64))):
        width, height = WIDTH - 2 * inset, HEIGHT - 2 * inset
        edges: tuple[tuple[float, float, float, float], ...] = (
            (inset, inset, width, 1),
            (inset, HEIGHT - inset - 1, width, 1),
            (inset, inset, 0.8, height),
            (WIDTH - inset - 0.8, inset, 0.8, height),
        )
        for edge in edges:
            screen.box(*edge, colour)
    for number, colour in enumerate(
        ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255), (128, 128, 128), (32, 32, 32))
    ):
        screen.box(70 + number * 30, 60, 30, 30, colour)
    for line in range(24):
        screen.box(70, 150 + line, 180, 1, (255, 255, 255) if line % 2 else (0, 0, 0))


class Inputs:
    """Turn controllers and the keyboard into actions, with repeat while held.

    The controllers arrive from a process of their own, so nothing here waits
    for one. See pads.py.
    """

    def __init__(self, library: Any) -> None:
        self.sdl = library
        self.client = PadClient()
        self.tracker = Tracker()
        self.held: Action | None = None
        # When the held action repeats next, and when it began to repeat.
        self.next_repeat = self.repeats_from = 0.0
        # The cursor stands on a setting. See `repeat_pause`.
        self.on_setting = False
        self.window_changed = False
        # Something was pressed, with or without a meaning here. See saver.py.
        self.touched = False
        # The controllers that were pressed since the last game ended, and
        # whether one of them went away. See TvApp._wait_for_game.
        self.used: set[int] = set()
        self.lost_pad = self.lost_meanwhile = False

    @property
    def pads(self) -> list[Pad]:
        return self.client.pads

    def _press(self, action: Action) -> Action:
        if action in _REPEATING:
            self.held = action
            self.next_repeat = self.repeats_from = time.monotonic() + REPEAT_DELAY
        return action

    def _let_go(self, action: Action | None) -> None:
        if action is self.held:
            self.held = None

    def _keyboard(self) -> tuple[list[Action], bool]:
        actions: list[Action] = []
        close = False
        event = sdl.Event()
        while self.sdl.SDL_PollEvent(ctypes.byref(event)):
            if event.type == sdl.QUIT:
                # When the desktop is gone, SDL reports this without end.
                return actions, True
            if event.type in sdl.WINDOW_EVENTS:
                self.window_changed = True
            elif event.type == sdl.KEY_DOWN_EVENT:
                self.touched = True
                if event.key.key in _KEYS and not event.key.repeat:
                    actions.append(self._press(_KEYS[event.key.key]))
            elif event.type == sdl.KEY_UP_EVENT:
                self._let_go(_KEYS.get(event.key.key))
        return actions, close

    def _controllers(self) -> list[Action]:
        actions = []
        changed, events = self.client.read()
        if changed:
            # A controller may have left with a button held down.
            self.held = None
        for pad, event in events:
            for role, pressed in self.tracker.feed(pad, event):
                self.touched |= pressed
                if pressed:
                    self.used.add(pad.number)
                if role == "guide":
                    if pressed:
                        actions.append(Action.MENU)
                    continue
                if role in ("back", "start") and pressed:
                    partner = "start" if role == "back" else "back"
                    if (pad.number, partner) in self.tracker.pressed:
                        actions.append(Action.MENU)
                        continue
                if role not in _ROLES:
                    continue
                if pressed:
                    actions.append(self._press(_ROLES[role]))
                else:
                    self._let_go(_ROLES[role])
        if changed:
            here = {pad.number for pad in self.client.pads}
            self.lost_pad |= not self.used <= here
            self.used &= here
            # Nobody lets go of a button on a controller that is gone.
            self.tracker.pressed = {key for key in self.tracker.pressed if key[0] in here}
        return actions

    def wait(self, seconds: float) -> tuple[list[Action], bool]:
        """Return the actions so far, and whether the window asked to close."""
        deadline = time.monotonic() + seconds
        self.window_changed = self.touched = False
        # A controller that went away while `let_go` waited is told now.
        self.lost_pad, self.lost_meanwhile = self.lost_meanwhile, False
        while True:
            actions, close = self._keyboard()
            actions += self._controllers()
            now = time.monotonic()
            if self.held is not None and now >= self.next_repeat:
                repeating = now - self.repeats_from
                pause = repeat_pause(self.held, repeating, on_setting=self.on_setting)
                # A repeat that came a little late does not delay the next one.
                self.next_repeat = max(now, self.next_repeat + pause)
                actions.append(self.held)
            news = self.window_changed or self.touched or self.lost_pad
            if actions or close or news or now >= deadline:
                return actions, close
            # The keyboard has no file to wait for, so look at it now and then.
            pause = min(0.01, deadline - now)
            if self.held is not None:
                pause = min(pause, max(0.0, self.next_repeat - now))
            select.select([self.client.fd] if self.client.alive else [], [], [], pause)

    def holding(self) -> bool:
        """Return whether a controller holds a button that closes the in-game menu."""
        return any(role in _CLOSING for _, role in self.tracker.pressed)

    def let_go(self, seconds: float) -> None:
        """Wait until the buttons that close the in-game menu are let go, at most this long.

        What is pressed meanwhile is dropped. A controller that goes away
        meanwhile is told by the next `wait`.
        """
        deadline = time.monotonic() + seconds
        lost = False
        while self.holding() and time.monotonic() < deadline:
            self.wait(0.01)
            lost |= self.lost_pad
        self.lost_meanwhile = lost

    def forget(self) -> None:
        """Drop everything that was pressed while a game had the controller."""
        self._keyboard()
        self._controllers()
        self.held = None
        self.used.clear()

    def close(self) -> None:
        self.client.close()


class Commands:
    """Lines on standard input from the PC app."""

    def __init__(self, *, follow: bool) -> None:
        self.follow = follow
        self.buffer = b""

    def read(self) -> list[str]:
        if not self.follow or not select.select([0], [], [], 0)[0]:
            return []
        data = os.read(0, 4096)
        if not data:
            self.follow = False
            return ["stop"]
        *lines, self.buffer = (self.buffer + data).split(b"\n")
        return [line.decode(errors="replace").strip() for line in lines]


def _mtime_ns(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _wait_for_write(path: Path, before: int | None, running: RetroArch, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and running.process.poll() is None:
        current = _mtime_ns(path)
        if current is not None and current != before:
            return True
        time.sleep(0.02)
    current = _mtime_ns(path)
    return current is not None and current != before


class TvApp:
    """The TV browser, from Start to Stop."""

    def __init__(self, session: Session, commands: Commands, *, windowed: bool = False) -> None:
        self.session = session
        self.commands = commands
        self.windowed = windowed
        self.pattern = False
        # The test pattern is for placing the signal of 50 Hz modes.
        self.pattern_slow = False
        # The screen that places the signal, while the player has it open.
        self.tuner: Tuner | None = None
        # When to save a volume that the player chose on the TV. See `_keep_volume`.
        self.volume_due: float | None = None
        # The row that the cursor stands on and since when, and how far its
        # name had slid in the last picture. See `slide`.
        self.standing: tuple[object, ...] = ()
        self.standing_since = 0.0
        self.slid = 0
        # The same for the in-game menu while it is open.
        self.menu_standing: tuple[object, ...] = ()
        self.menu_standing_since = 0.0
        self.menu_slid: tuple[int, ...] = ()
        self.stopping = False
        # The player chose Relaunch: the game that ends now starts again.
        self.relaunch = False
        # tubeplay's own code, and the version that the in-game menu has. See live.py.
        self.code = live.Code()
        self.menu_code: live.Version | None = None
        # End this session for a new one with new code. The text is the key of the
        # game that starts there at once, or empty for the game list.
        self.again: str | None = None
        if not windowed:
            os.environ["TUBEPLAY_OUTPUT"] = str(session.output.position())
        self.screen = Screen(windowed=windowed)
        self.inputs = Inputs(self.screen.sdl)
        self.still = False  # The controllers may not rumble: the in-game menu is open.
        self._rumble()
        self.next_look, self.misses = 0.0, 0
        self.library_stamp = session.library.stamp()
        self.next_library_look = time.monotonic() + 2.0
        self.saver = Saver(session.settings.screen_saver)
        self.browser = Browser(
            session.library,
            Lists.load(),
            VISIBLE_ROWS,
            save=self._save_lists,
            values=self._values,
            filters=lambda: session.settings.filters,
            emulators=lambda: session.settings.emulators,
            scheme=lambda: session.settings.scheme,
        )
        if session.warnings:
            self.browser.message = "\n\n".join(session.warnings)

    def _save_lists(self, lists: Lists) -> None:
        try:
            lists.save()
        except OSError as error:
            self.browser.message = f"The list could not be saved.\n\n{error}"

    def _commands(self) -> bool:
        """Follow the PC app. Return whether to draw again."""
        changed = False
        for command in self.commands.read():
            changed = True
            match command:
                case "stop":
                    self.stopping = True
                case "reload":
                    self.session.reload()
                    self.session.library.reload()
                    self.library_stamp = self.session.library.stamp()
                    self.browser.refresh()
                    self.saver.minutes = self.session.settings.screen_saver
                    self.inputs.client.reload()
                    self._rumble(still=self.still)
                    if self.tuner is not None:
                        # The PC app has the last word, also on a signal
                        # that was only being tried.
                        self._open_tuner(slow=self.tuner.slow)
                case "pattern on" | "pattern on 50" | "pattern off":
                    self.pattern = command != "pattern off"
                    self.pattern_slow = command.endswith("50")
        return changed

    def _rumble(self, *, still: bool = False) -> None:
        """Let the controllers rumble as strongly as the player wants, or not at all.

        A game that is paused cannot stop a rumble that it began.
        """
        self.still = still
        self.inputs.client.rumble(0 if still else self.session.settings.rumble)

    def draw(self) -> None:
        if self.saver.dark:
            draw_saver(self.screen, self.session, self.saver.place())
        elif self.tuner is not None:
            draw_tuner(self.screen, self.session, self._look(), self.tuner, time.monotonic())
        elif self.pattern:
            draw_pattern(self.screen, self.session, self._look())
        else:
            stood = self._stood()
            self.slid = slid(self.browser, stood)
            draw_browser(self.screen, self.session, self.browser, stood)

    def _look(self) -> Palette:
        """Return the player's colors. The TV browser's lists can try others: `shown_scheme`."""
        return PALETTES[self.session.settings.scheme]

    def _stood(self) -> float:
        """Return the seconds that the cursor has stood on its row."""
        now = time.monotonic()
        page = self.browser.page
        row = self.browser.selected
        line = line_of(self.browser, row, chosen=True) if row else None
        here = (len(self.browser.stack), page.title, page.cursor, len(page.rows), line)
        if here != self.standing:
            self.standing, self.standing_since = here, now
        return now - self.standing_since

    def _slides(self) -> bool:
        """Return whether the list is on the screen with a name that slides."""
        row = self.browser.selected
        if (
            self.saver.dark
            or self.pattern
            or self.tuner is not None
            or self.browser.message is not None
            or row is None
        ):
            return False
        return line_of(self.browser, row, chosen=True).hidden > 0

    def _menu_stood(self, menu: InGameMenu) -> float:
        """Return the seconds that the in-game menu's cursor has stood on its row."""
        now = time.monotonic()
        here = menu.standing()
        if here != self.menu_standing:
            self.menu_standing, self.menu_standing_since = here, now
        return now - self.menu_standing_since

    def _show_menu(self, overlay: Overlay, menu: InGameMenu) -> None:
        stood = self._menu_stood(menu)
        self.menu_slid = menu.slid(stood)
        overlay.show(menu.render(stood))

    def _new_code(self) -> live.Version | None:
        """Return the version of new code that can run, while the player wants that."""
        return self.code.ready() if self.session.settings.live_code else None

    def run(self, first: str = "") -> None:
        """Show the game list until the end. `first` is the key of a game to start with."""
        report("browsing")
        self.draw()
        game = self.session.library.find(first) if first else None
        if game is not None:
            self.play(game)
        drawn = time.monotonic()
        while not self.stopping and self.again is None:
            if self.tuner is None and not self.pattern and self._new_code():
                self.again = ""
                return
            busy = self.inputs.held is not None or self._slides()
            actions, close = self.inputs.wait(0.02 if busy else 0.1)
            doing = self._commands() or bool(actions)
            changed = doing or self.inputs.window_changed
            if close:
                return
            if doing or self.inputs.touched:
                if self.saver.touch():
                    # The first press only brings the picture back.
                    self.standing = ()
                    actions, changed = [], True
            elif not self.saver.dark and self.saver.rest():
                changed = True
            if not self.windowed and self._tv_is_gone():
                # GNOME has moved the window to the PC's monitor by now.
                raise SessionError("The TV output was disconnected")
            moved = self.session.signal_moved()
            if not self.windowed and (moved or self._slow() != self.session.slow_shown):
                self._close_window()
                if moved:
                    self.session.move_signal()
                self.session.show_slow(self._slow())
                self._open_window()
                changed = True
            if self.tuner is None and not self.pattern and self._refresh_library():
                changed = True
            if self.tuner is not None:
                changed = self._follow_tuner(self.tuner, actions) or changed
                actions = []
            self._keep_volume()
            for action in actions:
                chosen = None if self.pattern else self.browser.act(action)
                if chosen is Exit.EXIT:
                    return
                if isinstance(chosen, Change):
                    self._change(chosen)
                if isinstance(chosen, FilterChoice):
                    # One that cannot be saved still holds until Stop.
                    self.browser.message = self._choose_filter(chosen)
                if isinstance(chosen, Scheme):
                    self.browser.message = self._choose_scheme(chosen)
                if isinstance(chosen, SwitchEmulator):
                    self.browser.message = self._switch_emulator(chosen.system)
                if chosen is Tool.SIGNAL:
                    self._open_tuner(slow=False)
                    break
                if isinstance(chosen, Game):
                    self.play(chosen)
                    self.standing = ()
                    break
            if self._slides() and slid(self.browser, self._stood()) != self.slid:
                changed = True
            row = self.browser.selected
            self.inputs.on_setting = row is not None and isinstance(row.open, Setting)
            # Draw now and then in any case, for a window that lost its picture.
            if changed or time.monotonic() - drawn > 1:
                self.draw()
                drawn = time.monotonic()

    def _slow(self) -> bool:
        """Return whether the TV browser belongs in a 50 Hz mode now."""
        if self.session.slow_mode is None:
            return False
        if self.tuner is not None:
            return self.tuner.slow
        return self.pattern and self.pattern_slow

    def _open_tuner(self, *, slow: bool) -> None:
        """Open the screen that places the signal of one kind of mode."""
        # Saving later would also save a signal that is only being tried.
        self._keep_volume(now=True)
        chosen = self.session.settings
        place = (chosen.signal_50 if slow else None) or chosen.signal
        self.tuner = Tuner(place, slow)

    def _follow_tuner(self, tuner: Tuner, actions: list[Action]) -> bool:
        """Do what the player asks on the signal screen. Return whether to draw again."""
        now = time.monotonic()
        if self.windowed or not self.session.signal_moved():
            tuner.shown(now)  # The TV shows what was asked for.
        requests = [tuner.undo()] if tuner.expired(now) else []
        requests += [request for action in actions if (request := tuner.act(action))]
        for request in requests:
            match request:
                case Request.APPLY:
                    name = "signal_50" if tuner.slow else "signal"
                    self.session.choose(**{name: tuner.applied})
                case Request.KEEP:
                    self._keep_signal()
                    break
                case Request.KIND if self.session.slow_mode is not None:
                    self._open_tuner(slow=not tuner.slow)
                    break
                case Request.LEAVE:
                    self.tuner = None
                    break
        # The seconds that are left count down on the screen.
        return bool(actions or requests) or tuner.deadline is not None

    def _keep_signal(self) -> None:
        """Save the signal that the player confirmed, and tell the PC app."""
        problem = self.session.keep()
        if problem is not None:
            self.browser.message = problem
            self.tuner = None  # The message is part of the game list.
            return
        chosen = self.session.settings
        slow = None if chosen.signal_50 is None else asdict(chosen.signal_50)
        report("browsing", settings={"signal": asdict(chosen.signal), "signal_50": slow})

    def _refresh_library(self) -> bool:
        """Rescan the Library when a folder under `roms/` changes on disk."""
        now = time.monotonic()
        if now < self.next_library_look:
            return False
        self.next_library_look = now + 2.0
        stamp = self.session.library.stamp()
        if stamp == self.library_stamp:
            return False
        self.library_stamp = stamp
        self.session.library.reload()
        self.browser.refresh()
        return True

    def _tv_is_gone(self) -> bool:
        """Look now and then whether the TV is still one of the monitors.

        One look is not enough: GNOME's list can be empty while it changes.
        """
        now = time.monotonic()
        if now < self.next_look:
            return False
        try:
            self.session.output.position()
        except SessionError:
            self.misses += 1
        except OSError:
            pass  # No answer says nothing about the TV.
        else:
            self.misses = 0
        self.next_look = now + (LOOK_AGAIN_SECONDS if self.misses else LOOK_SECONDS)
        return self.misses > 2

    def _say(self, message: str) -> None:
        draw_notice(self.screen, self.session, self._look(), message)

    def _prepare(self, game: Game) -> Prepared | str:
        """Prepare a game in the background, so that the window stays alive."""
        answer: list[Prepared | str] = []
        said: list[str] = []

        def work() -> None:
            answer.append(self.session.prepare(game, said.append))

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        while worker.is_alive():
            worker.join(0.05)
            self.inputs.wait(0)
            self._commands()
            if said:
                self._say(said[-1])
            if self.stopping:
                return "Stopped."
        return answer[0] if answer else "The game could not be prepared."

    def _values(self) -> dict[Setting, str]:
        """Return what the Audio list shows. Nothing while the sound comes from the PC."""
        if self.session.audio.sink is None:
            return {}
        return {
            Setting.VOLUME: f"{self.session.settings.volume}%",
            Setting.SOUND: "Off" if self.session.muted else "On",
        }

    def _change(self, change: Change) -> None:
        """Change the TV's sound, as the player asked in the Audio list."""
        if change.setting is Setting.SOUND:
            self.session.mute()
        elif change.step:
            before = self.session.settings.volume
            self.session.turn_volume(change.step)
            if self.session.settings.volume != before:
                self.volume_due = time.monotonic() + VOLUME_SETTLES

    def _choose_filter(self, choice: FilterChoice) -> str | None:
        """Give a system an analog filter, and save that. Return what went wrong, if anything."""
        # Saving also saves a volume that the player has only just chosen.
        self._keep_volume(now=True)
        self.session.choose_filter(choice.system, choice.filter)
        problem = self.session.keep()
        if problem is None:
            report_settings({"filters": self.session.settings.filters})
        return problem

    def _choose_scheme(self, scheme: Scheme) -> str | None:
        """Use a color scheme from now on, and save that, as with a filter."""
        self._keep_volume(now=True)
        self.session.choose(scheme=scheme)
        problem = self.session.keep()
        if problem is None:
            report_settings({"scheme": scheme})
        return problem

    def _switch_emulator(self, system: System) -> str | None:
        """Give a system its other emulator, and save that, as with a filter."""
        self._keep_volume(now=True)
        self.session.switch_emulator(system)
        problem = self.session.keep()
        self.browser.notice = f"Emulator: {self.browser.emulator()}"
        if problem is None:
            report_settings({"emulators": self.session.settings.emulators})
        return problem

    def _choose_rumble(self, step: int) -> str | None:
        """Change how strongly the controllers rumble, and save that, as with a filter.

        It holds once the menu is closed.
        """
        low, high = RUMBLE
        wanted = min(high, max(low, self.session.settings.rumble + step * RUMBLE_STEP))
        if wanted == self.session.settings.rumble:
            return None
        self._keep_volume(now=True)
        self.session.choose(rumble=wanted)
        problem = self.session.keep()
        if problem is None:
            report_settings({"rumble": wanted})
        return problem

    def _menu_settings(self, game: Game) -> list[MenuSetting]:
        """Return tubeplay's settings for the in-game menu. They hold for other games, too.

        The signal position is not among them: moving it takes a new mode, and the
        game has the TV.
        """
        rows = [self._filter_setting(game)]
        if game.system.screen is not None:
            rows.append(self._scaler_setting(game))
        if sound := self._values():
            back = "Back on at the next Start."
            rows += [
                MenuSetting("volume", "Volume", sound[Setting.VOLUME]),
                MenuSetting("sound", "Sound", sound[Setting.SOUND], back),
            ]
        rumble = self.session.settings.rumble
        strength = f"{rumble}%" if rumble else "Off"
        return [*rows, MenuSetting("rumble", "Rumble", strength, "Of the controller. All games.")]

    def _filter_setting(self, game: Game) -> MenuSetting:
        name, effect = FILTER_CHOICES[self._filter(game)]
        about = f"{effect}. " if effect else ""
        # The same reasons as in `picture_for`.
        if game.system.native_width:
            why = "Not available at higher resolutions."
        elif game.vertical:
            why = "Not available for vertical games."
        elif self.session.cable_filter_on():
            why = CORE_FILTER_ON
        elif (
            game.system.screen is not None
            and self.session.settings.handheld_scaler is Scaler.FSR
            and not self.session.handheld_unscaled_reason(game)
        ):
            why = "Not available with Edge-adaptive (FSR)."
        else:
            return MenuSetting("filter", "Filter", name, f"{about}All {game.system.name} games.")
        return MenuSetting("filter", "Filter", "-", why, fixed=True)

    def _filter(self, game: Game) -> Filter:
        return self.session.settings.filters.get(game.system.folder, Filter.OFF)

    def _scaler_setting(self, game: Game) -> MenuSetting:
        if reason := self.session.handheld_unscaled_reason(game):
            return MenuSetting("scaler", "Scaling", "-", reason, fixed=True)
        chosen = self.session.settings.handheld_scaler
        name, effect = SCALER_CHOICES[chosen]
        return MenuSetting("scaler", "Scaling", name, f"{effect}. All handhelds.")

    def _choose_scaler(self, step: int) -> str | None:
        self._keep_volume(now=True)
        every = list(SCALER_CHOICES)
        at = every.index(self.session.settings.handheld_scaler) + (step or 1)
        chosen = every[at % len(every)]
        self.session.choose_scaler(chosen)
        problem = self.session.keep()
        if problem is None:
            report_settings({"handheld_scaler": chosen})
        return problem

    def _change_menu_setting(self, game: Game, menu: InGameMenu, command: MenuCommand) -> None:
        """Change one of tubeplay's settings, as the player asked in the in-game menu."""
        problem = None
        match command.key:
            case "filter":
                every = list(FILTER_CHOICES)
                at = every.index(self._filter(game)) + (command.step or 1)
                chosen = FilterChoice(game.system, every[at % len(every)])
                problem = self._choose_filter(chosen)
            case "scaler":
                problem = self._choose_scaler(command.step)
            case "rumble":
                problem = self._choose_rumble(command.step)
            case "volume":
                self._change(Change(Setting.VOLUME, command.step))
            case "sound":
                self._change(Change(Setting.SOUND, command.step))
        menu.set_settings(self._menu_settings(game))
        if problem is not None:
            menu.notice, menu.notice_danger = "Could not save the settings", True

    def _keep_volume(self, *, now: bool = False) -> None:
        """Save a volume that the player chose and has left alone since."""
        if self.volume_due is None or not (now or time.monotonic() >= self.volume_due):
            return
        self.volume_due = None
        # A volume that cannot be saved still sounds, until Stop.
        if self.session.keep() is None:
            report_settings({"volume": self.session.settings.volume})

    def play(self, game: Game) -> None:
        """Run a game, and once more each time the player relaunches it."""
        game = self.session.in_emulator(game)
        self._play_once(game)
        while self.relaunch:
            if self._new_code():
                self.again = game.key
                return
            self._play_once(game)

    def _play_once(self, game: Game) -> None:
        self.relaunch = False
        self._keep_volume(now=True)
        self._say("Loading...")
        ready = self._prepare(game)
        if isinstance(ready, str):
            problem: str | None = ready
        else:
            report("starting game", game=game.title)
            # The TV may leave the desktop now, and GNOME would move a window that
            # is still open to the main monitor. Ubuntu's dock also comes back in
            # front of a window that is fullscreen while the mode changes.
            self._close_window()
            try:
                self.session.launch(ready, self.inputs.pads, self._stopping, self._tell_slow)
                self._report_playing(game)
                lost = self._wait_for_game(game)
                problem = self.session.finish(game)
                if lost:
                    problem = "The TV was taken away from the game. Its save was written."
            except Exception as error:
                # Whatever it was, one game must not take the session with it.
                traceback.print_exc()
                problem = f"The game failed.\n\n{error}"
                self.session.abandon()
            self._open_window()
        self.browser.message = None if self.stopping else problem
        if problem is None:
            self.browser.played(game)
        self.inputs.forget()
        self.saver.touch()
        # A game that failed would fail again, and nobody would read why.
        self.relaunch = self.relaunch and problem is None and not self.stopping
        if self.relaunch:
            return
        report("browsing", slow=self.session.slow, problem=problem)

    def _tell_slow(self, _reason: str) -> None:
        """Say on the TV that the game will not run the best way, then go on."""
        if self.stopping:
            return
        report("starting game", slow=self.session.slow)
        self._open_window()
        self.screen.begin(self.session, self._look().background)
        draw_message(self.screen, self._look(), SLOW_MESSAGE)
        self.screen.end()
        until = time.monotonic() + SLOW_SECONDS
        while time.monotonic() < until and not self._stopping():
            self.inputs.wait(0.05)
        self._close_window()

    def _open_window(self) -> None:
        if not self.windowed:
            os.environ["TUBEPLAY_OUTPUT"] = str(self.session.output.position())
            self.screen = Screen(windowed=False)

    def _close_window(self) -> None:
        if not self.windowed:
            self.screen.close()

    def _stopping(self) -> bool:
        self._commands()
        return self.stopping

    def _report_playing(self, game: Game) -> None:
        report(
            "playing",
            game=game.title,
            slow=self.session.slow,
            system=game.system.folder,
            cable=self.session.cable_filter_on(),
        )

    def _wait_for_game(self, game: Game) -> bool:
        """Wait until the game ends, running tubeplay's in-game menu when opened."""
        running = self.session.game
        overlay = self.session.overlay
        lost = False
        in_menu = False
        menu: InGameMenu | None = None
        capture_token: int | None = None
        capture_bytes = b""
        word_at: tuple[int, int] | None = None
        # What the TV says while a recomp starts, instead of its launcher.
        curtain: str | None = None
        while running is not None and running.process.poll() is None:
            sliding = in_menu and menu is not None and not self.saver.dark and menu.slides()
            timeout = 0.02 if (in_menu and self.inputs.held) or sliding else 0.05
            actions, close = self.inputs.wait(timeout)
            woke = bool(actions or self.inputs.touched) and self.saver.touch()
            # A controller that was in use went away: its battery, or its cable.
            lost_pad = self.inputs.lost_pad
            lost = self.session.lost_tv()
            self._keep_volume()
            # A value that Left and Right change, and not a list to run through.
            self.inputs.on_setting = (
                in_menu and menu is not None and menu.screen is ScreenKind.SETTINGS
            )
            if self.session.adjust():
                self._report_playing(game)
            if close and self.windowed:
                self.stopping = True
            if self._stopping() or lost:
                if overlay is not None:
                    overlay.hide()
                running.stop()
                break
            if overlay is None:
                continue
            code = self._new_code()
            if code is not None and code != self.menu_code:
                self.menu_code = code
                menu = self._renew_menu(game, running, menu)
                if in_menu and menu is not None and not self.saver.dark:
                    self._show_menu(overlay, menu)
            if not in_menu:
                said = running.curtain() if isinstance(running, Stage) else None
                if curtain != said:
                    curtain = said
                    if said is None:
                        overlay.hide()
                    else:
                        overlay.show(render_curtain(game.title, said, self._look()))
                if Action.MENU in actions or lost_pad:
                    if menu is None:
                        menu = self._make_menu(game)
                    else:
                        menu.open_main()
                    self._fill_menu(game, running, menu)
                    if lost_pad:
                        # The game must not go on without its player.
                        menu.notice = LOST_PAD
                    running.pause()
                    self._rumble(still=True)
                    curtain = None  # The menu takes its place on the TV.
                    capture_token = overlay.request_capture()
                    capture_bytes = b""
                    self.menu_standing = ()
                    self._show_menu(overlay, menu)
                    in_menu = True
            else:
                assert menu is not None  # noqa: S101
                if lost_pad:
                    menu.notice = LOST_PAD
                    if not self.saver.dark:
                        self._show_menu(overlay, menu)
                if woke:
                    # The first press only brings the menu back.
                    word_at = None
                    self.menu_standing = ()
                    self._show_menu(overlay, menu)
                    continue
                if not actions and self.saver.rest():
                    if word_at != self.saver.place():
                        word_at = self.saver.place()
                        overlay.show(render_saver(word_at))
                    continue
                if capture_token is not None and overlay.capture_ready(capture_token):
                    capture_bytes = overlay.read_capture()
                    capture_token = None
                    menu.set_live_capture(capture_bytes)
                    self._show_menu(overlay, menu)
                if Action.MENU in actions:
                    self._run_again(running, overlay)
                    in_menu = False
                    continue
                for action in actions:
                    command = menu.act(action)
                    if command is None:
                        self._show_menu(overlay, menu)
                        continue
                    in_menu, capture_token, capture_bytes = self._run_menu_command(
                        game,
                        running,
                        overlay,
                        menu,
                        command,
                        capture_token,
                        capture_bytes,
                    )
                    if not in_menu:
                        break
                if (
                    in_menu
                    and menu.slides()
                    and menu.slid(self._menu_stood(menu)) != self.menu_slid
                ):
                    self._show_menu(overlay, menu)
        self._keep_volume(now=True)
        self._rumble()
        if overlay is not None:
            overlay.hide()
        return lost

    def _run_again(
        self, running: RetroArch | Stage, overlay: Overlay, *, reset: bool = False
    ) -> None:
        """Take the in-game menu away and let the game run again, from its start with `reset`.

        The game has the menu's buttons too: Back is its B button. The press that
        closed the menu is not for the game, so the game stays paused until the
        button is let go.
        """
        overlay.hide()
        self.inputs.let_go(LET_GO_SECONDS)
        self._rumble()
        running.resume(reset=reset)

    def _make_menu(self, game: Game) -> InGameMenu:
        core = bool(game.system.core)
        running = self.session.game
        spec = running.launch.spec if not core and isinstance(running, Stage) else None
        return InGameMenu(
            game.title,
            game.system.name,
            self.session.library.states(game.system),
            game.name,
            has_options=bool(game.system.offered),
            thumbnail_aspect=self.session.thumbnail_aspect(game),
            # The wrapper core does it. See retroarch.py.
            fast_forward=core and bool(game.system.offered),
            has_states=core or (spec is not None and spec.quick_save is not None),
            has_reset=core or (spec is not None and bool(spec.reset)),
            palette=self._look(),
        )

    def _fill_menu(self, game: Game, running: RetroArch | Stage, menu: InGameMenu) -> None:
        self._load_menu_options(game, running, menu)
        self._load_menu_discs(game, running, menu)
        self._load_menu_cheats(menu)
        menu.set_settings(self._menu_settings(game))

    def _renew_menu(
        self, game: Game, running: RetroArch | Stage, menu: InGameMenu | None
    ) -> InGameMenu | None:
        """Give the in-game menu its new code. Return the menu, as before if that fails.

        From here on, `self` and the names in this function are those of the new
        code, although this function still is the old one.
        """
        before, undo = type(self), None
        try:
            undo = live.reload_menu()
            self.__class__ = TvApp
            if menu is None:
                return None
            fresh = self._make_menu(game)
            self._fill_menu(game, running, fresh)
            fresh.stand_where(menu)
            fresh.render()
        except Exception:
            traceback.print_exc()
            if undo is not None:
                undo()
            self.__class__ = before
            return menu
        return fresh

    def _load_menu_options(self, game: Game, running: RetroArch | Stage, menu: InGameMenu) -> None:
        if not game.system.offered:
            return
        options = core_options.read_live_options(running.live_options, game.system.offered)
        saved, per_game = core_options.saved_map(game, self.session.core_title)
        menu.set_options(options, saved, per_game=per_game)

    def _load_menu_discs(self, game: Game, running: RetroArch | Stage, menu: InGameMenu) -> None:
        """Tell the menu which discs the game has, as its core counts them."""
        drive = running.disc()
        if drive is None:
            menu.set_discs([], 0)
            return
        current, count = drive
        names = self.session.library.discs(game)
        if len(names) != count:  # Not from a playlist that tubeplay can read.
            names = [f"Disc {number + 1}" for number in range(count)]
        menu.set_discs(names, current)

    def _load_menu_cheats(self, menu: InGameMenu) -> None:
        """Tell the menu the game's cheats, and which of them are on."""
        found, on = self.session.cheats, set(self.session.cheats_on)
        menu.set_cheats(
            [cheat.name for cheat in found],
            {at for at, cheat in enumerate(found) if cheat.code in on},
        )

    def _apply_live_options(
        self, game: Game, running: RetroArch | Stage, overlay: Overlay, menu: InGameMenu
    ) -> None:
        try:
            core_options.save_choices(
                game,
                self.session.core_title,
                menu.options,
                menu.option_values,
                per_game=menu.options_per_game,
            )
            core_options.write_live_choices(running.live_choices, menu.option_values)
            overlay.bump_options()
        except OSError:
            menu.notice = "Could not save options"
            menu.notice_danger = True

    def _change_options(
        self,
        game: Game,
        running: RetroArch | Stage,
        overlay: Overlay,
        menu: InGameMenu,
        command: MenuCommand,
    ) -> None:
        match command.kind:
            case CommandKind.SET_OPTION:
                self._apply_live_options(game, running, overlay, menu)
            case CommandKind.TOGGLE_GAME_OPTIONS:
                try:
                    if menu.options_per_game:
                        core_options.clear_game_choices(game, self.session.core_title)
                        values, per_game = core_options.saved_map(game, self.session.core_title)
                        menu.set_options(menu.options, values, per_game=per_game)
                        core_options.write_live_choices(running.live_choices, menu.option_values)
                        overlay.bump_options()
                        menu.notice = "Using system options"
                    else:
                        menu.options_per_game = True
                        core_options.save_choices(
                            game,
                            self.session.core_title,
                            menu.options,
                            menu.option_values,
                            per_game=True,
                        )
                        menu.notice = "Changes now apply to this game only"
                    menu.notice_danger = False
                except OSError:
                    menu.notice = "Could not update options"
                    menu.notice_danger = True
            case CommandKind.RESET_OPTIONS:
                try:
                    core_options.clear_game_choices(game, self.session.core_title)
                    defaults = {opt.key: opt.default for opt in menu.options}
                    menu.set_options(menu.options, defaults, per_game=False)
                    core_options.save_choices(
                        game,
                        self.session.core_title,
                        menu.options,
                        menu.option_values,
                        per_game=False,
                    )
                    core_options.write_live_choices(running.live_choices, menu.option_values)
                    overlay.bump_options()
                    menu.notice = "Reset to defaults"
                    menu.notice_danger = False
                except OSError:
                    menu.notice = "Could not reset options"
                    menu.notice_danger = True

    def _save_state(self, running: RetroArch | Stage, target: Path, slot: int) -> bool:
        if isinstance(running, Stage):
            # It runs while it saves, for up to three seconds, and must not see the press
            # that chose the slot. What the player presses meanwhile is not for the menu.
            self.inputs.let_go(LET_GO_SECONDS)
            try:
                saved = running.save_state(target)
            except OSError:
                saved = False
            self.inputs.forget()
            return saved
        before = _mtime_ns(target)
        running.save_state(slot)
        return _wait_for_write(target, before, running, 1.0)

    def _run_menu_command(
        self,
        game: Game,
        running: RetroArch | Stage,
        overlay: Overlay,
        menu: InGameMenu,
        command: MenuCommand,
        capture_token: int | None,
        capture_bytes: bytes,
    ) -> tuple[bool, int | None, bytes]:
        states_dir = self.session.library.states(game.system)
        match command.kind:
            case CommandKind.RESUME:
                self._run_again(running, overlay)
                return False, None, b""
            case CommandKind.SAVE_SLOT:
                slot = command.slot
                if capture_token is not None:
                    deadline = time.monotonic() + 0.3
                    while (
                        not overlay.capture_ready(capture_token)
                        and time.monotonic() < deadline
                        and running.process.poll() is None
                    ):
                        time.sleep(0.01)
                    if overlay.capture_ready(capture_token):
                        capture_bytes = overlay.read_capture()
                        capture_token = None
                        menu.set_live_capture(capture_bytes)
                target = states.state_path(states_dir, game.name, slot)
                menu.notice, menu.notice_danger = f"Saving to Slot {slot}...", False
                self._show_menu(overlay, menu)
                saved = self._save_state(running, target, slot)
                if saved and capture_bytes:
                    try:
                        states.write_png(
                            states.screenshot_path(states_dir, game.name, slot),
                            CAPTURE_W,
                            CAPTURE_H,
                            capture_bytes,
                        )
                    except OSError:
                        menu.notice = f"Saved Slot {slot} (no screenshot)"
                        menu.notice_danger = False
                    else:
                        menu.notice = f"Saved to Slot {slot}"
                        menu.notice_danger = False
                elif saved:
                    menu.notice = f"Saved to Slot {slot}"
                    menu.notice_danger = False
                else:
                    menu.notice = f"Could not save Slot {slot}"
                    menu.notice_danger = True
                menu.invalidate_slot(slot)
                self._show_menu(overlay, menu)
                return True, capture_token, capture_bytes
            case CommandKind.LOAD_SLOT:
                if isinstance(running, Stage):
                    source = states.state_path(states_dir, game.name, command.slot)
                    if not source.is_file():
                        menu.notice = f"Could not load Slot {command.slot}"
                        menu.notice_danger = True
                        self._show_menu(overlay, menu)
                        return True, capture_token, capture_bytes
                    self._run_again(running, overlay)
                    with contextlib.suppress(OSError):
                        running.load_state(source)
                else:
                    running.load_state(command.slot)
                    self._run_again(running, overlay)
                return False, None, b""
            case CommandKind.DELETE_SLOT:
                try:
                    states.delete_slot(states_dir, game.name, command.slot)
                except OSError:
                    menu.notice = f"Could not delete Slot {command.slot}"
                    menu.notice_danger = True
                menu.invalidate_slot(command.slot)
                self._show_menu(overlay, menu)
                return True, capture_token, capture_bytes
            case CommandKind.SET_DISC:
                # The tray opens and closes while the game runs, as with a console.
                overlay.want_disc(command.slot)
                self._run_again(running, overlay)
                return False, None, b""
            case CommandKind.SET_CHEATS:
                failed = self.session.switch_cheats(game, menu.cheats_on)
                if failed is None:
                    # The wrapper core reads the codes when the game runs again.
                    overlay.bump_options()
                else:
                    self._load_menu_cheats(menu)
                    menu.notice, menu.notice_danger = failed, True
                self._show_menu(overlay, menu)
                return True, capture_token, capture_bytes
            case (
                CommandKind.SET_OPTION | CommandKind.TOGGLE_GAME_OPTIONS | CommandKind.RESET_OPTIONS
            ):
                self._change_options(game, running, overlay, menu, command)
                self._show_menu(overlay, menu)
                return True, capture_token, capture_bytes
            case CommandKind.CHANGE_SETTING:
                self._change_menu_setting(game, menu, command)
                self._show_menu(overlay, menu)
                return True, capture_token, capture_bytes
            case CommandKind.CONSOLE_RESET:
                self._run_again(running, overlay, reset=True)
                return False, None, b""
            case CommandKind.RELAUNCH | CommandKind.CLOSE:
                self.relaunch = command.kind is CommandKind.RELAUNCH
                overlay.hide()
                running.stop()
                return False, None, b""
        return True, capture_token, capture_bytes

    def close(self) -> None:
        self._keep_volume(now=True)
        self.inputs.close()
        self.screen.close()


class WindowOutput:
    """No TV at all: the TV browser in a window on the PC monitor."""

    def start(self, modes: object, first: object) -> None:
        """Do nothing."""

    def move(self, modes: object, first: object) -> None:
        """Do nothing."""

    def show(self, mode: object) -> None:
        """Do nothing."""

    def lend(self) -> dict[str, str]:
        raise SessionError("this is a window on the PC")

    def lent_to(self, returned: object) -> None:
        """Do nothing."""

    def stop(self) -> None:
        """Do nothing."""

    def position(self) -> int:
        return 0


def load_window_library() -> None:
    """Start this program again with native/display/tvwindow.c loaded into it.

    A library can only be preloaded when a program starts.
    """
    library = str(paths.NATIVE / "tvwindow.so")
    if not Path(library).is_file():
        # Linux goes on without it, and the TV browser opens on the PC monitor.
        raise SessionError("the window library is missing. Run ./install.sh again")
    if os.environ.get("LD_PRELOAD") == library:
        del os.environ["LD_PRELOAD"]  # It is loaded. Programs we start do not need it.
        return
    os.environ["LD_PRELOAD"] = library
    os.execv(sys.executable, sys.orig_argv)  # noqa: S606 - this very command


def run_session(*, windowed: bool = False, follow: bool = False) -> int:
    """Run a session until Exit or Stop. Return the exit status."""
    try:
        if not windowed:
            load_window_library()
    except SessionError as error:
        report("failed", message=str(error))
        return 1
    output: Output | None = WindowOutput() if windowed else None
    session = Session(output)
    app: TvApp | None = None
    interrupted = False

    def stop(_signal: int, _frame: object) -> None:
        nonlocal interrupted
        if app is not None:
            app.stopping = True
        elif not interrupted:
            # Once only, so that nothing interrupts the switching off.
            interrupted = True
            raise KeyboardInterrupt

    for name in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(name, stop)
    report("starting")
    problem = ""
    try:
        session.start()
        app = TvApp(session, Commands(follow=follow), windowed=windowed)
        app.run(os.environ.pop(live.FIRST_GAME, ""))
        app.close()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        traceback.print_exc()
        problem = str(error) or repr(error)
    finally:
        interrupted = True
        try:
            session.stop()  # Does nothing when the start has cleaned up already.
        except Exception as error:
            traceback.print_exc()
            problem = f"The TV output may still be on: {error}"
    if problem:
        report("failed", message=problem)
        return 1
    if app is not None and app.again is not None and not app.stopping:
        live.start_again(app.again)
    report("stopped")
    return 0

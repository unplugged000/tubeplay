"""In-game menu and save/load state screen.

Pure Python state machine and 320x240 RGBA software renderer, designed for
sharp legibility on a 240p CRT TV.
"""

import textwrap
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path
from typing import Protocol

from tubeplay.base.settings import Scheme
from tubeplay.games import states
from tubeplay.games.core_options import LiveOption
from tubeplay.games.states import SLOTS, SlotInfo
from tubeplay.play.overlay import CAPTURE_H, CAPTURE_W, OVERLAY_H, OVERLAY_W
from tubeplay.screens import font, icons, saver
from tubeplay.screens.browser import Action, plain
from tubeplay.screens.palettes import PALETTES, Colour, Palette

# A TV hides the edges of its picture. As in the TV browser (tv.py), the text
# keeps 18 lines away from the top and from the bottom: the title stands on
# the first of these lines, and the last line of text ends on the last. At the
# sides it keeps 20 pixels away, and what lies behind a row reaches 6 further.
HEADER, TITLE_Y = 30, 18
FOOTER, FOOTER_Y = 207, 214
TEXT_X, TEXT_COLUMNS = 20, (OVERLAY_W - 2 * 20) // 8
LIST_X, LIST_W = TEXT_X - 6, OVERLAY_W - 2 * (TEXT_X - 6)
# The rows of a long list, and the two lines under it for the row's long name.
LIST_TOP, LIST_ROW, UNDER_LIST = 35, 18, 185
# Beside the screenshot, a list is this wide.
SIDE_LIST_W = 134
PREVIEW_BOX = (154, 38, 152, 114)  # 4:3 frame.
PREVIEW_INNER = (156, 40, 148, 110)
# The lines under the screenshot.
DETAIL_X, DETAIL_Y, DETAIL_COLUMNS = 154, 160, 18
VISIBLE_OPTIONS = 8
VISIBLE_DISCS = 8
VISIBLE_CHEATS = 8
# The columns of a row, minus one of space between the label on the left and the
# value on the right.
ROW_COLUMNS = TEXT_COLUMNS - 1
MIN_VALUE_COLUMNS = 18
MIN_LABEL_COLUMNS = 6
CHEAT_COLUMNS = 31
# A name that its row cuts off slides through the row while the cursor stands
# on it: the seconds that it stands still at each end, and the seconds for a
# character.
SLIDE_WAIT, SLIDE_STEP = 1.2, 0.2
# The scroll bar of a list that is longer than its room, and the space that its
# rows leave for it at their right end.
SCROLL_WIDTH, SCROLL_ROOM = 3, 5
# The height of the line under the title.
TRIM = 2
# What the first press of the button says when a second one would lose the game's
# progress, or a save state. Anything else, and nothing is lost.
AGAIN = f"{icons.CONFIRM} again: "
RESET_AGAIN = f"{AGAIN}reset the console"
RELAUNCH_AGAIN = f"{AGAIN}relaunch the game"
CLOSE_AGAIN = f"{AGAIN}close the game"
LOAD_AGAIN = f"{AGAIN}load Slot {{}}"
DELETE_AGAIN = f"{icons.SELECT} again: delete Slot {{}}"


class ScreenKind(Enum):
    MAIN = auto()
    SAVE = auto()
    LOAD = auto()
    OPTIONS = auto()
    DISCS = auto()
    CHEATS = auto()
    SETTINGS = auto()


class CommandKind(Enum):
    RESUME = auto()
    SAVE_SLOT = auto()
    LOAD_SLOT = auto()
    DELETE_SLOT = auto()
    SET_OPTION = auto()
    SET_DISC = auto()  # `slot` is the disc, counted from 0.
    SET_CHEATS = auto()  # The menu's `cheats_on` says which.
    TOGGLE_GAME_OPTIONS = auto()
    RESET_OPTIONS = auto()
    CHANGE_SETTING = auto()  # `key` says which, and `step` which way.
    CONSOLE_RESET = auto()  # As the button on the console. The core stays loaded.
    RELAUNCH = auto()  # Close the game and start it again.
    CLOSE = auto()


@dataclass(frozen=True)
class MenuCommand:
    kind: CommandKind
    slot: int = 0
    key: str = ""
    value: str = ""
    step: int = 0  # -1, 1, or 0 for the button that confirms.


@dataclass(frozen=True)
class MenuSetting:
    """One of tubeplay's own settings, which hold for more than this game."""

    key: str
    label: str
    value: str
    info: str = ""
    # It cannot be changed here. `info` says why.
    fixed: bool = False


class Canvas:
    """A 320x240 RGBA8888 drawing surface."""

    def __init__(self, width: int = OVERLAY_W, height: int = OVERLAY_H) -> None:
        self.width = width
        self.height = height
        self.pixels = bytearray(width * height * 4)

    def clear(self, colour: Colour) -> None:
        pixel = bytes((*colour, 255))
        self.pixels[:] = pixel * (self.width * self.height)

    def box(self, x: int, y: int, width: int, height: int, colour: Colour) -> None:
        x0 = max(0, x)
        y0 = max(0, y)
        x1 = min(self.width, x + width)
        y1 = min(self.height, y + height)
        if x0 >= x1 or y0 >= y1:
            return
        row = bytes((*colour, 255)) * (x1 - x0)
        stride = self.width * 4
        span = (x1 - x0) * 4
        for row_y in range(y0, y1):
            start = row_y * stride + x0 * 4
            self.pixels[start : start + span] = row

    def border(self, x: int, y: int, width: int, height: int, colour: Colour) -> None:
        self.box(x, y, width, 1, colour)
        self.box(x, y + height - 1, width, 1, colour)
        self.box(x, y, 1, height, colour)
        self.box(x + width - 1, y, 1, height, colour)

    def text(self, x: int, y: int, label: str, colour: Colour, letter: int = 8) -> None:
        """Write text with a letter every `letter` pixels. Each is 7 pixels wide, or less."""
        cleaned = plain(label)
        stride = self.width * 4
        pixel = bytes((*colour, 255))
        for index, char in enumerate(cleaned):
            gx = x + index * letter
            if gx >= self.width:
                break
            if gx + 8 <= 0:
                continue
            glyph = font.GLYPHS.get(ord(char), font.FALLBACK)
            for row_idx, bits in enumerate(glyph):
                py = y + row_idx
                if not (0 <= py < self.height) or bits == 0:
                    continue
                base = py * stride + gx * 4
                for bit in range(8):
                    if bits & (0x80 >> bit):
                        px = gx + bit
                        if 0 <= px < self.width:
                            pos = base + bit * 4
                            self.pixels[pos : pos + 4] = pixel

    def blit(self, x: int, y: int, width: int, height: int, rgba: bytes) -> None:
        if width <= 0 or height <= 0:
            return
        src_stride = width * 4
        dst_stride = self.width * 4
        x0 = max(0, x)
        y0 = max(0, y)
        x1 = min(self.width, x + width)
        y1 = min(self.height, y + height)
        if x0 >= x1 or y0 >= y1:
            return
        src_x = (x0 - x) * 4
        span = (x1 - x0) * 4
        for dst_y in range(y0, y1):
            src_y = dst_y - y
            src_start = src_y * src_stride + src_x
            dst_start = dst_y * dst_stride + x0 * 4
            self.pixels[dst_start : dst_start + span] = rgba[src_start : src_start + span]


def render_saver(place: tuple[int, int]) -> bytes:
    """Render the screen saver: black, with its word where it stands now."""
    canvas = Canvas()
    canvas.clear((0, 0, 0))
    canvas.text(*place, saver.WORD, saver.COLOUR)
    return bytes(canvas.pixels)


def render_curtain(title: str, text: str, palette: Palette) -> bytes:
    """Render what the TV shows while a recomp starts: its name, and what it does."""
    canvas = Canvas()
    canvas.clear((0, 0, 0))
    said = ["", *textwrap.wrap(text, 34)]
    lines = [(title, palette.bright), *((line, palette.text) for line in said)]
    top = (OVERLAY_H - 12 * len(lines)) // 2
    for number, (line, colour) in enumerate(lines):
        shown = cut(line, 36)
        canvas.text((OVERLAY_W - 8 * len(shown)) // 2, top + 12 * number, shown, colour)
    return bytes(canvas.pixels)


class Boxes(Protocol):
    """What boxes are drawn on: a `Canvas`, or the `Screen` of tv.py."""

    def box(self, x: int, y: int, width: int, height: int, colour: Colour) -> None: ...


def draw_trim(on: Boxes, palette: Palette, bottom: int) -> None:
    """Draw the scheme's line at the lower end of the title bar, which ends at `bottom`."""
    part = OVERLAY_W // len(palette.trim)
    for place, colour in enumerate(palette.trim):
        on.box(place * part, bottom - TRIM, part, TRIM, colour)


def draw_scroll(
    on: Boxes, palette: Palette, area: tuple[int, int, int], top: int, visible: int, total: int
) -> None:
    """Show that a list goes on: a scroll bar, and an arrow at each end that has more.

    `area` is where the bar goes: its left edge, its top and its height. The
    arrows need five lines above and below it. A list that fits has neither.
    """
    more = total - visible
    if more <= 0:
        return
    x, y, height = area
    length = max(8, height * visible // total)
    on.box(x, y, SCROLL_WIDTH, height, palette.panel)
    on.box(x, y + (height - length) * top // more, SCROLL_WIDTH, length, palette.accent)
    for line in range(4):
        wide = 4 * line + 1
        left = (OVERLAY_W - wide) // 2
        if top > 0:
            on.box(left, y - 5 + line, wide, 1, palette.accent)
        if top < more:
            on.box(left, y + height + 4 - line, wide, 1, palette.accent)


def slide(length: int, room: int, stood: float) -> int:
    """Return how far a name has slid: the characters that left its row on the left.

    The name has `length` characters, its row has `room`, and the cursor came
    `stood` seconds ago. The name stands, slides until its end shows, stands
    again, and starts over.
    """
    more = length - room
    if more <= 0 or room <= 0:
        return 0
    at = stood % (2 * SLIDE_WAIT + more * SLIDE_STEP)
    return min(more, max(0, int((at - SLIDE_WAIT) / SLIDE_STEP)))


def cut(label: str, room: int, slid: int = 0) -> str:
    """Return what a row shows of a label that has slid this far. Two dots stand for more."""
    cleaned = plain(label)
    if room <= 0:
        return ""
    if len(cleaned) <= room:
        return cleaned
    part = cleaned[slid : slid + room]
    if slid + room >= len(cleaned) or room <= 2:
        return part
    return part[: room - 2] + ".."


def _pair_rooms(label: str, value: str, *, arrows: bool) -> tuple[str, int, str, int]:
    """Return cleaned label and value with the column budget for each."""
    left, right = plain(label), plain(value)
    val_cap = min(ROW_COLUMNS - MIN_LABEL_COLUMNS, max(MIN_VALUE_COLUMNS, ROW_COLUMNS - len(left)))
    if arrows:
        val_room = max(1, val_cap - 4)
        val_shown_len = min(len(right), val_room) + 4
    else:
        val_room = val_cap
        val_shown_len = min(len(right), val_room)
    label_room = max(MIN_LABEL_COLUMNS, ROW_COLUMNS - val_shown_len)
    return left, label_room, right, val_room


class InGameMenu:
    """State and rendering for tubeplay's in-game menu and save-state browser."""

    def __init__(
        self,
        game_title: str,
        system_name: str,
        states_dir: Path,
        game_name: str,
        *,
        has_options: bool,
        thumbnail_aspect: float | None = 4 / 3,
        fast_forward: bool = False,
        has_states: bool = True,
        has_reset: bool = True,
        palette: Palette = PALETTES[Scheme.TUBEPLAY],
    ) -> None:
        self.palette = palette
        self.game_title = game_title
        self.system_name = system_name
        self.states_dir = states_dir
        self.game_name = game_name
        self.has_options = has_options
        # A recomp has no reset button, and only some can save states.
        self.has_states = has_states
        self.has_reset = has_reset
        # Whether to name the buttons that run the game faster. They are held in
        # the game, where nothing can name them.
        self.fast_forward = fast_forward
        self.thumbnail_aspect = thumbnail_aspect
        self.screen = ScreenKind.MAIN
        self.main_cursor = 0
        self.slot_cursor = 0
        self.last_slot = 0
        self.option_cursor = 0
        self.option_top = 0
        self.options: list[LiveOption] = []
        self.option_values: dict[str, str] = {}
        self.options_per_game = False
        # The names of the game's discs, and which one is in the drive.
        self.discs: list[str] = []
        self.disc = 0
        self.disc_cursor = 0
        self.disc_top = 0
        # The names of the game's cheats, and the places in that list of those that are on.
        self.cheats: list[str] = []
        self.cheats_on: set[int] = set()
        self.cheat_cursor = 0
        self.cheat_top = 0
        # tubeplay's settings, as the TV browser and the PC app have them.
        self.settings: list[MenuSetting] = []
        self.setting_cursor = 0
        self.notice: str | None = None
        self.notice_danger = False
        self.slots: list[SlotInfo] = []
        self._thumbs: dict[int, tuple[int, int, bytes] | None] = {}
        self._live_preview: tuple[int, int, bytes] | None = None
        self._canvas = Canvas()
        self.refresh()

    def stand_where(self, other: InGameMenu) -> None:
        """Show the screen of another menu of this game, with the cursor in its place.

        The other one can come from older code. See live.py.
        """
        self.screen = ScreenKind[other.screen.name]
        self.main_cursor = min(other.main_cursor, len(self.main_items) - 1)
        self.slot_cursor, self.last_slot = other.slot_cursor, other.last_slot
        if self.options:
            self._move_option(min(other.option_cursor, self._option_row_count() - 1))
        self._move_disc(min(other.disc_cursor, max(0, len(self.discs) - 1)))
        self._move_cheat(min(other.cheat_cursor, max(0, len(self.cheats) - 1)))
        self.setting_cursor = min(other.setting_cursor, max(0, len(self.settings) - 1))
        self._live_preview = other._live_preview

    def set_options(
        self,
        options: Sequence[LiveOption],
        values: Mapping[str, str],
        *,
        per_game: bool,
    ) -> None:
        """Update the Core Options list and current values shown in the menu."""
        self.options = list(options)
        self.has_options = bool(self.options)
        self.options_per_game = per_game
        self.option_values = {}
        for opt in self.options:
            valid = {val for val, _ in opt.values}
            chosen = values.get(opt.key, opt.default)
            self.option_values[opt.key] = chosen if chosen in valid else opt.default
        total = self._option_row_count()
        if total:
            self._move_option(min(self.option_cursor, total - 1))
        else:
            self.option_cursor = 0
            self.option_top = 0
            if self.screen is ScreenKind.OPTIONS:
                self.screen = ScreenKind.MAIN
        self._clamp_main()

    def set_discs(self, names: Sequence[str], current: int) -> None:
        """Say which discs the game has. Fewer than two: nothing to change."""
        self.discs = list(names)
        self.disc = current if 0 <= current < len(self.discs) else 0
        if len(self.discs) < 2 and self.screen is ScreenKind.DISCS:
            self.screen = ScreenKind.MAIN
        self._move_disc(min(self.disc_cursor, max(0, len(self.discs) - 1)))
        self._clamp_main()

    def set_cheats(self, names: Sequence[str], on: Collection[int]) -> None:
        """Say which cheats the game has, and which of them are on."""
        self.cheats = list(names)
        self.cheats_on = {at for at in on if 0 <= at < len(self.cheats)}
        if not self.cheats and self.screen is ScreenKind.CHEATS:
            self.screen = ScreenKind.MAIN
        self._move_cheat(min(self.cheat_cursor, max(0, len(self.cheats) - 1)))
        self._clamp_main()

    def set_settings(self, settings: Sequence[MenuSetting]) -> None:
        """Say which of tubeplay's settings can be changed here, and what they stand at."""
        self.settings = list(settings)
        self.setting_cursor = min(self.setting_cursor, max(0, len(self.settings) - 1))
        if not self.settings and self.screen is ScreenKind.SETTINGS:
            self.screen = ScreenKind.MAIN
        self._clamp_main()

    def _clamp_main(self) -> None:
        self.main_cursor = min(self.main_cursor, len(self.main_items) - 1)

    def _move_cheat(self, cursor: int) -> None:
        self.cheat_cursor = cursor
        self.cheat_top = min(self.cheat_top, cursor)
        self.cheat_top = max(self.cheat_top, cursor - VISIBLE_CHEATS + 1)
        self.cheat_top = max(0, min(self.cheat_top, len(self.cheats) - VISIBLE_CHEATS))

    def _move_disc(self, cursor: int) -> None:
        self.disc_cursor = cursor
        self.disc_top = min(self.disc_top, cursor)
        self.disc_top = max(self.disc_top, cursor - VISIBLE_DISCS + 1)
        self.disc_top = max(0, min(self.disc_top, len(self.discs) - VISIBLE_DISCS))

    def _option_row_count(self) -> int:
        return len(self.options) + 2 if self.options else 0

    def _move_option(self, cursor: int) -> None:
        total = self._option_row_count()
        self.option_cursor = cursor
        self.option_top = min(self.option_top, cursor)
        self.option_top = max(self.option_top, cursor - VISIBLE_OPTIONS + 1)
        self.option_top = max(0, min(self.option_top, total - VISIBLE_OPTIONS))

    @property
    def main_items(self) -> list[tuple[str, str]]:
        items = [("Resume", "")]
        if self.has_states:
            items += [("Save State", ""), ("Load State", "")]
        if len(self.discs) > 1:
            items.append(("Change Disc", f"{self.disc + 1}/{len(self.discs)}"))
        if self.cheats:
            items.append(("Cheats", f"{len(self.cheats_on)} on" if self.cheats_on else ""))
        if self.has_options:
            items.append(("Core Options", ""))
        if self.settings:
            items.append(("Settings", ""))
        if self.has_reset:
            items.append(("Console Reset", ""))
        items += [("Relaunch", ""), ("Close Game", "")]
        return items

    @property
    def confirm_delete(self) -> int | None:
        """Slot armed for deletion, derived from the visible confirmation notice."""
        if self.screen in (ScreenKind.SAVE, ScreenKind.LOAD) and self.notice == DELETE_AGAIN.format(
            self.slot_cursor
        ):
            return self.slot_cursor
        return None

    def open_main(self) -> None:
        """Reset to the top-level in-game menu and refresh slots from disk."""
        self.screen = ScreenKind.MAIN
        self.main_cursor = 0
        self.notice = None
        self.notice_danger = False
        self.refresh()

    def set_live_capture(self, rgba: bytes) -> None:
        """Store the 160x120 live paused game frame for the main menu preview."""
        if len(rgba) != CAPTURE_W * CAPTURE_H * 4:
            self._live_preview = None
            return
        _, _, max_w, max_h = PREVIEW_INNER
        dst_w, dst_h = states.fit_size(CAPTURE_W, CAPTURE_H, max_w, max_h, self.thumbnail_aspect)
        self._live_preview = states.scale_rgba(CAPTURE_W, CAPTURE_H, rgba, dst_w, dst_h)

    def refresh(self) -> None:
        """Reload slot metadata from disk and invalidate cached thumbnails."""
        self.slots = states.list_slots(self.states_dir, self.game_name)
        self._thumbs.clear()

    def invalidate_slot(self, slot: int) -> None:
        """Reload slots after one slot was saved or deleted."""
        self.slots = states.list_slots(self.states_dir, self.game_name)
        self._thumbs.pop(slot, None)

    def _thumbnail_for(self, slot: int) -> tuple[int, int, bytes] | None:
        if slot not in self._thumbs:
            info = self.slots[slot]
            _, _, max_w, max_h = PREVIEW_INNER
            self._thumbs[slot] = (
                states.load_thumbnail(info.screenshot, max_w, max_h, aspect=self.thumbnail_aspect)
                if info.has_screenshot
                else None
            )
        return self._thumbs[slot]

    def _most_recent_slot(self) -> int:
        occupied = [item for item in self.slots if item.exists and item.modified is not None]
        if not occupied:
            return self.last_slot
        newest = max(occupied, key=lambda item: item.modified or 0.0)
        return newest.slot

    def _sure(self, question: str, asked: str | None) -> bool:
        """Return whether the player read this question and pressed again. If not, ask it.

        `asked` is what the last line said when the button was pressed.
        """
        if asked == question:
            return True
        self.notice, self.notice_danger = question, True
        return False

    def act(self, action: Action) -> MenuCommand | None:
        """Handle one controller/keyboard action. Return a command if one should run."""
        if self.screen is ScreenKind.MAIN:
            return self._act_main(action)
        if self.screen is ScreenKind.OPTIONS:
            return self._act_options(action)
        if self.screen is ScreenKind.DISCS:
            return self._act_discs(action)
        if self.screen is ScreenKind.CHEATS:
            return self._act_cheats(action)
        if self.screen is ScreenKind.SETTINGS:
            return self._act_settings(action)
        return self._act_slots(action)

    def _act_main(self, action: Action) -> MenuCommand | None:
        items = self.main_items
        count = len(items)
        asked, self.notice, self.notice_danger = self.notice, None, False
        match action:
            case Action.UP:
                self.main_cursor = (self.main_cursor - 1) % count
            case Action.DOWN:
                self.main_cursor = (self.main_cursor + 1) % count
            case Action.BACK:
                return MenuCommand(CommandKind.RESUME)
            case Action.CONFIRM:
                label = items[self.main_cursor][0]
                if label == "Resume":
                    return MenuCommand(CommandKind.RESUME)
                if label == "Save State":
                    self.refresh()
                    self.screen = ScreenKind.SAVE
                    self.slot_cursor = self.last_slot
                    self.notice = None
                elif label == "Load State":
                    self.refresh()
                    self.screen = ScreenKind.LOAD
                    self.slot_cursor = self._most_recent_slot()
                    self.notice = None
                elif label == "Change Disc":
                    self.screen = ScreenKind.DISCS
                    self.disc_top = 0
                    self._move_disc(self.disc)
                    self.notice = None
                    self.notice_danger = False
                elif label == "Cheats":
                    # The cursor stays where it was: the list can be long.
                    self.screen = ScreenKind.CHEATS
                    self.notice = None
                    self.notice_danger = False
                elif label == "Core Options":
                    self.screen = ScreenKind.OPTIONS
                    self.option_cursor = 0
                    self.option_top = 0
                    self.notice = None
                    self.notice_danger = False
                elif label == "Settings":
                    self.screen = ScreenKind.SETTINGS
                    self.setting_cursor = 0
                    self.notice = None
                    self.notice_danger = False
                elif label == "Console Reset":
                    if self._sure(RESET_AGAIN, asked):
                        return MenuCommand(CommandKind.CONSOLE_RESET)
                elif label == "Relaunch":
                    if self._sure(RELAUNCH_AGAIN, asked):
                        return MenuCommand(CommandKind.RELAUNCH)
                elif label == "Close Game" and self._sure(CLOSE_AGAIN, asked):
                    return MenuCommand(CommandKind.CLOSE)
        return None

    def _act_discs(self, action: Action) -> MenuCommand | None:
        count = len(self.discs)
        self.notice = None
        self.notice_danger = False
        match action:
            case Action.UP:
                self._move_disc((self.disc_cursor - 1) % count)
            case Action.DOWN:
                self._move_disc((self.disc_cursor + 1) % count)
            case Action.BACK:
                self.screen = ScreenKind.MAIN
            case Action.CONFIRM:
                if self.disc_cursor == self.disc:
                    self.notice = f"Disc {self.disc + 1} is in the drive"
                    return None
                return MenuCommand(CommandKind.SET_DISC, self.disc_cursor)
        return None

    def _act_cheats(self, action: Action) -> MenuCommand | None:
        count = len(self.cheats)
        self.notice = None
        self.notice_danger = False
        match action:
            case Action.UP:
                self._move_cheat((self.cheat_cursor - 1) % count)
            case Action.DOWN:
                self._move_cheat((self.cheat_cursor + 1) % count)
            case Action.PAGE_UP | Action.LETTER_UP:
                self._move_cheat(max(0, self.cheat_cursor - VISIBLE_CHEATS))
            case Action.PAGE_DOWN | Action.LETTER_DOWN:
                self._move_cheat(min(count - 1, self.cheat_cursor + VISIBLE_CHEATS))
            case Action.BACK:
                self.screen = ScreenKind.MAIN
            case Action.CONFIRM:
                self.cheats_on ^= {self.cheat_cursor}
                return MenuCommand(CommandKind.SET_CHEATS)
            case Action.REMOVE:
                if not self.cheats_on:
                    self.notice = "No cheat is on"
                    return None
                self.cheats_on = set()
                self.notice = "All cheats are off"
                return MenuCommand(CommandKind.SET_CHEATS)
        return None

    def _act_slots(self, action: Action) -> MenuCommand | None:
        asked, self.notice, self.notice_danger = self.notice, None, False
        match action:
            case Action.UP:
                self.slot_cursor = (self.slot_cursor - 1) % SLOTS
            case Action.DOWN:
                self.slot_cursor = (self.slot_cursor + 1) % SLOTS
            case Action.PAGE_UP | Action.LETTER_UP:
                self.slot_cursor = max(0, self.slot_cursor - 5)
            case Action.PAGE_DOWN | Action.LETTER_DOWN:
                self.slot_cursor = min(SLOTS - 1, self.slot_cursor + 5)
            case Action.BACK:
                self.screen = ScreenKind.MAIN
            case Action.CONFIRM:
                if self.screen is ScreenKind.SAVE:
                    self.last_slot = self.slot_cursor
                    return MenuCommand(CommandKind.SAVE_SLOT, self.slot_cursor)
                if not self.slots[self.slot_cursor].exists:
                    self.notice = f"Slot {self.slot_cursor} is empty"
                    return None
                if not self._sure(LOAD_AGAIN.format(self.slot_cursor), asked):
                    return None
                self.last_slot = self.slot_cursor
                return MenuCommand(CommandKind.LOAD_SLOT, self.slot_cursor)
            case Action.REMOVE:
                slot = self.slot_cursor
                if not self.slots[slot].exists:
                    self.notice = f"Slot {slot} is already empty"
                    return None
                if not self._sure(DELETE_AGAIN.format(slot), asked):
                    return None
                self.notice = f"Deleted Slot {slot}"
                return MenuCommand(CommandKind.DELETE_SLOT, slot)
        return None

    def _act_options(self, action: Action) -> MenuCommand | None:
        total = self._option_row_count()
        if not total:
            if action is Action.BACK:
                self.screen = ScreenKind.MAIN
            return None
        self.notice = None
        self.notice_danger = False
        match action:
            case Action.UP:
                self._move_option((self.option_cursor - 1) % total)
            case Action.DOWN:
                self._move_option((self.option_cursor + 1) % total)
            case Action.BACK:
                self.screen = ScreenKind.MAIN
            case Action.PAGE_UP | Action.LETTER_UP:
                return self._step_option(-1)
            case Action.PAGE_DOWN | Action.LETTER_DOWN:
                return self._step_option(1)
            case Action.CONFIRM:
                if self.option_cursor < len(self.options):
                    return self._step_option(1)
                if self.option_cursor == len(self.options):
                    return MenuCommand(CommandKind.TOGGLE_GAME_OPTIONS)
                return MenuCommand(CommandKind.RESET_OPTIONS)
        return None

    def _act_settings(self, action: Action) -> MenuCommand | None:
        count = len(self.settings)
        self.notice = None
        self.notice_danger = False
        steps = {Action.PAGE_UP: -1, Action.PAGE_DOWN: 1, Action.CONFIRM: 0}
        setting = self.settings[self.setting_cursor]
        match action:
            case Action.UP:
                self.setting_cursor = (self.setting_cursor - 1) % count
            case Action.DOWN:
                self.setting_cursor = (self.setting_cursor + 1) % count
            case Action.BACK:
                self.screen = ScreenKind.MAIN
            case _ if action in steps and not setting.fixed:
                return MenuCommand(CommandKind.CHANGE_SETTING, key=setting.key, step=steps[action])
        return None

    def _step_option(self, delta: int) -> MenuCommand | None:
        if self.option_cursor >= len(self.options):
            return None
        opt = self.options[self.option_cursor]
        if len(opt.values) < 2:
            return None
        keys = [val for val, _ in opt.values]
        current = self.option_values.get(opt.key, opt.default)
        index = keys.index(current) if current in keys else 0
        chosen = keys[(index + delta) % len(keys)]
        self.option_values[opt.key] = chosen
        return MenuCommand(CommandKind.SET_OPTION, key=opt.key, value=chosen)

    def _hovered_fields(self) -> tuple[tuple[str, int], ...]:
        """Return each (plain text, column room) pair on the highlighted row."""
        if self.screen is ScreenKind.OPTIONS and self.option_cursor < len(self.options):
            opt = self.options[self.option_cursor]
            current = self.option_values.get(opt.key, opt.default)
            val_label = dict(opt.values).get(current, current)
            left, label_room, right, val_room = _pair_rooms(opt.label, val_label, arrows=True)
            return ((left, label_room), (right, val_room))
        if self.screen is ScreenKind.CHEATS and self.cheats:
            return ((plain(self.cheats[self.cheat_cursor]), CHEAT_COLUMNS),)
        if self.screen is ScreenKind.SETTINGS and self.settings:
            setting = self.settings[self.setting_cursor]
            left, label_room, right, val_room = _pair_rooms(
                setting.label, setting.value, arrows=not setting.fixed
            )
            return ((left, label_room), (right, val_room))
        return ()

    def standing(self) -> tuple[object, ...]:
        """Return a key for what the cursor stands on now. Changes reset sliding."""
        if self.screen is ScreenKind.OPTIONS:
            cursor = self.option_cursor
        elif self.screen is ScreenKind.CHEATS:
            cursor = self.cheat_cursor
        elif self.screen is ScreenKind.SETTINGS:
            cursor = self.setting_cursor
        elif self.screen is ScreenKind.DISCS:
            cursor = self.disc_cursor
        elif self.screen in (ScreenKind.SAVE, ScreenKind.LOAD):
            cursor = self.slot_cursor
        else:
            cursor = self.main_cursor
        return (self.screen, cursor, self._hovered_fields())

    def slides(self) -> bool:
        """Return whether the highlighted row has text wider than its room."""
        return any(len(text) > room for text, room in self._hovered_fields())

    def slid(self, stood: float) -> tuple[int, ...]:
        """Return how far each text on the highlighted row has slid."""
        return tuple(slide(len(text), room, stood) for text, room in self._hovered_fields())

    def render(self, stood: float = 0.0) -> bytes:
        """Render the current screen to a 320x240 RGBA8888 buffer.

        The cursor came to its row `stood` seconds ago.
        """
        canvas = self._canvas
        canvas.clear(self.palette.background)
        if self.screen is ScreenKind.MAIN:
            self._draw_main(canvas)
        elif self.screen is ScreenKind.OPTIONS:
            self._draw_options(canvas, stood)
        elif self.screen is ScreenKind.DISCS:
            self._draw_discs(canvas)
        elif self.screen is ScreenKind.CHEATS:
            self._draw_cheats(canvas, stood)
        elif self.screen is ScreenKind.SETTINGS:
            self._draw_settings(canvas, stood)
        else:
            self._draw_slots(canvas)
        return bytes(canvas.pixels)

    def _draw_header(self, canvas: Canvas, title: str, right: str) -> None:
        canvas.box(0, 0, OVERLAY_W, HEADER, self.palette.panel)
        draw_trim(canvas, self.palette, HEADER)
        clipped = cut(right, 16) if right else ""
        left_limit = TEXT_COLUMNS - len(clipped) - (1 if clipped else 0)
        canvas.text(TEXT_X, TITLE_Y, cut(title, left_limit), self.palette.accent)
        if clipped:
            at = OVERLAY_W - TEXT_X - len(clipped) * 8
            canvas.text(at, TITLE_Y, clipped, self.palette.dim)

    def _row_colour(self, row: int, *, chosen: bool) -> Colour:
        """Return what stands behind a row of a list. Every second one is a little lighter."""
        if chosen:
            return self.palette.bar
        return self.palette.background if row % 2 else self.palette.stripe

    def _draw_scroll(self, canvas: Canvas, top: int, visible: int, total: int) -> int:
        """Draw the scroll bar of a list, if it needs one. Return how wide its rows are."""
        area = (LIST_X + LIST_W - SCROLL_WIDTH, LIST_TOP, visible * LIST_ROW - 1)
        draw_scroll(canvas, self.palette, area, top, visible, total)
        return LIST_W - (SCROLL_ROOM if total > visible else 0)

    def _draw_footer(self, canvas: Canvas, tips: str) -> None:
        """Draw the last line: what just happened, or else what the buttons do."""
        canvas.box(0, FOOTER, OVERLAY_W, OVERLAY_H - FOOTER, self.palette.panel)
        colour = self.palette.dim
        if self.notice:
            colour = self.palette.danger if self.notice_danger else self.palette.accent
        line = icons.clip(self.notice or tips, 8 * TEXT_COLUMNS)
        icons.draw(canvas, TEXT_X, FOOTER_Y, line, colour, self.palette)

    def _draw_info(self, canvas: Canvas, y: int, lines: Sequence[str]) -> None:
        """Write lines under a list, about the row that the cursor stands on."""
        for number, line in enumerate(lines):
            canvas.text(TEXT_X, y + number * 10, line, self.palette.dim)

    def _draw_preview(
        self,
        canvas: Canvas,
        image: tuple[int, int, bytes] | None,
        placeholder: str,
        *,
        active: bool,
    ) -> None:
        bx, by, bw, bh = PREVIEW_BOX
        ix, iy, iw, ih = PREVIEW_INNER
        canvas.box(bx, by, bw, bh, self.palette.frame)
        canvas.border(bx, by, bw, bh, self.palette.bright if active else self.palette.dim)
        if image is not None:
            tw, th, rgba = image
            canvas.blit(ix + (iw - tw) // 2, iy + (ih - th) // 2, tw, th, rgba)
        else:
            text_x = ix + max(0, (iw - len(placeholder) * 8) // 2)
            canvas.text(text_x, iy + (ih - 8) // 2, placeholder, self.palette.dim)

    def _draw_main(self, canvas: Canvas) -> None:
        self._draw_header(canvas, self.game_title, "")
        items = self.main_items
        list_x, list_w = LIST_X, SIDE_LIST_W
        top_y = 42
        # All ten entries only fit above the footer when they stand closer.
        row_h = min(20, (FOOTER - 12 - top_y) // (len(items) - 1))
        for index, (label, badge) in enumerate(items):
            y = top_y + index * row_h
            chosen = index == self.main_cursor
            if chosen:
                canvas.box(list_x, y - 4, list_w, 16, self.palette.bar)
            canvas.text(list_x + 6, y, label, self.palette.bright if chosen else self.palette.text)
            if badge:
                bx = list_x + list_w - 6 - len(badge) * 8
                canvas.text(bx, y, badge, self.palette.accent if chosen else self.palette.dim)
        self._draw_preview(
            canvas, self._live_preview, "Paused", active=self._live_preview is not None
        )
        if self.fast_forward:
            faster = f"{icons.SELECT}+{icons.R2} Faster"
            icons.draw(canvas, DETAIL_X, DETAIL_Y, faster, self.palette.dim, self.palette)
        self._draw_footer(canvas, f"{icons.CONFIRM} Open   {icons.BACK} Resume")

    def _draw_slots(self, canvas: Canvas) -> None:
        heading = "Save State" if self.screen is ScreenKind.SAVE else "Load State"
        self._draw_header(canvas, heading, self.game_title)
        list_x, list_w = LIST_X, SIDE_LIST_W
        top_y, row_h = 36, 16
        for info in self.slots:
            y = top_y + info.slot * row_h
            chosen = info.slot == self.slot_cursor
            bg = self._row_colour(info.slot, chosen=chosen)
            canvas.box(list_x, y, list_w, row_h - 1, bg)
            empty = self.palette.bright if chosen else self.palette.dim
            dot_colour = self.palette.used if info.exists else empty
            if info.exists:
                canvas.box(list_x + 4, y + 6, 4, 4, dot_colour)
            else:
                canvas.border(list_x + 4, y + 6, 4, 4, dot_colour)
            stamp = states.format_short_time(info.modified)
            row_text = f"{info.slot} {stamp}"
            colour = (
                self.palette.bright
                if chosen
                else (self.palette.text if info.exists else self.palette.dim)
            )
            canvas.text(list_x + 12, y + 4, cut(row_text, 15), colour)

        selected = self.slots[self.slot_cursor]
        thumb = self._thumbnail_for(self.slot_cursor) if selected.exists else None
        placeholder = "No screenshot" if selected.exists else ""
        self._draw_preview(canvas, thumb, placeholder, active=selected.exists)

        if selected.exists:
            when = states.format_full_time(selected.modified)
            canvas.text(DETAIL_X, DETAIL_Y, cut(when, DETAIL_COLUMNS), self.palette.text)
            if self.confirm_delete == selected.slot:
                canvas.text(DETAIL_X, DETAIL_Y + 14, "Deletes slot", self.palette.danger)
            elif self.screen is ScreenKind.SAVE:
                canvas.text(DETAIL_X, DETAIL_Y + 14, "Overwrites slot", self.palette.accent)

        verb = "Save" if self.screen is ScreenKind.SAVE else "Load"
        tips = f"{icons.CONFIRM} {verb}   {icons.SELECT} Delete   {icons.BACK} Back"
        self._draw_footer(canvas, tips)

    def _draw_pair(
        self,
        canvas: Canvas,
        y: int,
        label: str,
        value: str,
        *,
        chosen: bool,
        editable: bool,
        stood: float,
    ) -> None:
        """Draw a label/value row of a list, sliding when hovered."""
        list_x, list_w = LIST_X, LIST_W
        arrows = chosen and editable
        left, label_room, right, val_room = _pair_rooms(label, value, arrows=arrows)
        label_slid = slide(len(left), label_room, stood) if chosen else 0
        val_slid = slide(len(right), val_room, stood) if chosen else 0
        shown_label = cut(left, label_room, label_slid)
        shown_val = cut(right, val_room, val_slid)
        val_text = f"< {shown_val} >" if arrows else shown_val
        canvas.text(
            list_x + 6, y + 5, shown_label, self.palette.bright if chosen else self.palette.text
        )
        at = list_x + list_w - 6 - len(val_text) * 8
        rest = self.palette.bright if chosen else self.palette.dim
        canvas.text(at, y + 5, val_text, self.palette.accent if arrows else rest)

    def _draw_settings(self, canvas: Canvas, stood: float = 0.0) -> None:
        self._draw_header(canvas, "Settings", "")
        list_x, list_w = LIST_X, LIST_W
        y = LIST_TOP
        for row, setting in enumerate(self.settings):
            chosen = row == self.setting_cursor
            bg = self._row_colour(row, chosen=chosen)
            canvas.box(list_x, y, list_w, LIST_ROW - 1, bg)
            self._draw_pair(
                canvas,
                y,
                setting.label,
                setting.value,
                chosen=chosen,
                editable=not setting.fixed,
                stood=stood,
            )
            y += LIST_ROW
        info = self.settings[self.setting_cursor].info
        self._draw_info(canvas, y + 10, textwrap.wrap(plain(info), TEXT_COLUMNS)[:5])
        self._draw_footer(canvas, f"{icons.BACK} Back")

    def _draw_discs(self, canvas: Canvas) -> None:
        self._draw_header(canvas, "Change Disc", self.game_title)
        list_x, list_w = LIST_X, LIST_W
        top_y, row_h = LIST_TOP, LIST_ROW
        row_w = self._draw_scroll(canvas, self.disc_top, VISIBLE_DISCS, len(self.discs))
        end = min(len(self.discs), self.disc_top + VISIBLE_DISCS)
        for line, disc in enumerate(range(self.disc_top, end)):
            y = top_y + line * row_h
            chosen = disc == self.disc_cursor
            bg = self._row_colour(disc, chosen=chosen)
            canvas.box(list_x, y, row_w, row_h - 1, bg)
            canvas.text(
                list_x + 6,
                y + 5,
                f"Disc {disc + 1}",
                self.palette.bright if chosen else self.palette.text,
            )
            if disc == self.disc:
                where = "In the drive"
                at = list_x + list_w - 6 - len(where) * 8
                canvas.text(at, y + 5, where, self.palette.accent if chosen else self.palette.dim)
        # A disc's name is often too long for its row, and differs only at its end.
        name = self.discs[self.disc_cursor]
        self._draw_info(canvas, UNDER_LIST, textwrap.wrap(plain(name), TEXT_COLUMNS)[-2:])
        self._draw_footer(canvas, f"{icons.CONFIRM} Put it in   {icons.BACK} Back")

    def _draw_cheats(self, canvas: Canvas, stood: float = 0.0) -> None:
        self._draw_header(canvas, "Cheats", f"{self.cheat_cursor + 1}/{len(self.cheats)}")
        list_x, list_w = LIST_X, LIST_W
        top_y, row_h = LIST_TOP, LIST_ROW
        row_w = self._draw_scroll(canvas, self.cheat_top, VISIBLE_CHEATS, len(self.cheats))
        end = min(len(self.cheats), self.cheat_top + VISIBLE_CHEATS)
        for line, cheat in enumerate(range(self.cheat_top, end)):
            y = top_y + line * row_h
            chosen = cheat == self.cheat_cursor
            bg = self._row_colour(cheat, chosen=chosen)
            canvas.box(list_x, y, row_w, row_h - 1, bg)
            label = plain(self.cheats[cheat])
            offset = slide(len(label), CHEAT_COLUMNS, stood) if chosen else 0
            name = cut(label, CHEAT_COLUMNS, offset)
            canvas.text(
                list_x + 6, y + 5, name, self.palette.bright if chosen else self.palette.text
            )
            on = cheat in self.cheats_on
            state = "On" if on else "Off"
            at = list_x + list_w - 6 - len(state) * 8
            off = self.palette.bright if chosen else self.palette.dim
            canvas.text(at, y + 5, state, self.palette.accent if on else off)
        # A cheat's name is often too long for its row.
        name = self.cheats[self.cheat_cursor]
        self._draw_info(canvas, UNDER_LIST, textwrap.wrap(plain(name), TEXT_COLUMNS)[:2])
        tips = f"{icons.CONFIRM} On/Off  {icons.SELECT} All off  {icons.BACK} Back"
        self._draw_footer(canvas, tips)

    def _draw_options(self, canvas: Canvas, stood: float = 0.0) -> None:
        scope = "This game" if self.options_per_game else self.system_name
        self._draw_header(canvas, "Core Options", scope)
        total = self._option_row_count()
        list_x = LIST_X
        top_y, row_h = LIST_TOP, LIST_ROW
        row_w = self._draw_scroll(canvas, self.option_top, VISIBLE_OPTIONS, total)
        end = min(total, self.option_top + VISIBLE_OPTIONS)
        for line, row in enumerate(range(self.option_top, end)):
            y = top_y + line * row_h
            chosen = row == self.option_cursor
            bg = self._row_colour(row, chosen=chosen)
            canvas.box(list_x, y, row_w, row_h - 1, bg)
            if row < len(self.options):
                opt = self.options[row]
                current = self.option_values.get(opt.key, opt.default)
                val_label = dict(opt.values).get(current, current)
                self._draw_pair(
                    canvas, y, opt.label, val_label, chosen=chosen, editable=True, stood=stood
                )
            elif row == len(self.options):
                action_label = (
                    "Use System Options" if self.options_per_game else "Change for This Game"
                )
                canvas.text(
                    list_x + 6,
                    y + 5,
                    action_label,
                    self.palette.bright if chosen else self.palette.accent,
                )
            else:
                canvas.text(
                    list_x + 6,
                    y + 5,
                    "Reset to Defaults",
                    self.palette.bright if chosen else self.palette.text,
                )

        # Info box for the highlighted row.
        info = ""
        if self.option_cursor < len(self.options):
            info = self.options[self.option_cursor].info
        elif self.option_cursor == len(self.options):
            info = (
                "Drops this game's own choices."
                if self.options_per_game
                else "Keep separate choices for this game only."
            )
        else:
            info = "Also resets the system's choices."
        self._draw_info(canvas, UNDER_LIST, textwrap.wrap(plain(info), TEXT_COLUMNS)[:2])
        self._draw_footer(canvas, f"{icons.BACK} Back")

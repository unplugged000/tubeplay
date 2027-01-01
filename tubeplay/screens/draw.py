"""Pictures for the TV, as a list of boxes and texts on 320x240 points.

A `Scene` is made anew each time and compared with the last one, so nobody has to say what
has changed. window.py shows it in the TV browser's window, and `pixels` makes the
in-game menu's picture of it.
"""

import re
import textwrap
import unicodedata
from functools import cache
from typing import TYPE_CHECKING, Any

from tubeplay.screens import font, icons
from tubeplay.screens.palettes import PALETTES, Colour, Palette

if TYPE_CHECKING:
    from tubeplay.screens.pages import Level, Page, Pages, Row

# A picture: its width, its height, and RGBA pixels.
type Image = tuple[int, int, bytes]

WIDTH, HEIGHT = 320, 240
BLACK = (0, 0, 0)
# A TV hides the edges of its picture. The text keeps 18 lines away from the top
# and from the bottom, which is 7.5% of the height: the title stands on the
# first of these lines, and the last line of text ends on the last. At the sides it
# keeps 20 points away, and what lies behind a row reaches 6 further.
MARGIN, HEADER, TITLE_Y, LAST_Y = 20, 30, 18, 214
LEFT, WIDE, TEXT_WIDTH = MARGIN - 6, WIDTH - 2 * MARGIN + 12, WIDTH - 2 * MARGIN
COLUMNS = TEXT_WIDTH // 8
# Letters for what matters less, and for lines that have to hold much. A TV line has 2560
# dots, so they are as sharp as the others.
NARROW = 6
# The height of the line under the title, and the width of a scroll bar with its space.
TRIM, SCROLL_WIDTH, SCROLL_ROOM = 2, 3, 5
# A name that its row cuts off slides through the row while the cursor stands
# on it: the seconds that it stands still at each end, and the seconds for a
# character.
SLIDE_WAIT, SLIDE_STEP = 1.2, 0.2


@cache
def plain(text: str) -> str:
    """Return text in the characters the TV font has."""
    spaced = text.replace("\u2019", "'").replace("\u2013", "-").replace("\u2014", "-")
    simple = (c for c in unicodedata.normalize("NFKD", spaced) if not unicodedata.combining(c))
    return "".join(c if " " <= c <= "~" else "?" for c in simple)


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


def cut(text: str, room: int, slid: int = 0) -> str:
    """Return what a row shows of a text that has slid this far. Two dots stand for more."""
    text = plain(text)
    if len(text) <= room:
        return text
    part = text[slid : slid + room]
    return part if slid + room >= len(text) or room <= 2 else part[: room - 2] + ".."


class Scene:
    """Boxes, texts and pictures, in the order in which they cover each other."""

    def __init__(self, colour: Colour = BLACK) -> None:
        self.parts: list[tuple[Any, ...]] = [("fill", colour)]
        self.slides = False  # A name in it moves, so it will look different soon.
        # Where boxes go instead: thousandths of the width to the right, lines down,
        # and narrower around the middle by this share. See tuner.py.
        self.preview: tuple[float, float, float] | None = None

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Scene) and self.parts == other.parts

    __hash__ = None  # type: ignore[assignment]

    def box(self, x: float, y: float, width: float, height: float, colour: Colour) -> None:
        self.parts.append(("box", x, y, width, height, colour, self.preview))

    def border(self, x: int, y: int, width: int, height: int, colour: Colour) -> None:
        self.box(x, y, width, 1, colour)
        self.box(x, y + height - 1, width, 1, colour)
        self.box(x, y, 1, height, colour)
        self.box(x + width - 1, y, 1, height, colour)

    def text(self, x: float, y: float, text: str, colour: Colour, letter: int = 8) -> None:
        if text:
            self.parts.append(("text", x, y, plain(text), colour, letter))

    def image(self, x: int, y: int, image: Image) -> None:
        self.parts.append(("image", x, y, image))

    def line(
        self, x: int, y: int, text: str, colour: Colour, look: Palette, letter: int = 8
    ) -> None:
        """Write a text with the pictures of its buttons. See icons.py."""
        words = ""
        for char in text:
            if char not in icons.KEYS and char not in icons.DIAMOND and char != icons.SIDES:
                words += char
                continue
            self.text(x, y, words, colour, letter)
            x, words = x + icons.width(words, letter), ""
            if char in icons.KEYS:
                wide = icons.width(char, letter) - 1
                self.box(x + 1, y - 1, wide - 2, icons.SIZE, look.dim)
                self.box(x, y, wide, icons.SIZE - 2, look.dim)
                self.text(x + 2, y, icons.KEYS[char], look.background, letter)
            else:
                self._round(x, y - 1, char, look)
            x += icons.width(char, letter)
        self.text(x, y, words, colour, letter)

    def _round(self, x: int, y: int, char: str, look: Palette) -> None:
        """Draw the diamond of face buttons, or the cross of the direction buttons."""
        if char == icons.SIDES:
            self.box(x + 3, y, 3, icons.SIZE, look.dim)
            self.box(x, y + 3, icons.SIZE, 3, look.dim)
            self.box(x, y + 3, 3, 3, look.bright)
            self.box(x + 6, y + 3, 3, 3, look.bright)
            return
        for button, (left, top) in icons.DIAMOND.items():
            if button == char:
                self.box(x + left, y + top, 3, 3, look.bright)
                continue
            # Without its corners, and so rounder and smaller than the lit one.
            self.box(x + left + 1, y + top, 1, 3, look.dim)
            self.box(x + left, y + top + 1, 3, 1, look.dim)

    def heart(self, x: int, y: int, colour: Colour) -> None:
        """Draw the mark of a favorite. It is as high as a capital letter."""
        for line, row in enumerate(icons.HEART):
            left = row.index("#")
            for part in row.strip(".").split("."):
                self.box(x + left, y + line, len(part), 1, colour)
                left += len(part) + 1

    def trim(self, look: Palette) -> None:
        """Draw the title bar, with the scheme's line at its lower end."""
        self.box(0, 0, WIDTH, HEADER, look.panel)
        part = WIDTH // len(look.trim)
        for place, colour in enumerate(look.trim):
            self.box(place * part, HEADER - TRIM, part, TRIM, colour)

    def scroll(self, look: Palette, y: int, height: int, top: int, page: Page) -> int:
        """Show that a list goes on, and return how wide its rows are then.

        There is a scroll bar, and an arrow at each end that has more.
        """
        more = page.scrolled - page.room
        if more <= 0:
            return WIDE
        x, length = LEFT + WIDE - SCROLL_WIDTH, max(8, height * page.room // page.scrolled)
        self.box(x, y, SCROLL_WIDTH, height, look.panel)
        self.box(x, y + (height - length) * top // more, SCROLL_WIDTH, length, look.accent)
        for line in range(4):
            wide = 4 * line + 1
            left = (WIDTH - wide) // 2
            if top > 0:
                self.box(left, y - 5 + line, wide, 1, look.accent)
            if top < more:
                self.box(left, y + height + 4 - line, wide, 1, look.accent)
        return WIDE - SCROLL_ROOM

    def sliding(self, text: str, room: int, stood: float | None) -> str:
        """Return what a row shows of a text. It slides once the cursor `stood` on the row."""
        text = plain(text)
        if stood is None or len(text) <= room:
            return cut(text, room)
        self.slides = True
        return cut(text, room, slide(len(text), room, stood))


class Canvas:
    """320x240 RGBA pixels."""

    def __init__(self) -> None:
        self.pixels = bytearray(WIDTH * HEIGHT * 4)

    def box(self, x: int, y: int, width: int, height: int, colour: Colour) -> None:
        left, right = max(0, x), min(WIDTH, x + width)
        row = bytes((*colour, 255)) * (right - left)
        for line in range(max(0, y), min(HEIGHT, y + height)):
            at = (line * WIDTH + left) * 4
            self.pixels[at : at + len(row)] = row

    def text(self, x: int, y: int, text: str, colour: Colour, letter: int) -> None:
        """Write a letter every `letter` pixels. Each is 7 pixels wide, or less."""
        pixel = bytes((*colour, 255))
        for number, char in enumerate(text):
            left = x + number * letter
            for line, bits in enumerate(font.GLYPHS.get(ord(char), font.FALLBACK)):
                for bit in range(8):
                    if bits & 0x80 >> bit and 0 <= left + bit < WIDTH and 0 <= y + line < HEIGHT:
                        at = ((y + line) * WIDTH + left + bit) * 4
                        self.pixels[at : at + 4] = pixel

    def image(self, x: int, y: int, image: Image) -> None:
        """Put a picture that is no larger than the canvas."""
        width, height, pixels = image
        for line in range(height):
            at = ((y + line) * WIDTH + x) * 4
            self.pixels[at : at + width * 4] = pixels[line * width * 4 : (line + 1) * width * 4]


def pixels(scene: Scene) -> bytes:
    """Return a scene as 320x240 RGBA pixels, for the in-game menu. See overlay.py."""
    canvas = Canvas()
    for kind, *part in scene.parts:
        match kind:
            case "fill":
                canvas.pixels[:] = bytes((*part[0], 255)) * (WIDTH * HEIGHT)
            case "box":
                canvas.box(*part[:5])
            case "text":
                canvas.text(*part)
            case "image":
                canvas.image(*part)
    return bytes(canvas.pixels)


# --- The TV browser ---------------------------------------------------------------

LIST_TOP, ROW, STATUS_Y, VISIBLE = 37, 10, 203, 16
SWATCH_X, SWATCH_WIDTH = 176, 60


# What stands in brackets at the end of a game's name: its region, its revision.
_TAGS = re.compile(r"(?<=\S)(?:\s*(?:\([^()]*\)|\[[^\[\]]*\]))+$")


def _names(scene: Scene, row: Row, room: int, stood: float | None) -> tuple[str, str]:
    """Return what a row shows of its name, and of the tags at its end.

    The tags have narrow letters: they matter less.
    """
    text = plain(f"{row.label}/" if row.folder else row.label)
    tags = _TAGS.search(text) if row.game else None
    name = tags.start() if tags else len(text)

    def wide(start: int, end: int) -> int:
        return 8 * max(0, min(name, end) - start) + NARROW * max(0, end - max(name, start))

    whole = len(text)
    hidden = next(at for at in range(whole + 1) if wide(at, whole) <= room)
    slid = 0
    if hidden and stood is not None:
        scene.slides = True
        slid = slide(whole, whole - hidden, stood)
    end, dots = whole, ""
    if wide(slid, whole) > room:
        end, used, dots = slid, 0, ".."
        while used + 3 * (8 if end < name else NARROW) <= room:
            used += 8 if end < name else NARROW
            end += 1
    if dots and end < name:
        return text[slid:end] + dots, ""
    return text[slid:name], text[max(name, slid) : end] + dots


def _browser_row(
    scene: Scene, look: Palette, row: Row, y: int, wide: int, stood: float | None
) -> None:
    chosen = stood is not None
    if chosen or row.header:
        scene.box(LEFT, y - 1, wide, ROW, look.bar if chosen else look.panel)
    right = f"< {row.value} >" if row.value and chosen and row.step else row.value
    right = plain(right or ("" if row.count is None else str(row.count)))
    room = TEXT_WIDTH - (icons.HEART_WIDTH + 5) * row.heart
    name, tags = _names(scene, row, room - (8 * len(right) + 8 if right else 0), stood)
    colour = look.accent if row.folder or row.header else look.text
    scene.text(MARGIN, y, name, look.bright if chosen else colour)
    after = MARGIN + 8 * len(name)
    scene.text(after, y, tags, look.bright if chosen else look.dim, NARROW)
    if row.heart:
        scene.heart(WIDTH - MARGIN - icons.HEART_WIDTH, y, look.accent)
    if row.swatch is not None:
        _swatch(scene, y, PALETTES[row.swatch])
    # A value that can change stands out. A number does not.
    shade = look.accent if row.value else look.bright
    scene.text(WIDTH - MARGIN - 8 * len(right), y, right, shade if chosen else look.dim)


def _swatch(scene: Scene, y: int, look: Palette) -> None:
    """Draw a small picture of a color scheme: title bar, cursor and trim, on its background."""
    scene.box(SWATCH_X, y, SWATCH_WIDTH, 8, look.background)
    half = (SWATCH_WIDTH - 4) // 2
    scene.box(SWATCH_X + 2, y + 1, half / 2, 6, look.panel)
    scene.box(SWATCH_X + 2 + half / 2, y + 1, half / 2, 6, look.bar)
    part = half / len(look.trim)
    for number, colour in enumerate(look.trim):
        scene.box(SWATCH_X + 2 + half + number * part, y + 1, part, 6, colour)


def browser(pages: Pages, look: Palette, stood: float, words: tuple[str, str]) -> Scene:
    """Draw the TV browser's list. The cursor came to its row `stood` seconds ago.

    `words` are for the two lines under it.
    """
    page, level = pages.now()
    scene = Scene(look.background)
    scene.trim(look)
    scene.text(MARGIN, TITLE_Y, page.title[:COLUMNS], look.accent)
    here = sum(not row.header for row in page.rows[: level.cursor + 1])
    place = f"{here}/{sum(not row.header for row in page.rows)}"
    if page.right and len(page.title) + len(page.right) + 2 + len(place) < COLUMNS:
        place = f"{page.right}  {place}"
    if len(page.title) + len(place) < COLUMNS:
        scene.text(WIDTH - MARGIN - 8 * len(place), TITLE_Y, place, look.dim)
    wide = scene.scroll(look, LIST_TOP - 1, page.room * ROW, level.top, page)
    shown = [*range(level.top, min(page.scrolled, level.top + page.room))]
    lines = [*enumerate(shown), *enumerate(range(page.scrolled, len(page.rows)), page.room + 1)]
    if page.pinned:
        scene.box(LEFT, LIST_TOP + page.room * ROW + 6, WIDE, 1, look.panel)
    for line, at in lines:
        width = wide if at < page.scrolled else WIDE
        standing = stood if at == level.cursor else None
        _browser_row(scene, look, page.rows[at], LIST_TOP + line * ROW, width, standing)
    colour = look.accent if pages.notice else look.dim
    for y, text, shade in (
        (STATUS_Y, pages.notice or words[0], colour),
        (LAST_Y, words[1] if pages.message is None else CLOSE, look.dim),
    ):
        scene.line(MARGIN, y, icons.clip(text, TEXT_WIDTH, NARROW), shade, look, NARROW)
    if pages.message is not None:
        message(scene, look, pages.message)
    return scene


CLOSE = f"{icons.CONFIRM} {icons.BACK} Close"


def message(scene: Scene, look: Palette, text: str) -> None:
    lines: list[str] = []
    for paragraph in text.split("\n"):
        lines += textwrap.wrap(paragraph, COLUMNS - 4) or [""]
    lines = lines[:16]
    height = len(lines) * ROW + 16
    top = (HEIGHT - height) // 2
    scene.box(MARGIN - 4, top - 2, TEXT_WIDTH + 8, height + 4, look.bright)
    scene.box(MARGIN - 2, top, TEXT_WIDTH + 4, height, look.panel)
    for number, line in enumerate(lines):
        scene.line(MARGIN + 10, top + 9 + number * ROW, line, look.bright, look)


def centred(lines: list[tuple[str, Colour]], top: int, each: int) -> Scene:
    """Return a black picture with some lines of text in the middle."""
    scene = Scene()
    for number, (line, colour) in enumerate(lines):
        scene.text((WIDTH - 8 * len(line)) / 2, top + number * each, line, colour)
    return scene


def notice(look: Palette, text: str) -> Scene:
    lines = [part for line in text.split("\n") for part in textwrap.wrap(line, COLUMNS)]
    return centred([(line, look.text) for line in lines], 112, ROW)


# --- The in-game menu ---------------------------------------------------------------

MENU_TOP, MENU_ROW, UNDER_LIST, FOOTER = 35, 18, 185, 207
# Beside the screenshot, a list is this wide.
SIDE_WIDTH = 134
PREVIEW, INSIDE = (154, 38, 152, 114), (156, 40, 148, 110)  # 4:3.
# The lines under the screenshot.
DETAIL_X, DETAIL_Y = 154, 160
# The columns of a row, minus one of space between its name and its value, and how many
# of them each of the two gets at least.
ROW_COLUMNS, NAME_COLUMNS, VALUE_COLUMNS = COLUMNS - 1, 6, 18


def _menu_row(scene: Scene, look: Palette, row: Row, y: int, stood: float | None) -> None:
    """Draw a name and its value. Under the cursor, arrows say that it can change."""
    chosen = stood is not None
    arrows = 4 if chosen and row.step is not None else 0
    most = max(VALUE_COLUMNS, ROW_COLUMNS - len(plain(row.label)))
    room = max(1, min(ROW_COLUMNS - NAME_COLUMNS, most) - arrows)
    value = scene.sliding(row.value, room, stood)
    # The names of cheats all end in the same place, whether they are on or off.
    used = 3 if row.step is None and row.value in ("On", "Off") else len(value) + arrows
    name = scene.sliding(row.label, max(NAME_COLUMNS, ROW_COLUMNS - used), stood)
    colour = look.accent if row.accent else look.text
    scene.text(MARGIN, y + 5, name, look.bright if chosen else colour)
    bright = arrows or row.shade == "on" or (row.shade == "here" and chosen)
    shade = look.accent if bright else look.bright if chosen else look.dim
    value = f"< {value} >" if arrows else value
    scene.text(LEFT + WIDE - 6 - len(value) * 8, y + 5, value, shade)


def _slot_row(scene: Scene, look: Palette, row: Row, y: int, *, chosen: bool) -> None:
    empty = look.bright if chosen else look.dim
    if row.used:
        scene.box(LEFT + 4, y + 6, 4, 4, look.used)
    else:
        scene.border(LEFT + 4, y + 6, 4, 4, empty)
    colour = look.bright if chosen else look.text if row.used else look.dim
    scene.text(LEFT + 12, y + 4, cut(row.label, 15), colour)


def _side(scene: Scene, look: Palette, page: Page, level: Level) -> None:
    """Draw a narrow list: the first one, or the slots. And a picture beside it."""
    slots = page.rows[0].used is not None
    # All ten entries only fit above the last line when they stand closer.
    each = 16 if slots else min(20, (FOOTER - 12 - 42) // (len(page.rows) - 1))
    for at, row in enumerate(page.rows):
        y, chosen = (36 if slots else 42) + at * each, at == level.cursor
        if slots:
            striped = look.background if at % 2 else look.stripe
            scene.box(LEFT, y, SIDE_WIDTH, each - 1, look.bar if chosen else striped)
            _slot_row(scene, look, row, y, chosen=chosen)
            continue
        if chosen:
            scene.box(LEFT, y - 4, SIDE_WIDTH, 16, look.bar)
        scene.text(MARGIN, y, row.label, look.bright if chosen else look.text)
        right = LEFT + SIDE_WIDTH - 6 - len(row.value) * 8
        scene.text(right, y, row.value, look.accent if chosen else look.dim)
    (x, y, wide, high), image = INSIDE, page.preview
    active = image is not None or page.placeholder == "No screenshot"
    scene.box(*PREVIEW, look.frame)
    scene.border(*PREVIEW, look.bright if active else look.dim)
    if image is not None:
        scene.image(x + (wide - image[0]) // 2, y + (high - image[1]) // 2, image)
    else:
        left = x + max(0, (wide - len(page.placeholder) * 8) // 2)
        scene.text(left, y + (high - 8) // 2, page.placeholder, look.dim)
    for number, (text, shade) in enumerate(page.notes):
        scene.line(DETAIL_X, DETAIL_Y + 14 * number, text, getattr(look, shade), look)


def menu(pages: Pages, look: Palette, stood: float) -> Scene:
    """Draw the in-game menu. The cursor came to its row `stood` seconds ago."""
    page, level = pages.now()
    scene = Scene(look.background)
    scene.trim(look)
    right = cut(page.right, 16)
    title = cut(page.title, COLUMNS - len(right) - bool(right))
    scene.text(MARGIN, TITLE_Y, title, look.accent)
    scene.text(WIDTH - MARGIN - len(right) * 8, TITLE_Y, right, look.dim)
    if page.side:
        _side(scene, look, page, level)
    else:
        wide = scene.scroll(look, MENU_TOP, page.room * MENU_ROW - 1, level.top, page)
        for line, at in enumerate(range(level.top, min(len(page.rows), level.top + page.room))):
            y, chosen = MENU_TOP + line * MENU_ROW, at == level.cursor
            striped = look.background if at % 2 else look.stripe
            scene.box(LEFT, y, wide, MENU_ROW - 1, look.bar if chosen else striped)
            _menu_row(scene, look, page.rows[at], y, stood if chosen else None)
        under = UNDER_LIST if page.low else MENU_TOP + len(page.rows) * MENU_ROW + 10
        about = textwrap.wrap(plain(page.rows[level.cursor].info), COLUMNS)[page.lines]
        for number, text in enumerate(about):
            scene.text(MARGIN, under + number * 10, text, look.dim)
    scene.box(0, FOOTER, WIDTH, HEIGHT - FOOTER, look.panel)
    colour = look.dim
    if pages.notice:
        colour = look.danger if pages.danger else look.accent
    text = icons.clip(pages.notice or page.tips, TEXT_WIDTH)
    scene.line(MARGIN, LAST_Y, text, colour, look)
    return scene


def curtain(title: str, text: str, look: Palette) -> Scene:
    """Draw what the TV shows while a recomp starts: its name, and what it does."""
    said = ["", *textwrap.wrap(text, 34)]
    lines = [(cut(title, 36), look.bright), *((cut(line, 36), look.text) for line in said)]
    scene = Scene()
    for number, (line, colour) in enumerate(lines):
        top = (HEIGHT - 12 * len(lines)) // 2 + 12 * number
        scene.text((WIDTH - 8 * len(line)) // 2, top, line, colour)
    return scene

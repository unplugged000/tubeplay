"""Lists on the TV: where the cursor stands, and what each button does there.

The TV browser and the in-game menu are both a stack of lists. A list is made anew from what
is true each time that somebody looks (`build`), so it is never out of date. Only the cursor
is kept, and it stays on its row when the list changes.
"""

from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass, field

from tubeplay.base.settings import Scheme
from tubeplay.games.library import Game
from tubeplay.screens import icons
from tubeplay.screens.draw import Image, plain
from tubeplay.screens.window import Action

# What a button does. It can return a word for the last line.
type Do = Callable[[], str | None]


@dataclass(frozen=True)
class Row:
    """One line of a list: what it shows, and what the buttons do on it."""

    label: str
    key: Hashable = None  # Tells it from the other rows. None: its label does.
    open: Hashable = None  # The list that it leads to.
    act: Do | None = None
    sure: str = ""  # What a second press does, when `act` needs one.
    step: Callable[[int], str | None] | None = None  # Left, Right, and 0 to confirm.
    remove: Do | None = None
    sure_remove: str = ""
    star: Do | None = None
    value: str = ""
    shade: str = ""  # Of the value: "on" stands out always, "here" under the cursor.
    info: str = ""
    header: bool = False  # It names the rows below it, and the cursor skips it.
    folder: bool = False
    count: int | None = None
    heart: bool = False
    accent: bool = False
    used: bool | None = None  # A save state slot, and whether it holds one.
    swatch: Scheme | None = None  # The color scheme that it stands for.
    game: Game | None = None  # Its label can end in tags such as "(USA)".

    @property
    def name(self) -> Hashable:
        return self.label if self.key is None else self.key


@dataclass(frozen=True)
class Page:
    """A list, as it is now."""

    title: str
    rows: Sequence[Row]
    right: str = ""  # Beside the title.
    empty: str = ""  # What to say when there is nothing to show.
    start: int = 0  # Where the cursor stands at first.
    keeps: bool = False  # It stands where it was the last time instead.
    room: int = 8  # How many rows show at once.
    pinned: int = 0  # The last rows that stay while the others scroll.
    turn: int | None = None  # How many rows Left and Right move. None: a page.
    letters: bool = False  # The shoulder buttons jump to the next letter.
    shoulders: bool = True  # If not, they do what Left and Right do.
    leave: Do | None = None  # What Back does in the first list.
    star: Do | None = None
    switch: Do | None = None
    tips: str = ""
    # Only in the in-game menu: a picture beside a narrow list, and lines under it.
    side: bool = False
    preview: Image | None = None
    placeholder: str = ""
    notes: tuple[tuple[str, str], ...] = ()
    lines: slice = slice(0, 2)  # Of the text about the row under the cursor.
    low: bool = True  # That text always has the same place, and is not right under the list.

    @property
    def scrolled(self) -> int:
        """Return how many rows scroll: all but the pinned ones."""
        return len(self.rows) - self.pinned


@dataclass
class Level:
    """One list of the stack: which one it is, and where its cursor stands."""

    place: Hashable
    cursor: int = -1  # It has not been shown yet.
    top: int = 0
    name: Hashable = None


def nearest(rows: Sequence[Row], index: int, way: int) -> int:
    """Return the nearest row to `index` that is no header, trying one way first."""
    for step in (way, -way):
        at = index
        while 0 <= at < len(rows):
            if not rows[at].header:
                return at
            at += step
    return index


def _letter(row: Row) -> str:
    first = plain(row.label)[:1].upper()
    return first if first.isalpha() else "#"


@dataclass
class Pages:
    """A stack of lists, and what the last press of a button led to."""

    build: Callable[[Hashable], Page]
    home: Hashable
    # Whether a failure covers the list. If not, it is told in the last line.
    covers: bool = True
    message: str | None = None  # It covers the list until the player closes it.
    notice: str = ""
    danger: bool = False
    # The row and the button that the last line asks about.
    asked: tuple[Hashable, str] | None = None
    stack: list[Level] = field(default_factory=list)
    kept: dict[Hashable, Level] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.restart()

    def restart(self) -> None:
        """Go back to the first list."""
        self.stack = [Level(self.home)]
        self.say("")

    def say(self, text: str, *, danger: bool = False) -> None:
        """Write something in the last line. That takes back a question."""
        self.notice, self.danger, self.asked = text, danger, None

    def now(self) -> tuple[Page, Level]:
        """Return the list on the screen, with the cursor on a row that exists."""
        while True:
            level = self.stack[-1]
            page = self.build(level.place)
            if page.rows or len(self.stack) == 1:
                break
            self.stack.pop()  # Everything in it has gone.
        if page.rows:
            at = level.cursor
            if at < 0:
                at = nearest(page.rows, min(page.start, len(page.rows) - 1), 1)
            elif at >= len(page.rows) or page.rows[at].name != level.name:
                same = (i for i, row in enumerate(page.rows) if row.name == level.name)
                at = next(same, nearest(page.rows, min(at, len(page.rows) - 1), 1))
            self._move(page, level, at)
        return page, level

    @property
    def selected(self) -> Row | None:
        page, level = self.now()
        return page.rows[level.cursor] if page.rows else None

    def _move(self, page: Page, level: Level, cursor: int) -> None:
        level.cursor, level.name = cursor, page.rows[cursor].name
        if cursor < page.scrolled:
            above = cursor - 1 if cursor > 0 and page.rows[cursor - 1].header else cursor
            level.top = max(min(level.top, above), cursor - page.room + 1)
        level.top = max(0, min(level.top, page.scrolled - page.room))

    def _step(self, page: Page, level: Level, step: int) -> None:
        at = (level.cursor + step) % len(page.rows)
        while page.rows[at].header:
            at = (at + step) % len(page.rows)
        self._move(page, level, at)

    def _turn(self, page: Page, level: Level, step: int) -> None:
        """Move by a page. It stops at the end of the rows that scroll, before the pinned ones."""
        last, here = page.scrolled - 1, level.cursor
        to = here + step * (page.room if page.turn is None else page.turn)
        if here > last:
            to = last if step < 0 else len(page.rows) - 1
        elif here < last:
            to = min(to, last)
        to = max(0, min(to, len(page.rows) - 1))
        self._move(page, level, nearest(page.rows, to, step))

    def _jump(self, page: Page, level: Level, step: int) -> None:
        """Move to the first row of the next or previous letter, or group."""
        groups = [at + 1 for at, row in enumerate(page.rows) if row.header]
        if not groups:
            letters = [_letter(row) for row in page.rows]
            groups = [at for at, one in enumerate(letters) if not at or one != letters[at - 1]]
        here = max((at for at in groups if at <= level.cursor), default=groups[0])
        if step > 0:
            to = next((at for at in groups if at > level.cursor), len(page.rows) - 1)
        else:
            to = max((at for at in groups if at < here), default=groups[0])
        self._move(page, level, to)

    def open(self, place: Hashable) -> None:
        page = self.build(place)
        if not page.rows:
            self.message = page.empty
            return
        level = self.kept.get(place) if page.keeps else None
        self.stack.append(level or Level(place))
        self.kept[place] = self.stack[-1]

    def _sure(self, row: Row, button: str, does: str, asked: object) -> bool:
        """Return whether this was the second press in a row. If not, ask for it."""
        if not does or asked == (row.name, button):
            return True
        face = icons.CONFIRM if button == "act" else icons.SELECT
        self.say(f"{face} again: {does}", danger=True)
        self.asked = row.name, button
        return False

    def press(self, action: Action) -> None:
        """Do what a button does here."""
        asked = self.asked
        self.say("")
        if self.message is not None:
            if action in (Action.CONFIRM, Action.BACK):
                self.message = None
            return
        page, level = self.now()
        try:
            said = self._do(page, level, action, asked)
        except OSError as error:
            self.fail("Your choice could not be saved", error)
        else:
            if said:
                self.say(said)

    def fail(self, what: str, error: OSError) -> None:
        if self.covers:
            self.message = f"{what}.\n\n{error}"
        else:
            self.say(what, danger=True)

    def _do(self, page: Page, level: Level, action: Action, asked: object) -> str | None:
        if action is Action.BACK:
            if len(self.stack) > 1:
                self.stack.pop()
            return page.leave() if page.leave is not None else None
        if not page.rows:
            return None
        row, step = page.rows[level.cursor], 0
        match action:
            case Action.UP | Action.DOWN:
                self._step(page, level, -1 if action is Action.UP else 1)
            case Action.PAGE_UP | Action.PAGE_DOWN:
                step = -1 if action is Action.PAGE_UP else 1
            case Action.LETTER_UP | Action.LETTER_DOWN:
                step = -1 if action is Action.LETTER_UP else 1
                if page.letters:
                    self._jump(page, level, step)
                if page.letters or not page.shoulders:
                    step = 0
            case Action.CONFIRM if row.open is not None:
                self.open(row.open)
            case Action.CONFIRM if row.act is not None:
                return row.act() if self._sure(row, "act", row.sure, asked) else None
            case Action.CONFIRM if row.step is not None:
                return row.step(0)
            case Action.REMOVE if row.remove is not None:
                sure = self._sure(row, "remove", row.sure_remove, asked)
                return row.remove() if sure else None
            case Action.FAVORITE if (star := page.star or row.star) is not None:
                return star()
            case Action.EMULATOR if page.switch is not None:
                return page.switch()
        if step and row.step is not None:
            return row.step(step)
        if step and page.turn != 0:
            self._turn(page, level, step)
        return None
